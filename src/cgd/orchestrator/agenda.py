"""Keeps track of a larger task: its goals, what each step has really achieved, and what is next.

The model proposes when a goal is reached. The program only accepts it if a step has succeeded
since, and a file only once it has been read back. It also counts what is spent on each goal.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints, ValidationError

from cgd.domain.grants import ATTACHED
from cgd.domain.models import Step, StepState
from cgd.domain.reflection import admits_a_gap
from cgd.orchestrator.reasoning import CUT, GOES_ON, UNCONFIRMED, Finding, Plan

ASSESS_TOKENS = 400
ASSESS_SECONDS = 12
NOTE_TOKENS = 500
NOTE_SECONDS = 20
LARGE_ROUNDS = 40  # of the model, within one answer
FAILURES_PER_GOAL = 3  # rounds in which nothing worked
ROUNDS_PER_GOAL = 12
NUDGES = 3  # to go on, if the model wants to answer although something is open
SHORT_RESULT = 300  # characters that stay of an old result when space runs out

State = Literal["offen", "erledigt", "teilweise", "gescheitert"]
Outcome = Literal["Erfolg", "Teil-Erfolg", "Fehler", "nicht erlaubt", "unterbrochen"]

NOTHING = re.compile(
    r"^(?:Keine? (?:offenen )?Treffer|Nichts gefunden|\(leer\)|\(keine Ausgabe\))", re.IGNORECASE
)
CRASHED = re.compile(r"Mit Fehler beendet \(Code \d+\)\.|^Gestoppt: |Sekunden gestoppt\.", re.M)
SCREEN = "Datei-Werkzeuge oder run_command statt Klicks, sonst die Tastatur oder read_all"
OTHER_WAYS: Mapping[str, str] = {
    "read_file": "den Namen mit list_directory prüfen, search_documents, oder als Lücke nennen",
    "list_directory": "search_files mit einem Stichwort",
    "search_files": "ein anderes, kürzeres Stichwort oder list_directory",
    "search_documents": "search_files und read_file",
    "write_file": "einen anderen Namen oder Ordner, der beschreibbar ist",
    "edit_file": "die Stelle erst mit read_file lesen, sonst write_file",
    "run_code": "den Fehler im Programm beheben oder es einfacher schreiben",
    "run_command": "ein Datei-Werkzeug oder run_code",
    "web_search": "andere Suchwörter",
    "fetch_url": "eine andere Seite aus den Treffern",
    "open_app": "die Datei direkt mit read_file oder open_file",
    **dict.fromkeys(
        ("click", "drag", "type_text", "press_keys", "scroll", "read_all", "look_at_screen"), SCREEN
    ),
}


def outcome(step: Step) -> Outcome:
    """What a step has really achieved, computed from its state and its result."""
    match step.state:
        case StepState.INTERRUPTED:
            return "unterbrochen"
        case StepState.DENIED:
            return "nicht erlaubt"
        case StepState.OK:
            pass
        case _:
            return "Fehler"
    if step.call.name in ("run_code", "run_command") and CRASHED.search(step.result):
        return "Fehler"
    is_partial = (
        step.code in (UNCONFIRMED, "NO_STATE_CHANGE", "INCOMPLETE")
        or NOTHING.search(step.result) is not None
        or GOES_ON.search(step.result) is not None
        or any(mark in step.result for mark in CUT)
    )
    return "Teil-Erfolg" if is_partial else "Erfolg"


class Change(BaseModel):
    goal: int
    state: State
    why: Annotated[str, StringConstraints(max_length=70)]


class Assessment(BaseModel):
    changes: Annotated[list[Change], Field(max_length=6)]
    next: int
    way: Annotated[str, StringConstraints(max_length=100)]


class Notes(BaseModel):
    notes: Annotated[list[Annotated[str, StringConstraints(max_length=200)]], Field(max_length=10)]


ASK_FOR_NOTES = (
    "(Hinweis des Programms: Der Platz wird knapp, ältere Ergebnisse werden gleich gekürzt. "
    "Antworte nicht, sondern schreib als JSON in notes alles auf, was du daraus für die Aufgabe "
    "noch brauchst: je Quelle mit Namen die genauen Zahlen, Daten und Aussagen.)"
)


def read_assessment(text: str) -> Assessment | None:
    try:
        return Assessment.model_validate_json(text)
    except ValidationError:
        return None


def read_notes(text: str) -> list[str]:
    try:
        return Notes.model_validate_json(text).notes
    except ValidationError:
        return []


@dataclass(slots=True)
class Goal:
    what: str
    done_when: str = ""
    output: str = ""  # name of the file that it creates
    state: State = "offen"
    why: str = ""
    failures: int = 0
    rounds: int = 0


@dataclass(slots=True)
class Agenda:
    question: str
    goals: list[Goal]
    notes: list[str] = field(default_factory=list[str])
    files: dict[str, bool] = field(default_factory=dict[str, bool])  # name: could be read back
    position: int = 0  # of the goal that is worked on
    way: str = ""
    hint: str = ""  # another way after a failure
    has_success: bool = False  # since the last assessment

    @classmethod
    def of(cls, question: str, plan: Plan) -> "Agenda":
        goals = [Goal(g.what, g.done_when, g.output.rpartition("/")[2].strip()) for g in plan.goals]
        return cls(question, goals)

    @classmethod
    def whole(cls, question: str) -> "Agenda":
        """Without a usable plan, the task itself is the only goal."""
        return cls(question, [Goal(" ".join(ATTACHED.sub("", question).split())[:120])])

    @property
    def open(self) -> list[Goal]:
        return [goal for goal in self.goals if goal.state == "offen"]

    @property
    def current(self) -> Goal | None:
        return self.goals[self.position] if self.open else None

    @property
    def headline(self) -> str:
        """For the user, while it works."""
        goal = self.current
        return f"Teilziel {self.position + 1} von {len(self.goals)}: {goal.what}" if goal else ""

    def record(self, steps: Sequence[Step]) -> str:
        """Count what a round has cost. Returns its outcome for the trace."""
        found = [(step, outcome(step)) for step in steps]
        self.has_success = any(result in ("Erfolg", "Teil-Erfolg") for _, result in found)
        failed = [step for step, result in found if result in ("Fehler", "nicht erlaubt")]
        ways = dict.fromkeys(OTHER_WAYS.get(step.call.name, "") for step in failed)
        self.hint = "; ".join(filter(None, ways))
        if goal := self.current:
            goal.rounds += 1
            goal.failures += bool(failed) and not self.has_success
        return "\n".join(f"{_short(step.title)}: {result}" for step, result in found)

    def question_for(self, steps: Sequence[Step], *, is_draft: bool = False) -> str:
        """Asks the model to judge the results of the last steps."""
        results = "\n".join(f"- {_short(s.title)}: {outcome(s)}" for s in steps)
        if is_draft:
            results = "- Entwurf der Antwort geschrieben, siehe oben"
        return (
            "(Hinweis des Programms: Antworte nicht und rufe nichts auf, bewerte nur als JSON.\n"
            f"Teilziele:\n{self._listed()}\nLetzte Schritte:\n{results}\n"
            "changes: nur Teilziele, deren Zustand sich durch wirkliche Ergebnisse geändert hat. "
            "erledigt: alles davon ist belegt; teilweise: der Rest ist nicht erreichbar; "
            "gescheitert: es gibt keinen anderen Weg mehr. next: Nummer des nächsten offenen, 0 "
            "wenn keins offen ist. way: was dafür jetzt konkret zu tun ist, nach einem Fehler auf "
            "einem anderen Weg.)"
        )

    def apply(self, found: Assessment | None) -> list[str]:
        """Take over what the steps confirm, and close a goal whose budget is used up."""
        told: list[str] = []
        for change in found.changes if found else ():
            if not 1 <= change.goal <= len(self.goals):
                continue
            goal = self.goals[change.goal - 1]
            # What was given up may still work out later, but nothing is reopened.
            is_late = goal.state != "offen" and change.state != "erledigt"
            if goal.state == "erledigt" or is_late or change.state == "offen":
                continue
            if change.state == "erledigt" and not (self.has_success and self._is_written(goal)):
                told.append(f"{change.goal}. nicht bestätigt: {goal.what}")
                continue
            goal.state, goal.why = change.state, change.why
            told.append(f"{change.goal}. {change.state}: {goal.what}")
        self.way = found.way if found else ""
        goal = self.goals[self.position]
        if goal.state == "offen" and (
            goal.failures >= FAILURES_PER_GOAL or goal.rounds >= ROUNDS_PER_GOAL
        ):
            goal.state = "teilweise" if goal.failures < FAILURES_PER_GOAL else "gescheitert"
            goal.why = "Budget aufgebraucht"
            told.append(f"{self.position + 1}. {goal.state}, Budget aufgebraucht: {goal.what}")
            self.way = ""
        wanted = found.next - 1 if found else self.position
        still_open = [n for n, goal in enumerate(self.goals) if goal.state == "offen"]
        if still_open and self.position not in still_open or wanted in still_open:
            self.position = wanted if wanted in still_open else still_open[0]
        return told

    def status(self) -> str:
        """What the model is told at the end of the context before it goes on."""
        lines = ["(Stand laut Programm, nicht erwähnen:", self._listed()]
        if self.notes:
            lines += ["Notizen aus gekürzten Ergebnissen:", *(f"- {note}" for note in self.notes)]
        if goal := self.current:
            left = FAILURES_PER_GOAL - goal.failures
            lines.append(f"Jetzt dran: {self.position + 1}. {self.way}".rstrip())
            if self.hint:
                lines.append(
                    f"Zuletzt ging etwas schief, noch {left} Versuche. Nicht dasselbe noch einmal. "
                    f"Andere Wege: {self.hint}."
                )
            lines.append(
                "Mach ohne Rückfrage weiter, möglichst mit mehreren Aufrufen zugleich, und "
                "antworte erst, wenn nichts mehr offen ist.)"
            )
        else:
            lines.append(
                "Nichts ist mehr offen. Antworte jetzt und nenne, was nur teilweise oder gar nicht "
                "ging, und nicht lesbare Quellen.)"
            )
        return "\n".join(lines)

    def nudge(self) -> str:
        listed = "\n".join(f"- {goal.what}" for goal in self.open)
        return (
            f"(Automatischer Hinweis: Noch offen ist:\n{listed}\nDer Nutzer hat deinen Entwurf "
            "nicht gesehen. Erledige das jetzt mit den Werkzeugen, ohne zu fragen. Geht etwas "
            "nicht, nenne es in der Antwort als offen, mit dem Grund.)"
        )

    def resume(self) -> None:
        """The user wants to go on, so every open goal gets a new budget."""
        for goal in self.open:
            goal.failures = goal.rounds = 0
        self.has_success = False
        self.way = "Prüfe zuerst, wie weit das schon ist."
        self.hint = ""
        if self.open:
            self.position = self.goals.index(self.open[0])

    def findings(self, answer: str) -> list[Finding]:
        """Files that are not confirmed, and goals that are open without being mentioned."""
        found = [
            Finding(
                f"Die Datei {name} ließ sich nach dem Schreiben nicht bestätigen. Schreib sie neu "
                "oder sag, dass sie nicht fertig ist.",
                f"Nicht bestätigt: {name}.",
            )
            for name, is_confirmed in self.files.items()
            if not is_confirmed
        ]
        for goal in self.goals:
            if goal.output and goal.output not in self.files and not self._is_written(goal):
                text = f"Die Datei {goal.output} wurde nicht geschrieben."
                found.append(Finding(text, f"Nicht geschrieben: {goal.output}."))
        rest = [goal for goal in self.goals if goal.state != "erledigt"]
        if rest and not found and not admits_a_gap(answer):
            names = "; ".join(f"{goal.what} ({goal.state})" for goal in rest)
            found.append(
                Finding(f"Nicht erwähnt, aber nicht erledigt: {names}.", f"Offen: {names}.")
            )
        return found

    def _is_written(self, goal: Goal) -> bool:
        """Whether the file of a goal exists. The model may have chosen a better name for it, as
        long as the user has not named one."""
        if not goal.output:
            return True
        if goal.output in self.files:
            return self.files[goal.output]
        if goal.output.lower() in self.question.lower():
            return False
        named = {g.output for g in self.goals}
        kind = goal.output.rpartition(".")[2].lower()
        return any(
            is_confirmed and name not in named and name.lower().endswith(f".{kind}")
            for name, is_confirmed in self.files.items()
        )

    def _listed(self) -> str:
        return "\n".join(
            f"{n}. [{g.state}] {g.what}"
            + (f" → {g.output}" if g.output else "")
            + (f" (fertig, wenn: {g.done_when})" if g.done_when and g.state == "offen" else "")
            + (f" ({g.why})" if g.why else "")
            for n, g in enumerate(self.goals, 1)
        )


def written_files(steps: Sequence[Step]) -> dict[str, str | None]:
    """Path and content of what the steps have created. None: only that it can be read counts."""
    files: dict[str, str | None] = {}
    for step in steps:
        given: Mapping[str, Any] = step.call.arguments
        if step.state is not StepState.OK:
            continue
        match step.call.name:
            case "write_file":
                files[str(given.get("path", ""))] = str(given.get("content", ""))
            case "edit_file":
                files[str(given.get("path", ""))] = None
            case "copy_file" | "move_path":
                files[str(given.get("target", ""))] = None
            case _:
                pass
    return {path: content for path, content in files.items() if path.rpartition("/")[2].count(".")}


def is_same(content: str | None, read: str) -> bool:
    """Whether a file contains what was written, as far as one reading shows it."""
    body = re.sub(r"^\[[^\]\n]*\]\n?", "", read)
    found = "".join(re.findall(r"\w+", body))
    if content is None or not found:
        return bool(found)
    wanted = "".join(re.findall(r"\w+", content))
    # Converted documents lose their markup, so only the beginning of plain texts is compared.
    return wanted[:200] == found[:200] or found[:60] in wanted


def shortened(step: Step) -> Step:

    if len(step.result) <= SHORT_RESULT:
        return step
    note = "\n[gekürzt, siehe Notizen; bei Bedarf noch einmal lesen]"
    return replace(step, result=step.result[:SHORT_RESULT] + note, images=())


def _short(title: str) -> str:
    return title.partition("\n")[0][:90]
