"""Plans larger tasks before they begin and checks answers before the user gets them.

Whether to plan is decided by code, and most checks are computed. Only the answer to a larger task
is also read once more by the model. Plan and checks go into a trace, never into the answer.
"""

import json
import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints, ValidationError

from cgd.domain.claims import ACTING, tells_contents
from cgd.domain.evidence import Evidence, calendar_days, contradictions, unsupported
from cgd.domain.grants import ATTACHED
from cgd.domain.models import Message, Origin, Step, StepState
from cgd.domain.reflection import admits_a_gap, wants_all

PLAN_SECONDS = 25
REVIEW_SECONDS = 20
PLAN_TOKENS = 600
REVIEW_TOKENS = 500
MANY_SOURCES = 3  # as many make the answer worth a second look, even without a plan
KEPT_TRACES = 20
SHOWN_FILES = 5

# Their results say something about the world. The others only confirm what was done.
SOURCES = frozenset(
    {
        "read_file", "list_directory", "search_files", "search_documents", "search_conversations",
        "web_search", "fetch_url", "run_code", "run_command", "system_status", "look_at_screen",
        "read_all", "check_messages",
    }
)  # fmt: skip
# And read, not only listed.
OPENED = frozenset({"read_file", "read_all", "check_messages", "fetch_url"})
CODE = re.compile(r"```.*?(?:```|\Z)|`[^`\n]*`", re.DOTALL)
SENTENCE_END = re.compile(r"(?<=[.!?])(?<!\d\.)\s+|\n+")
GOES_ON = re.compile(r"^\[[^\]\n]*Weiter mit (?:start_line|page)=\d+", re.MULTILINE)
PART_WANTED = re.compile(
    r"\b(?:seiten?|zeilen?|anfang|ende|erste[nrsm]?|letzte[nrsm]?|kapitel|abschnitt|pages?|lines?"
    r"|first|last)\b",
    re.IGNORECASE,
)
CUT = ("[… gekürzt, weil der Platz", "Nicht vollständig:", "die Suche ist unvollständig")
FILE_LINE = re.compile(
    r"^(?:.*/)?(?P<name>[^/\n]+\.(?P<kind>\w{2,5}))(?:\s+\(.*\))?$", re.MULTILINE
)
KINDS = {
    "pdf": {"pdf"}, "word": {"docx", "doc", "odt"}, "excel": {"xlsx", "xls", "ods", "csv"},
    "tabelle": {"xlsx", "xls", "ods", "csv"}, "bild": {"jpg", "jpeg", "png"},
    "foto": {"jpg", "jpeg", "png"},
}  # fmt: skip
READABLE = frozenset({"pdf", "docx", "doc", "odt", "xlsx", "xls", "ods", "csv", "txt", "md"})
TOPICS = re.compile(
    r"\b(rechnung|beleg|vertr[aä]g|angebot|bericht|protokoll|kontoausz[uü]g|bescheid|notiz)",
    re.IGNORECASE,
)
SAYS_NO = re.compile(
    r"\b(?:nicht|nichts|kein\w*|leider|fehler\w*|gescheitert|not|no|failed|error)\b", re.IGNORECASE
)
UNCONFIRMED = "UNCONFIRMED"
PROGRAMS = (".py", ".sh", ".js", ".html", ".css", ".json", ".toml")  # numbers mean other things


# The plan


Short = Annotated[str, StringConstraints(max_length=90)]


class PlannedGoal(BaseModel):
    what: Annotated[str, StringConstraints(max_length=70)]
    done_when: Annotated[str, StringConstraints(max_length=50)]
    output: Annotated[str, StringConstraints(max_length=60)]  # empty, or the file it creates


class Plan(BaseModel):
    goal: Short
    assumptions: Annotated[list[Short], Field(max_length=2)]  # and little to write, as it waits
    goals: Annotated[list[PlannedGoal], Field(min_length=1, max_length=6)]
    tools: Annotated[list[str], Field(max_length=5)]
    stop_when: Short

    def lines(self) -> list[str]:
        return [
            f"Ziel: {self.goal}",
            *(f"Annahme: {a}" for a in self.assumptions),
            *(
                f"{n}. {g.what}{f' → {g.output}' if g.output else ''} (fertig, wenn: {g.done_when})"
                for n, g in enumerate(self.goals, 1)
            ),
            f"Werkzeuge: {', '.join(self.tools) or 'keine'}",
            f"Aufhören, wenn: {self.stop_when}",
        ]


ASK_FOR_PLAN = (
    "(Hinweis des Programms: Antworte noch nicht und rufe noch nichts auf. Schreib nur einen "
    "knappen internen Plan als JSON, in Stichworten: goal; assumptions, die du nachprüfen musst; "
    "goals, zwei bis sechs Teilziele in der richtigen Reihenfolge, die mit Werkzeugen zu erreichen "
    "sind, ohne die Antwort selbst: what, darunter jede Quelle, die wirklich gelesen werden muss, "
    "und jede Rechnung mit run_code; done_when: woran man den Erfolg erkennt; output: Name der "
    "Datei, die dabei entsteht, nur wenn der Nutzer eine Datei will, sonst leer. tools, Dateien "
    "und Befehle vor Klicks; stop_when: wann abzubrechen ist.)"
)
FOLLOW_PLAN = (
    "(Hinweis des Programms: Führe das jetzt mit den Werkzeugen aus und pass es an, wenn sich "
    "etwas anderes zeigt. Arbeite in einem Zug bis zum Ende, ohne Rückfragen zu Zwischenschritten. "
    "Der Nutzer sieht den Plan nicht. Erwähne ihn nicht.)"
)


def plan_schema(tools: Sequence[str]) -> dict[str, Any]:
    schema = Plan.model_json_schema()
    schema["properties"]["tools"]["items"] = {"enum": list(tools)}
    return schema


def read_plan(text: str, tools: Collection[str]) -> Plan | None:
    try:
        plan = Plan.model_validate_json(text)
    except ValidationError:
        return None
    return plan.model_copy(update={"tools": [t for t in plan.tools if t in tools]})


def plan_messages(plan: Plan) -> tuple[Message, ...]:
    text = "Interner Plan:\n" + "\n".join(plan.lines())
    return Message("assistant", text), Message("user", FOLLOW_PLAN)


# Checking an answer


class Problem(BaseModel):
    problem: Annotated[str, StringConstraints(max_length=160)]
    fix: Annotated[str, StringConstraints(max_length=110)]


class Part(BaseModel):
    """Naming every part first keeps the model from overlooking one."""

    what: Annotated[str, StringConstraints(max_length=50)]
    state: Literal["belegt", "als Lücke genannt", "fehlt", "ohne Beleg"]


class Review(BaseModel):
    parts: Annotated[list[Part], Field(max_length=6)]
    problems: Annotated[list[Problem], Field(max_length=3)]


ASK_FOR_REVIEW = (
    "(Hinweis des Programms: Der Nutzer hat diesen Entwurf noch nicht gesehen, auch nichts davon."
    " Prüfe ihn streng gegen die Ergebnisse der Werkzeuge. Gefragt war: „{question}“. Gib JSON "
    "aus. parts: jeder Gegenstand und jeder Auftrag, den die Frage nennt, mit state, ob der "
    "Entwurf dazu etwas Belegtes sagt, offen sagt, dass es nicht zu finden war, ihn gar nicht "
    "erwähnt (fehlt) oder etwas ohne Beleg behauptet. problems: nur Aussagen, Namen, Daten oder "
    "Beträge, die in den Ergebnissen anders stehen, verschwiegene Widersprüche zwischen Quellen, "
    "und Quellen, die nur in einer Liste standen, aber nötig sind. Stil, Länge und Vorschläge "
    "zählen nicht. Bei einem guten Entwurf ist problems leer.)"
)


def _is_admitted(what: str, draft: str) -> bool:
    """The model also reports what the draft already calls missing."""
    words = [w for w in re.findall(r"\w+", what.lower()) if len(w) > 2]
    return admits_a_gap(draft) and any(word in draft.lower() for word in words)


def review_schema() -> dict[str, Any]:
    return Review.model_json_schema()


def read_review(text: str, draft: str) -> list[str] | None:
    try:
        review = Review.model_validate_json(text)
    except ValidationError:
        return None
    missing = [
        f"Zu „{part.what}“ sagt der Entwurf nichts Belegtes. Auch dass etwas nicht zu finden war, "
        "gehört in die Antwort."
        for part in review.parts
        if part.state in ("fehlt", "ohne Beleg") and not _is_admitted(part.what, draft)
    ]
    return [
        *missing,
        *(f"{p.problem} ({p.fix})" if p.fix else p.problem for p in review.problems),
    ]


@dataclass(frozen=True, slots=True)
class Finding:
    """Something in an answer that is not covered by what was read."""

    text: str  # for the model
    notice: str  # for the user, if it stays


class Checker:
    """Compares an answer with the question and with what the steps have really returned."""

    def __init__(
        self,
        question: str,
        earlier: Sequence[Message],
        steps: Sequence[Step],
        today: date,
        *,
        is_large: bool,
    ):
        self._question = question
        self._steps = steps
        self._today = today
        self._is_large = is_large
        self._known_mistakes = set(contradictions(question, today))
        done = [s for s in steps if s.state is StepState.OK and s.call.name in SOURCES]
        # What only a picture shows cannot be compared. The screen comes with its texts.
        self._has_pictures = any(s.images and s.origin is not Origin.SCREEN for s in done)
        self._evidence: Evidence | None = None
        if done:
            self._evidence = Evidence()
            self._evidence.add(question)
            for message in earlier:
                self._evidence.add(message.content)
            for step in steps:
                self._evidence.add(step.result)
                if step.call.name == "read_all":
                    self._evidence.sure |= calendar_days(step.result, today)

    @property
    def has_evidence(self) -> bool:
        return self._evidence is not None

    def is_risky(self) -> bool:
        """Whether an answer has to admit something, which is known before it is written."""
        return bool(self._gaps(""))

    def is_fine(self, passage: str) -> bool:
        """Whether a passage may be shown while the rest is still being written."""
        return not self._mistakes(passage)

    def findings(self, answer: str) -> list[Finding]:
        found = [*self._gaps(answer), *self._mistakes(answer)]
        if self._is_large and self._evidence:  # then the file is what was asked for
            for name, content in self.written().items():
                for one in self._mistakes(content):
                    text = f"In der Datei {name}: {one.text} Ändere sie mit edit_file."
                    found.append(Finding(text, f"In {name}: {one.notice}"))
        return found

    def written(self) -> dict[str, str]:
        """What the files that were created or replaced contain now."""
        files: dict[str, str] = {}
        for step in self._steps:
            given = step.call.arguments
            path = str(given.get("path", ""))
            if step.state is not StepState.OK or path.endswith(PROGRAMS):
                continue
            if step.call.name == "write_file":
                files[path] = str(given.get("content", ""))
            elif step.call.name == "edit_file" and path in files:
                old, new = str(given.get("old_text", "")), str(given.get("new_text", ""))
                files[path] = files[path].replace(old, new) if old else files[path]
        return {path.rpartition("/")[2]: content for path, content in files.items()}

    def _mistakes(self, text: str) -> list[Finding]:
        text = CODE.sub(" ", text)
        found = [
            Finding(f"Falsch: {mistake}.", f"Stimmt nicht: {mistake}.")
            for mistake in contradictions(text, self._today)
            if mistake not in self._known_mistakes
        ]
        if self._evidence is None:
            return found
        missing, unsure = unsupported(text, self._evidence, self._today)
        if missing and not self._has_pictures:
            values = ", ".join(missing[:SHOWN_FILES])
            found.append(
                Finding(
                    f"In keinem Ergebnis zu finden: {values}. Selbst Gerechnetes musst du mit "
                    "run_code nachrechnen, anderes nachlesen oder weglassen.",
                    f"Nicht belegt: {values}.",
                )
            )
        if unsure and not admits_a_gap(text) and UNCERTAIN.search(text) is None:
            values = ", ".join(unsure[:SHOWN_FILES])
            found.append(
                Finding(
                    f"Auf dem Bildschirm nur unsicher erkannt: {values}. Sieh genauer nach oder "
                    "sag, dass es unsicher ist.",
                    f"Nur unsicher erkannt: {values}.",
                )
            )
        return found

    def _gaps(self, answer: str) -> list[Finding]:
        """What was not looked at, or did not work, and is not mentioned."""
        found: list[Finding] = []
        if unseen := self._unseen_attachments():
            names = _listed(unseen)
            found.append(
                Finding(f"Angehängt, aber nicht angesehen: {names}.", f"Nicht angesehen: {names}.")
            )
        if admits_a_gap(answer):
            return found
        if self._is_large and (unread := self._unread_files()):
            names = _listed(unread)
            found.append(
                Finding(
                    f"Nur in der Liste gesehen, nicht gelesen: {names}.", f"Nicht gelesen: {names}."
                )
            )
        if (self._is_large or tells_contents(self._question)) and (cut := self._cut_off()):
            names = _listed(cut)
            found.append(
                Finding(
                    f"Nur zum Teil gelesen: {names}. Lies den Rest oder sag, welcher Teil fehlt.",
                    f"Nur zum Teil gelesen: {names}.",
                )
            )
        if not SAYS_NO.search(answer) and (failed := self._failed()):
            found.append(
                Finding(
                    f"Der letzte Schritt ist nicht bestätigt: {failed.title}. Er zählt nicht als "
                    "erledigt. Prüfe den Zustand oder sag, dass es nicht geklappt hat.",
                    f"Nicht bestätigt: {_first_line(failed.title)}.",
                )
            )
        return found

    def _unseen_attachments(self) -> list[str]:
        marks = found[0] if (found := ATTACHED.search(self._question)) else ""
        names = [path.rpartition("/")[2] for path in re.findall(r"\[Anhang: ([^\]\n]+)\]", marks)]
        used = " ".join(
            json.dumps(dict(s.call.arguments), ensure_ascii=False, default=str) for s in self._steps
        )
        if any(s.call.name in ("run_code", "run_command") for s in self._steps):
            return []  # they can take all files of a folder
        return [n for n in names if n not in used]

    def _unread_files(self) -> list[str]:
        """Files of the kind in question that were listed, if all of them are to be used."""
        if not wants_all(self._question):
            return []
        if any(s.call.name in ("run_code", "run_command") for s in self._steps):
            return []  # they can read many files at once
        question = self._question.lower()
        kinds = {kind for word, some in KINDS.items() if word in question for kind in some}
        topics = [m[:5].lower() for m in TOPICS.findall(self._question)]
        if not kinds and not topics:
            return []
        read = {
            str(s.call.arguments.get("path", "")).rpartition("/")[2]
            for s in self._steps
            if s.call.name == "read_file" and s.state is StepState.OK
        }
        listed: list[str] = []
        for step in self._steps:
            if step.call.name in ("list_directory", "search_files") and step.state is StepState.OK:
                for match in FILE_LINE.finditer(step.result):
                    name, kind = match["name"], match["kind"].lower()
                    is_meant = kind in (kinds or READABLE)
                    if topics and not kinds:
                        is_meant &= any(topic in name.lower() for topic in topics)
                    if is_meant:
                        listed.append(name)
        # None at all: then the list itself may be what was asked for, or nothing could be read.
        return [n for n in dict.fromkeys(listed) if n not in read] if read else []

    def _cut_off(self) -> list[str]:
        """What was read last of a source and goes on."""
        if PART_WANTED.search(self._question):
            return []
        latest: dict[str, Step] = {}
        for step in self._steps:
            if step.call.name in (*OPENED, "search_files") and step.state is StepState.OK:
                place = step.call.arguments.get("path") or step.call.arguments.get("app")
                latest[f"{step.call.name} {place or step.title}"] = step
        return [
            _first_line(step.title.partition(": ")[2] or step.title)
            for step in latest.values()
            if GOES_ON.search(step.result) or any(mark in step.result for mark in CUT)
        ]

    def _failed(self) -> Step | None:
        """The last step on the screen or elsewhere, if nothing shows that it has worked."""
        if not self._steps:
            return None
        last = self._steps[-1]
        if last.state is StepState.ERROR:
            return last
        acted = [s for s in self._steps if s.call.name in ACTING]
        is_told = self._is_large or tells_contents(self._question)
        return acted[-1] if is_told and acted and acted[-1].code == UNCONFIRMED else None


UNCERTAIN = re.compile(
    r"\(\?\)|\b(?:vermutlich|wahrscheinlich|wohl|vielleicht|anscheinend|probably|maybe)\b",
    re.IGNORECASE,
)


def deserves_review(steps: Sequence[Step], *, is_large: bool) -> bool:
    read = {
        json.dumps(dict(s.call.arguments), sort_keys=True, default=str)
        for s in steps
        if s.call.name in OPENED and s.state is StepState.OK
    }
    # Without any step there is nothing to compare with.
    return len(read) >= MANY_SOURCES or (is_large and bool(steps))


def correction(problems: Sequence[str], shown: str) -> str:
    """What the model is told about a draft. `shown` is what the user already has of it."""
    listed = "\n".join(f"- {problem}" for problem in problems)
    rest = (
        f"Der Nutzer kennt davon schon alles bis: „…{shown[-150:]}“. Schreib danach nur noch, was "
        "folgt, ohne es zu wiederholen."
        if shown.strip()
        else "Der Nutzer kennt den Entwurf nicht. Schreib danach die ganze Antwort neu."
    )
    return (
        f"(Automatische Prüfung deines Entwurfs:\n{listed}\nHole fehlende Nachweise jetzt gezielt "
        "mit den Werkzeugen nach. Was sich nicht belegen lässt, nenne offen als Lücke oder als "
        f"unsicher. {rest} Erwähne diese Prüfung nicht.)"
    )


def after_correction(question: str, shown: str) -> str:
    """Follows the old draft as long as the model still works on what was missing."""
    rest = (
        f"Der Nutzer kennt davon nur alles bis: „…{shown[-150:]}“. Schreib nur, was folgt."
        if shown.strip()
        else "Der Nutzer hat davon nichts gesehen."
    )
    return (
        f"(Hinweis des Programms: Das war dein früherer Entwurf. {rest} Fehlt noch ein Nachweis, "
        "hol ihn jetzt. Sonst schreib die ganze Antwort mit den richtigen Angaben, als wäre es "
        f"die erste, auf die Frage „{question[:300]}“. Sprich nicht von Korrekturen.)"
    )


def releasable(draft: str) -> int:
    """How much of a draft can be judged: whole sentences, or everything without a number."""
    end = max((m.end() for m in SENTENCE_END.finditer(draft)), default=0)
    return end if any(c.isdigit() for c in draft[end:]) else len(draft)


def _listed(names: Sequence[str]) -> str:
    more = f" und {len(names) - SHOWN_FILES} weitere" if len(names) > SHOWN_FILES else ""
    return ", ".join(names[:SHOWN_FILES]) + more


def _first_line(text: str) -> str:
    return text.partition("\n")[0][:120]


# The trace


@dataclass(slots=True)
class Trace:
    """How an answer came about, for finding mistakes. Kept in memory only."""

    session_id: int
    at: datetime
    question: str
    entries: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])

    def add(self, kind: str, text: str) -> None:
        self.entries.append((kind, text))
