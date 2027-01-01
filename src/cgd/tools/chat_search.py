"""Lets the user find a conversation in the sidebar, by its words and by what it is about."""

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from cgd.domain.errors import ModelError
from cgd.domain.models import SessionInfo
from cgd.domain.passages import Area, Hit
from cgd.domain.ports import Archive, Embedder
from cgd.tools.recall import COMMON

Mode = Literal["hybrid", "words", "meaning"]
Kind = Literal["words", "meaning", "both"]

SHOWN = 50
COMPARED = 300  # passages
MAX_TERMS = 12
SNIPPET = 150  # characters
BEFORE = 45  # of them in front of the first word that was found
MIN_LETTERS = 3  # fewer have no meaning that could be compared
# Less likely chats are left out next to one that fits much better.
OF_THE_BEST = 0.6
CONVERSATIONS = Area("conversations")
MONTHS = (
    *("januar", "februar", "märz", "april", "mai", "juni", "juli", "august", "september"),
    *("oktober", "november", "dezember"),
)
DAYS = "montag", "dienstag", "mittwoch", "donnerstag", "freitag", "samstag", "sonntag"
ATTACHED = re.compile(r"\s*\[Anhang:.*$", re.DOTALL)
# How `of_turn` marks question and answer, and what is only formatting.
LABELS = re.compile(r"^(?:Frage|Antwort): |\nAntwort: (?:\(keine\)$)?")
MARKDOWN = re.compile(r"[*`]+|(?<!\w)_+|_+(?!\w)|^\s*(?:#+ |-{3,}\s*$)|\|", re.MULTILINE)
MISSING = (
    "Nur wörtlich gesucht. Für die Suche nach Bedeutung fehlt das Modell, einmal installieren "
    "mit: python cgd.py get-search"
)


@dataclass(frozen=True, slots=True)
class FoundChat:
    session: SessionInfo
    kind: Kind
    turn_id: int = 0  # 0: only the title or the date fits
    pieces: tuple[str, ...] = ()  # of the snippet; every second one is what was looked for


class ChatSearch:
    def __init__(self, archive: Archive, embedder: Embedder):
        self._archive = archive
        self._embedder = embedder

    def find(self, query: str, mode: Mode = "hybrid") -> tuple[list[FoundChat], str]:
        """The best first, and a note if the search by meaning was not possible."""
        terms = terms_of(query)
        if not terms:
            return [], ""
        close, note = list[Hit](), ""
        if mode != "words":
            try:
                close = self._by_meaning(query)
            except ModelError as e:
                note = str(e)
        chats = {s.id: s for s in self._archive.conversations(None, None, None, 1_000_000)}
        said: dict[int, Hit | None] = {}
        if mode != "meaning" or note:
            said = self._by_words(" ".join(query.split()), terms, chats)
        meant = {hit.session_id: hit for hit in close if hit.session_id in chats}
        # The scores of both cannot be compared, their order can. What was typed literally counts
        # twice, so that it stays above what is only similar.
        scores: dict[int, float] = {}
        for weight, ranking in ((2, said), (1, meant)):
            for rank, number in enumerate(ranking, 1):
                scores[number] = scores.get(number, 0) + weight / (60 + rank)
        found: list[FoundChat] = []
        for number in sorted(scores, key=lambda i: -scores[i])[:SHOWN]:
            kind = "meaning" if number not in said else "both" if number in meant else "words"
            hit = said.get(number) or meant.get(number)
            pieces = pieces_of(hit.text, terms) if hit else ()
            found.append(FoundChat(chats[number], kind, hit.turn_id if hit else 0, pieces))
        return found, note

    def _by_words(
        self, phrase: str, terms: Sequence[str], chats: dict[int, SessionInfo]
    ) -> dict[int, Hit | None]:
        """Chats that contain every term in title, date or text, each with its best passage."""
        heads = {
            number: fold(f"{_title(s)} {_dates(s.last_active)}") for number, s in chats.items()
        }
        left = set(chats)
        passages: dict[int, dict[int, int]] = {}  # of each chat, with the number of terms in them
        for term in terms:
            inside: set[int] = set()
            for number, passage in self._archive.containing(term):
                inside.add(number)
                counts = passages.setdefault(number, {})
                counts[passage] = counts.get(passage, 0) + 1
            left &= inside | {number for number, head in heads.items() if fold(term) in head}
        best = {
            number: max(passages[number], key=lambda i: (passages[number][i], -i))
            for number in left
            if number in passages
        }
        hits = {hit.session_id: hit for hit in self._archive.hits(list(best.values()))}
        whole = fold(phrase)

        def order(number: int) -> tuple[bool, bool, datetime]:
            text = fold(" ".join(hits[number].text.split())) if number in hits else ""
            head = heads[number]
            in_title = all(fold(term) in head for term in terms)
            return whole in head or whole in text, in_title, chats[number].last_active

        return {number: hits.get(number) for number in sorted(left, key=order, reverse=True)}

    def _by_meaning(self, query: str) -> list[Hit]:
        """The best passage of each chat that is about the same."""
        if sum(c.isalnum() for c in query) < MIN_LETTERS:
            return []
        if not self._embedder.is_installed:
            raise ModelError(MISSING)
        vectors = self._archive.vectors(CONVERSATIONS, self._embedder.name)
        close = self._embedder.fitting(query, vectors)
        least = close[0][1] * OF_THE_BEST if close else 0
        best: dict[int, Hit] = {}
        for hit in self._archive.hits([i for i, likeness in close if likeness >= least][:COMPARED]):
            best.setdefault(hit.session_id, hit)
        return list(best.values())


def terms_of(query: str) -> list[str]:
    """Words as typed, so "KV-Cache" and "31.12.2026" stay whole. All of them have to occur."""
    words = [word.strip("„“”\"'«».,;:!?()[]…") for word in query.lower().split()]
    words = [word for word in words if any(c.isalnum() for c in word)]
    return list(dict.fromkeys([w for w in words if w not in COMMON] or words))[:MAX_TERMS]


def fold(text: str) -> str:
    """Without capitals and accents, and exactly as long as before."""
    if text.isascii():
        return text.lower()
    return "".join(unicodedata.normalize("NFD", c)[0].lower()[0] for c in text)


def pieces_of(passage: str, terms: Sequence[str]) -> tuple[str, ...]:
    """A short part of a passage around the first term, divided at everything that fits."""
    text = " ".join(MARKDOWN.sub("", LABELS.sub("\n", passage)).split())
    wanted = re.compile("|".join(re.escape(fold(t)) for t in sorted(terms, key=len, reverse=True)))
    first = wanted.search(fold(text))
    start = max(0, first.start() - BEFORE) if first else 0
    if start:
        start = text.find(" ", start, first.start() if first else None) + 1 or start
    part = text[start : start + SNIPPET]
    pieces, end = list[str](), 0
    for match in wanted.finditer(fold(part)):
        pieces += [part[end : match.start()], part[match.start() : match.end()]]
        end = match.end()
    pieces.append(part[end:])
    pieces[0] = ("… " if start else "") + pieces[0]
    pieces[-1] += " …" if start + SNIPPET < len(text) else ""
    return tuple(pieces)


def _title(session: SessionInfo) -> str:
    return ATTACHED.sub("", session.title)


def _dates(at: datetime) -> str:
    """As in the sidebar, and as one would say it."""
    at = at.astimezone()
    return (
        f"{at:%d.%m.%Y}, {at:%H:%M} {at.day}.{at.month}.{at.year} {at:%Y-%m-%d} "
        f"{DAYS[at.weekday()]} {at.day}. {MONTHS[at.month - 1]} {at.year}"
    )
