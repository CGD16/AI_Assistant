"""Divides texts into passages that can be found one by one."""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

LENGTH = 1000  # characters, about 250 tokens
MAX_PASSAGES = 300  # of one text
PAGE = re.compile(r"— (Seite \d+) von \d+ —")
TURN_LABELS = "Frage: ", "Antwort: "
HEADING = re.compile(r"#{1,6}\s+(\S.*)")


@dataclass(frozen=True, slots=True)
class Passage:
    text: str
    place: str = ""  # page or heading


@dataclass(frozen=True, slots=True)
class Area:
    """Where to search."""

    source: Literal["conversations", "documents"]
    since: datetime | None = None
    until: datetime | None = None
    without_turn: int | None = None  # leaves out the conversation that this turn belongs to
    folder: str = ""


@dataclass(frozen=True, slots=True)
class Hit:
    """A passage that was found, with what it belongs to: a turn or a document."""

    id: int
    text: str
    place: str
    path: str = ""
    session_id: int = 0
    turn_id: int = 0
    at: datetime | None = None  # when it was asked


def of_turn(question: str, answer: str) -> list[Passage]:
    text = f"{TURN_LABELS[0]}{question.strip()}\n{TURN_LABELS[1]}{answer.strip() or '(keine)'}"
    return [Passage(part) for part in _parts(text)][:MAX_PASSAGES]


def of_document(text: str, title: str = "") -> list[Passage]:
    """Divided at pages and headings, and in between at the ends of lines and sentences.

    The title often says what it is about, so it becomes a part of the first passage.
    """
    found: list[Passage] = []
    place, lines = "", list[str]()

    def finish() -> None:
        found.extend(Passage(part, place) for part in _parts("\n".join(lines)))
        lines.clear()

    for line in text.splitlines():
        page, heading = PAGE.fullmatch(line.strip()), HEADING.fullmatch(line.strip())
        if found_place := page or heading:
            finish()
            place = str(found_place[1])[:100]
            if page:
                continue
        lines.append(line)
        if len(found) >= MAX_PASSAGES:
            break
    finish()
    if title:
        first = found[0] if found else Passage("")
        found[:1] = [Passage(f"{title}\n{first.text}".strip(), first.place)]
    return found[:MAX_PASSAGES]


def _parts(text: str) -> Iterator[str]:
    part = ""
    for piece in re.split(r"(?<=\n)|(?<=[.!?] )", text):
        for start in range(0, len(piece), LENGTH):  # a single endless line
            cut = piece[start : start + LENGTH]
            if len(part) + len(cut) > LENGTH:
                if part.strip():
                    yield part.strip()
                part = ""
            part += cut
    if sum(c.isalnum() for c in part) > 2:
        yield part.strip()
