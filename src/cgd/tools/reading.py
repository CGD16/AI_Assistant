"""Puts together what several views of the same window show while it is scrolled."""

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import replace
from datetime import date
from difflib import SequenceMatcher
from itertools import pairwise
from statistics import median

from cgd.domain.evidence import days_named
from cgd.tools.screen import Item, letters

SAME_COLUMN = 14  # pixels
OFFSET_STEP = 10
SAME_LINE = 8
STILL = 0.8  # of all texts, from which on the view counts as unchanged
VOTES = 2  # texts that have moved by the same distance
ALIKE = 0.75  # a text may be read a little differently in the next view
NEW_PART = 0.25  # of a row, below which it is only read differently
MAX_CHARACTERS = 14_000
HEADERS = 3  # days side by side, from which on a row is the head of a calendar
DAY = re.compile(
    r"(?:mo|di|mi|do|fr|sa|so|mon|tue|wed|thu|fri|sat|sun"
    r"|(?:mon|diens|donners|frei|sams|sonn)tag|mittwoch|(?:mon|tues|wednes|thurs|fri|satur|sun)day)"
    r"[.,]?\s*[\dOo]{0,2}\.?|\d{1,2}\.?\s*(?:mo|di|mi|do|fr|sa|so)\.?",
    re.IGNORECASE,
)
WEEKS = (
    ("mo", "di", "mi", "do", "fr", "sa", "so"),
    ("mon", "tue", "wed", "thu", "fri", "sat", "sun"),
)
POSITIONS = (
    "Alles Gelesene von oben nach unten. In Klammern steht die waagerechte Position von 0 bis "
    "1000: Gleiche Position heißt gleiche Spalte."
)
CLOCK = re.compile(r"\d{1,2}[:.]\d{2}(?:\s*(?:uhr|am|pm))?|\d{1,2}\s*(?:uhr|am|pm)", re.IGNORECASE)
# These show more in the same place. What may lead to another page, such as "Weiterlesen", or does
# anything else, is left to the model.
EXPANDS = re.compile(
    r"\W*(?:(?:mehr|weitere|alles)\s(?:an)?zeigen|(?:auf|aus)klappen|(?:show|see|view)\smore|expand"
    r"|\+\s?\d{1,3}(?:\s(?:weitere|mehr|more))?|\d{1,3}\s(?:weitere|more))\W*",
    re.IGNORECASE,
)


def is_expander(text: str) -> bool:
    return EXPANDS.fullmatch(text) is not None


def says(text: str, wanted: str) -> bool:
    """Whether a text contains what is looked for; something short only as a word of its own."""
    found, goal = letters(text), letters(wanted)
    if len(goal) > 3:
        return goal in found
    return bool(goal) and goal in {found, *map(letters, text.split())}


def moved(old: Sequence[Item], new: Sequence[Item]) -> int | None:
    """How far the contents have moved up, in pixels; None if nothing of the old is there.

    Headers and sidebars stay where they are, so they only count if nothing else has moved.
    """
    places: dict[str, list[Item]] = {}
    for item in old:
        places.setdefault(letters(item.text), []).append(item)
    votes: Counter[int] = Counter()
    named = 0
    for item in new:
        if len(name := letters(item.text)) < 2:
            continue
        named += 1
        distances = {
            round((before.top - item.top) / SAME_LINE)
            for before in places.get(name, [])
            if abs(before.left - item.left) <= SAME_COLUMN
        }
        votes.update(distances)

    def weight(distance: int) -> int:
        return sum(votes[distance + off] for off in (-1, 0, 1))

    if named and weight(0) >= STILL * named:
        return 0  # lists with the same text in every row would also fit one row further
    others = [d for d in votes if abs(d) > 1 and weight(d) >= VOTES]
    if others:
        best = max(others, key=lambda d: (weight(d), votes[d]))
        return best * SAME_LINE
    # Only what stays in place is left: either all of it, or a header above other contents.
    return 0 if weight(0) >= max(1, len(new) / 2) else None


class Collection:
    """The rows of all views from top to bottom, each one only once."""

    def __init__(self, width: int, today: date | None = None):
        self._width = width
        self._today = today
        self._rows: list[list[Item]] = []
        self._days: list[Item] = []  # the head of a calendar
        self._last: Sequence[Item] = ()

    @property
    def is_full(self) -> bool:
        return sum(len(i.text) + 8 for row in self._rows for i in row) > MAX_CHARACTERS

    @property
    def is_calendar(self) -> bool:
        return bool(self._days)

    @property
    def is_empty(self) -> bool:
        return not self._rows

    @property
    def text(self) -> str:
        """Small models mix up the columns of a calendar, so its days are told one by one."""
        days = self._by_day() if self._days else []
        return "\n".join(days or [POSITIONS, *map(self._describe, self._rows)])[:MAX_CHARACTERS]

    def _by_day(self) -> list[str]:
        days = _without_gaps(self._days)
        starts = [day.left for day in days]
        width = median(b - a for a, b in pairwise(starts))
        rest = [i for row in self._rows for i in row if i not in self._days]
        # Entries begin at the same distance from the name of their day, which may be centred.
        offsets = Counter(
            round((i.left - starts[0]) % width / OFFSET_STEP)
            for i in rest
            if i.left > starts[0] - width / 2 and not CLOCK.fullmatch(i.text)
        )
        if not offsets:
            return []
        offset = offsets.most_common(1)[0][0] * OFFSET_STEP
        if offset > width / 4:
            offset -= width  # they begin further left than the name
        begin = starts[0] + offset - 2 * OFFSET_STEP
        entries: list[list[str]] = [[] for _ in days]
        others: list[str] = []
        clock = ""
        for row in self._rows:
            if any(i in self._days for i in row):
                continue
            aside: list[str] = []
            for item in row:
                column = int((item.left - begin) // width)
                is_below = item.top > self._days[0].top  # above, there are buttons and the month
                if is_below and 0 <= column < len(entries) and item.left >= begin:
                    entries[column].append(f"{clock} {item.text}".strip())
                elif CLOCK.fullmatch(item.text):
                    clock = item.text
                else:
                    aside.append(item.text)
            if aside:
                others.append(" | ".join(aside))
        lines = [
            f"{day.text}{self._relative(day.text)}: {'; '.join(found) or 'kein Eintrag erkannt'}"
            for day, found in zip(days, entries, strict=True)
        ]
        note = (
            "Kalender nach Tagen. Die Uhrzeit ist die Zeile, in oder unter der ein Eintrag steht."
        )
        return [note, *lines, *(["Außerdem zu lesen:", *others] if others else [])]

    def _relative(self, name: str) -> str:
        """Small models also confuse today and tomorrow."""
        found = days_named(name, self._today) if self._today else []
        if not (self._today and found):
            return ""
        days = (found[0] - self._today).days
        return " (vorbei)" if days < 0 else {0: " (heute)", 1: " (morgen)"}.get(days, "")

    def go_back_to(self, items: Sequence[Item]) -> None:
        self._last = items

    def add(self, items: Sequence[Item], distance: int, *, above: bool = False) -> int:
        """Add the rows that were not in the view before. Returns how many there were."""
        new: list[list[Item]] = []
        for row in rows(items):
            if not self._days and _is_head(row):
                self._days = [i for i in row if DAY.fullmatch(i.text.strip())]
            fresh = sum(len(letters(i.text)) for i in row if not self._is_known(i, distance))
            total = sum(len(letters(i.text)) for i in row)
            if fresh and fresh >= NEW_PART * total:
                new.append(row)
        self._rows = [*new, *self._rows] if above else [*self._rows, *new]
        self._last = items
        return len(new)

    def _is_known(self, item: Item, distance: int) -> bool:
        for old in self._last:
            if abs(old.left - item.left) > 2 * SAME_COLUMN:
                continue
            off = old.top - item.top
            if abs(off - distance) <= 2 * SAME_LINE and _alike(old.text, item.text):
                return True
            if abs(off) <= SAME_LINE and letters(old.text) == letters(item.text):
                return True  # a header, or the bar at the side
        return False

    def _describe(self, row: Sequence[Item]) -> str:
        """With the position, which tells the column, for example the day in a calendar."""
        return " | ".join(f"{i.text} ({i.centre[0] * 1000 // self._width})" for i in row)


def _without_gaps(days: Sequence[Item]) -> list[Item]:
    """A day whose name was misread still has a column, or all days after it would be wrong."""
    width = min(b.left - a.left for a, b in pairwise(days))
    found = [days[0]]
    for before, day in pairwise(days):
        missing = round((day.left - before.left) / width) - 1
        for number in range(1, missing + 1):
            text = _later(before.text, number) or _later(day.text, number - missing - 1)
            text = text or f"{number}. Tag nach {before.text}, Name nicht lesbar"
            found.append(replace(before, text=text, left=before.left + number * width))
        found.append(day)
    return found


def _later(name: str, days: int) -> str:
    """The name of a day some days after or before another, such as "DI 5" after "MO 4"."""
    found = re.match(r"\W*([a-z]{2,3})[a-zä]*[.,]*\s*(\d{1,2})\b", name, re.IGNORECASE)
    if not found:
        return ""
    is_german = re.search("tag|mittwoch", name, re.IGNORECASE)
    short = found[1].lower()[: 2 if is_german else 3]
    week = next((w for w in WEEKS if short in w), None)
    if week is None:
        return ""
    number = int(found[2]) + days
    if not 1 <= number <= (28 if days > 0 else 31):
        return ""  # the month may end in between
    return f"{week[(week.index(short) + days) % 7].upper()} {number}"


def _is_head(row: Sequence[Item]) -> bool:
    """Whether a row names the days of a week. Not every one may be read correctly."""
    days = sum(DAY.fullmatch(i.text.strip()) is not None for i in row)
    return days >= HEADERS and days >= 0.6 * len(row)


def rows(items: Sequence[Item]) -> list[list[Item]]:
    """What stands side by side, from top to bottom and from left to right."""
    found: list[list[Item]] = []
    for item in sorted(items, key=lambda i: i.centre[1]):
        height = max(8, item.bottom - item.top)
        if found and item.centre[1] - found[-1][0].centre[1] <= height / 2:
            found[-1].append(item)
        else:
            found.append([item])
    return [sorted(row, key=lambda i: i.left) for row in found]


def _alike(a: str, b: str) -> bool:
    a, b = letters(a), letters(b)
    return a == b or SequenceMatcher(None, a, b).ratio() >= ALIKE
