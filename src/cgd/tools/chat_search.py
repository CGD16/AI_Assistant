"""Lets the user find a conversation in the sidebar, by its words and by what it is about."""

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from cgd.domain.errors import ModelError
from cgd.domain.models import SessionInfo
from cgd.domain.passages import Area, Hit, of_turn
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
OWN_TITLE = 1.25  # how much more a title counts that the user has given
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
        self._titles: dict[str, bytes] = {}  # their vectors, only as long as they are in use

    def find(
        self, query: str, mode: Mode = "hybrid", archived: bool = True
    ) -> tuple[list[FoundChat], str]:
        """The best first, and a note if the search by meaning was not possible."""
        terms = terms_of(query)
        if not terms:
            return [], ""
        everything = self._archive.conversations(None, None, None, 1_000_000)
        chats = {s.id: s for s in everything if archived or not s.is_archived}
        meant, note = dict[int, Hit | None](), ""
        if mode != "words":
            try:
                meant = self._by_meaning(query, chats)
            except ModelError as e:
                note = str(e)
        said: dict[int, Hit | None] = {}
        if mode != "meaning" or note:
            said = self._by_words(" ".join(query.split()), terms, chats)
        named = [number for number in said if _is_named(chats[number], terms)]
        # The scores of both cannot be compared, their order can. What was typed literally counts
        # twice, so that it stays above what is only similar, and in a title of the user once more.
        scores: dict[int, float] = {}
        for weight, ranking in ((2, said), (1, meant), (2, named)):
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
        """Chats with every term in title, date, group or text, each with its best passage."""
        names = {group.id: group.name for group in self._archive.groups()}
        heads = {
            number: fold(
                f"{_title(s)} {_dates(s.last_active)} {names.get(s.section_id or 0, '')} "
                f"{names.get(s.project_id or 0, '')}"
            )
            for number, s in chats.items()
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

        def order(number: int) -> tuple[bool, bool, bool, datetime]:
            text = fold(" ".join(hits[number].text.split())) if number in hits else ""
            head = heads[number]
            in_title = all(fold(term) in head for term in terms)
            is_whole = whole in head or whole in text
            return _is_named(chats[number], terms), is_whole, in_title, chats[number].last_active

        return {number: hits.get(number) for number in sorted(left, key=order, reverse=True)}

    def _by_meaning(self, query: str, chats: dict[int, SessionInfo]) -> dict[int, Hit | None]:
        """Chats that are about the same, each with its best passage unless only the title fits."""
        if sum(c.isalnum() for c in query) < MIN_LETTERS:
            return {}
        if not self._embedder.is_installed:
            raise ModelError(MISSING)
        vectors = self._archive.vectors(CONVERSATIONS, self._embedder.name)
        close = self._embedder.fitting(query, vectors)
        titles = {
            number: likeness * OWN_TITLE
            for number, likeness in self._embedder.fitting(query, self._title_vectors(chats))
        }
        top = max([*titles.values(), *(likeness for _, likeness in close[:1])], default=0)
        likely = {i: likeness for i, likeness in close if likeness >= top * OF_THE_BEST}
        scores = {number: score for number, score in titles.items() if score >= top * OF_THE_BEST}
        best: dict[int, Hit | None] = dict.fromkeys(scores)
        for hit in self._archive.hits(list(likely)[:COMPARED]):
            if hit.session_id in chats and best.get(hit.session_id) is None:
                best[hit.session_id] = hit
                scores[hit.session_id] = max(scores.get(hit.session_id, 0), likely[hit.id])
        return {number: best[number] for number in sorted(scores, key=lambda i: -scores[i])}

    def _title_vectors(self, chats: dict[int, SessionInfo]) -> list[tuple[int, bytes]]:
        """Of the titles that the user has given. All others are the first question anyway."""
        titles = {number: s.title for number, s in chats.items() if s.title_is_custom}
        known = {title: self._titles[title] for title in titles.values() if title in self._titles}
        if new := list(dict.fromkeys(t for t in titles.values() if t not in known)):
            texts = [of_turn(title, "Gern.")[0].text for title in new]  # as what is compared
            known |= zip(new, self._embedder.of_passages(texts), strict=True)
        self._titles = known
        return [(number, known[title]) for number, title in titles.items()]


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


def _is_named(session: SessionInfo, terms: Sequence[str]) -> bool:
    """Whether all of it is in the title that the user has given."""
    title = fold(session.title)
    return session.title_is_custom and all(fold(term) in title for term in terms)


def _title(session: SessionInfo) -> str:
    return ATTACHED.sub("", session.title)


def _dates(at: datetime) -> str:
    """As in the sidebar, and as one would say it."""
    at = at.astimezone()
    return (
        f"{at:%d.%m.%Y}, {at:%H:%M} {at.day}.{at.month}.{at.year} {at:%Y-%m-%d} "
        f"{DAYS[at.weekday()]} {at.day}. {MONTHS[at.month - 1]} {at.year}"
    )
