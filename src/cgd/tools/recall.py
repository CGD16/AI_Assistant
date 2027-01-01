"""Finds past conversations and passages of the user's documents, by words and by meaning."""

import re
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Annotated

from pydantic import Field, field_validator

from cgd.domain.errors import ModelError, ToolError
from cgd.domain.models import Action, Origin, Risk, ToolCall, ToolOutput
from cgd.domain.passages import Area, Hit
from cgd.domain.ports import Archive, Embedder
from cgd.policy.files import FileScope, display, resolve
from cgd.tools.arguments import Arguments

CANDIDATES = 60  # of each kind of search
SHOWN = 8
PER_SOURCE = 3  # passages of one document or answer
LISTED = 30
MAX_ANSWER = 1500
MAX_CHARS = 14_000
# They are in nearly every text and would only slow the search down.
_COMMON = (
    "aber alle als auch auf aus bei bin bis das dass dein dem den der des die dir doch ein "
    "eine einem einen einer eines etwas für gab habe haben hast hat hatte hatten ich ihr ist "
    "kann kein man mein meine meinem meinen meiner mir mit nach nicht noch nur oder ohne sich "
    "sie sind über und uns unser von vom vor war waren was wegen welche welcher welches wenn "
    "wer wie wir wird wo zum zur about and are did for from had has have how the that this "
    "was what when where which who why with you"
)
COMMON = frozenset(_COMMON.split())


class SearchConversations(Arguments):
    """Search earlier conversations with the user, or list them.

    For questions such as "Was hatten wir letzte Woche zu ... besprochen?". Give query to find
    passages by words and meaning, only since and until to list the conversations of a period,
    and conversation to read one of them.
    """

    query: Annotated[
        str,
        Field(max_length=500, description="What it was about, as a short phrase or question"),
    ] = ""
    since: Annotated[date | None, Field(description="First day, YYYY-MM-DD")] = None
    until: Annotated[date | None, Field(description="Last day, YYYY-MM-DD")] = None
    conversation: Annotated[
        int | None, Field(description="Number of one conversation from an earlier result")
    ] = None

    @field_validator("since", "until", "conversation", mode="before")
    @classmethod
    def _nothing(cls, value: object) -> object:
        return None if value == "" else value  # models often fill in every field


class SearchDocuments(Arguments):
    """Search the contents of all documents of the user by words and meaning.

    For questions whose answer is somewhere in the user's PDF, Office or text files, also if other
    words are used there. Use search_files instead for file names, exact text and source code.
    """

    query: Annotated[
        str,
        Field(
            min_length=2,
            max_length=500,
            description="What is looked for, as a short phrase or question",
        ),
    ]
    folder: Annotated[str, Field(description="Only in this folder; empty: everywhere")] = ""


class RecallTools:
    def __init__(self, archive: Archive, embedder: Embedder, scope: FileScope):
        self._archive = archive
        self._embedder = embedder
        self._scope = scope

    def prepare(self, call: ToolCall, arguments: SearchConversations | SearchDocuments) -> Action:
        if isinstance(arguments, SearchDocuments):
            title = f"Dokumente durchsuchen: {arguments.query}"
            if arguments.folder:
                title += f" (in {display(self._folder(arguments.folder))})"
            return Action(call, Risk.READ, title, recalls="documents")
        if arguments.conversation is not None:
            title = f"Früheres Gespräch lesen: Nummer {arguments.conversation}"
        elif arguments.query.strip():
            title = f"Frühere Gespräche durchsuchen: {arguments.query}"
        else:
            title = "Frühere Gespräche auflisten"
        if arguments.since and arguments.until and arguments.since > arguments.until:
            raise ToolError("since liegt nach until.", "INVALID_ARGUMENTS")
        return Action(call, Risk.READ, title, recalls="conversations")

    def execute(
        self, action: Action, arguments: SearchConversations | SearchDocuments
    ) -> ToolOutput:
        if isinstance(arguments, SearchDocuments):
            text = self._documents(arguments)
        elif arguments.conversation is not None:
            text = self._conversation(arguments.conversation, action.turn_id)
        else:
            text = self._conversations(arguments, action.turn_id)
        return ToolOutput(text, Origin.PRIVATE)

    # The first line of what is found in conversations is saved with the current one, so it says
    # nothing about the content: otherwise a deleted conversation would live on in another.

    def _conversations(self, arguments: SearchConversations, turn_id: int | None) -> str:
        since = _midnight(arguments.since) if arguments.since else None
        until = _midnight(arguments.until + timedelta(days=1)) if arguments.until else None
        if not (query := arguments.query.strip()):
            found = self._archive.conversations(since, until, turn_id, LISTED + 1)
            if not found:
                return "Keine früheren Gespräche in diesem Zeitraum."
            lines = [
                f"[Gespräch {s.id}] zuletzt {_day(s.last_active)}, {s.turns} "
                f"{'Frage' if s.turns == 1 else 'Fragen'}, "
                f"{'heißt' if s.title_is_custom else 'beginnt mit'}: {_short(s.title, 120)}"
                for s in found[:LISTED]
            ]
            more = "\n… und weitere. Grenze den Zeitraum ein." if len(found) > LISTED else ""
            return f"{len(lines)} frühere Gespräche, das neueste zuerst.\n{'\n'.join(lines)}{more}"
        ids, note = self._search(query, Area("conversations", since, until, turn_id))
        hits = _spread(self._archive.hits(ids))
        if not hits:
            return f"Nichts gefunden in früheren Gesprächen.{note}"
        parts = [f"[Gespräch {h.session_id}, {_day(h.at)}]\n{h.text}" for h in hits]
        return _result(f"{len(hits)} Stellen aus früheren Gesprächen", parts, note)

    def _conversation(self, number: int, turn_id: int | None) -> str:
        found = self._archive.conversations(None, None, turn_id, 1_000_000)
        if not any(s.id == number for s in found):
            raise ToolError(f"Ein früheres Gespräch mit der Nummer {number} gibt es nicht.")
        text = f"Gespräch {number}."
        turns = self._archive.turns(number)
        for i, turn in enumerate(turns):
            part = (
                f"\n\n[{_day(turn.asked_at)}]\nFrage: {_short(turn.question, MAX_ANSWER)}"
                f"\nAntwort: {_short(turn.answer, MAX_ANSWER) or '(keine)'}"
            )
            if len(text) + len(part) > MAX_CHARS:
                rest = len(turns) - i
                return f"{text}\n\n… {rest} weitere Fragen passen nicht. Suche darin mit query."
            text += part
        return text

    def _documents(self, arguments: SearchDocuments) -> str:
        folder = str(self._folder(arguments.folder)) if arguments.folder else ""
        ids, note = self._search(arguments.query, Area("documents", folder=folder))
        known = self._archive.documents()
        hits = _spread([h for h in self._archive.hits(ids) if self._may_show(h)])
        if not hits:
            hint = "" if known else " Der Index ist noch leer, er entsteht nach dem Start."
            return f"Nichts gefunden in den Dokumenten.{hint}{note}"
        parts: list[str] = []
        for hit in hits:
            place = f", {hit.place}" if hit.place else ""
            changed = "" if _state(hit.path) == known.get(hit.path) else " (inzwischen geändert)"
            parts.append(f"[{display(Path(hit.path))}{place}]{changed}\n{hit.text}")
        return _result(f"{len(hits)} Stellen aus Dokumenten", parts, note)

    def _folder(self, text: str) -> Path:
        folder = self._scope.locate(text)
        if reason := self._scope.refusal(folder):
            raise ToolError(reason)
        if not folder.is_dir():
            raise ToolError(f"{display(folder)} ist kein Ordner.")
        return folder

    def _may_show(self, hit: Hit) -> bool:
        """The index can be older than what was deleted, or replaced by a link."""
        path = resolve(Path(hit.path))
        return str(path) == hit.path and path.is_file() and not self._scope.refusal(path)

    def _search(self, query: str, area: Area) -> tuple[Sequence[int], str]:
        """The best of both searches, and a note if one of them was not possible."""
        rankings, note = [self._archive.find_words(area, words_of(query), CANDIDATES)], ""
        try:
            if not self._embedder.is_installed:
                raise ModelError("Das Modell dafür fehlt, es kommt mit: python cgd.py get-search")
            vectors = self._archive.vectors(area, self._embedder.name)
            closest = self._embedder.closest(query, vectors, CANDIDATES)
            rankings.append([passage_id for passage_id, _ in closest])
        except ModelError as e:
            note = f"\n(Nur nach Wörtern gesucht, nicht nach Bedeutung. {e})"
        # Reciprocal rank fusion: the scores of both cannot be compared, their order can.
        scores: dict[int, float] = {}
        for ranking in rankings:
            for rank, passage_id in enumerate(ranking, 1):
                scores[passage_id] = scores.get(passage_id, 0) + 1 / (60 + rank)
        return sorted(scores, key=lambda i: -scores[i]), note


def words_of(query: str) -> list[str]:
    # The index consists of parts of three letters, so shorter words cannot be found.
    words = [w for w in re.findall(r"\w+", query.lower()) if len(w) > 2]
    return list(dict.fromkeys([w for w in words if w not in COMMON] or words))[:20]


def _spread(hits: Sequence[Hit]) -> list[Hit]:
    """The first ones, but not all of them from the same source."""
    counts: dict[str | int, int] = {}
    chosen: list[Hit] = []
    for hit in hits:
        source = hit.path or hit.turn_id
        counts[source] = counts.get(source, 0) + 1
        if counts[source] <= PER_SOURCE:
            chosen.append(hit)
    return chosen[:SHOWN]


def _result(head: str, parts: Sequence[str], note: str) -> str:
    return (
        f"{head}, die passendsten zuerst. Es werden immer die ähnlichsten gezeigt, auch wenn "
        f"keine davon die Frage beantwortet.{note}\n\n" + "\n\n".join(parts)
    )


def _state(path: str) -> tuple[int, int] | None:
    try:
        info = Path(path).stat()
    except OSError:
        return None
    return info.st_mtime_ns, info.st_size


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time.min).astimezone()


def _day(at: datetime | None) -> str:
    return f"{at.astimezone():%d.%m.%Y, %H:%M}" if at else "unbekannt"


def _short(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit].rstrip() + " …"
