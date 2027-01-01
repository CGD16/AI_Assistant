"""Reads the list of chats in WhatsApp, without opening one: that would mark it as read.

The list shows a name, a time and the beginning of the last message. Only messages of today have a
time; older ones show a day instead.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, time

import numpy as np
from PIL import Image

from cgd.tools.screen import Item, is_alike, letters
from cgd.tools.windows import Box

UNREAD = re.compile(r"\W*(?:ungelesen|unread)(?:\W+\d{1,3}\+?)?\W*", re.IGNORECASE)
ALL = re.compile(r"\W*(?:alle|all)\W*", re.IGNORECASE)
OTHER_FILTERS = re.compile(
    r"\W*(?:favoriten|gruppen|favou?rites|groups)(?:\W+\d{1,3}\+?)?\W*", re.IGNORECASE
)
SEARCH = re.compile(
    r"\b(?:such\w*\s+oder\s+neue\w*|nach\s+chats?\s+suchen|chats?\s+(?:durch)?suchen"
    r"|search\s+or\s+start|ask\s+meta\s+ai\s+or\s+search|meta\s+ai\s+fragen)\b",
    re.IGNORECASE,
)
LOGIN = re.compile(
    r"qr-?\s?code|mit\s+telefonnummer\s+(?:anmelden|verknüpfen)|(?:link|log\s?in)\s+with\s+phone"
    r"|gerät\s+(?:hinzufügen|verknüpfen)|link\s+a\s+device",
    re.IGNORECASE,
)
USE_HERE = re.compile(r"\W*(?:hier\s+(?:verwenden|nutzen|benutzen)|use\s+here)\W*", re.IGNORECASE)
NONE = re.compile(r"\b(?:keine\s+(?:ungelesenen|chats)|no\s+(?:unread|chats))\b", re.IGNORECASE)
TIME = re.compile(r"(\d{1,2})\s?[:.]\s?(\d{2})(?:\s*([ap])\.?m\.?|\s*uhr)?", re.IGNORECASE)
OLDER = re.compile(
    r"(?:gestern|yesterday|(?:mon|diens|donners|frei|sams|sonn)tag|mittwoch"
    r"|(?:mon|tues|wednes|thurs|fri|satur|sun)day|\d{1,4}[./-]\d{1,2}[./-]\d{2,4})\.?",
    re.IGNORECASE,
)
CUT = re.compile(r"(?:…|\.{2,})\W*$")
COLUMN = 14  # pixels by which the right edges of the times may differ
TINT = 10  # of 255, by which the chosen filter is greener than grey
GREEN = 40  # of 255, for a single point of a green time
GREEN_POINTS = 8


@dataclass(frozen=True, slots=True)
class Chat:
    """One entry of the list, with the last message only."""

    name: str
    when: str  # as it stands there
    preview: str = ""
    count: int | None = None  # of unread messages, if it could be read
    is_today: bool = False
    is_unclear: bool = False  # the time was not readable
    is_green: bool = False  # the time has the colour of unread messages
    is_unsure: bool = False  # the name or text may be misread

    @property
    def is_cut(self) -> bool:
        return CUT.search(self.preview) is not None


@dataclass(frozen=True, slots=True)
class Pane:
    """The part of a picture with the list of chats."""

    chats: tuple[Chat, ...]
    items: tuple[Item, ...]  # the texts in the list
    unread: Item | None  # the filter
    all: Item | None
    centre: tuple[int, int] | None  # where the wheel scrolls it; None: there is nothing to scroll

    @property
    def is_empty(self) -> bool:
        """Whether the program itself says so. An unreadable list is something else."""
        return not self.chats and any(NONE.search(i.text) for i in self.items)


def find_pane(image: Image.Image, items: Sequence[Item], box: Box, now: datetime) -> Pane | None:
    """The list in a window, by its filters or search field. None: this is something else."""
    left, top, right, bottom = box
    inside = [i for i in items if left <= i.centre[0] < right and top <= i.centre[1] < bottom]
    unread, everything = _filters(inside)
    search = next((i for i in inside if SEARCH.search(i.text)), None)
    if (anchor := unread or search) is None:
        return None
    start = min(i.left for i in (everything, search, anchor) if i) - 2 * COLUMN
    below = [i for i in inside if i.top > anchor.bottom and i.left >= start]
    times = _times(below)
    edge = max((t.right for t in times), default=right) + COLUMN
    listed = [i for i in below if i.right <= edge + COLUMN]
    centre = None
    if times:
        middle = (times[0].top + bottom) // 2
        centre = (start + edge) // 2, middle
    return Pane(_chats(image, listed, times, now), tuple(listed), unread, everything, centre)


def _filters(items: Sequence[Item]) -> tuple[Item | None, Item | None]:
    """ "Ungelesen" and "Alle". Only side by side: a chat may be called like one of them."""
    for unread in items:
        if not UNREAD.fullmatch(unread.text):
            continue
        row = [i for i in items if abs(i.centre[1] - unread.centre[1]) <= _height(unread)]
        everything = next((i for i in row if ALL.fullmatch(i.text) and i.left < unread.left), None)
        if everything or any(OTHER_FILTERS.fullmatch(i.text) for i in row):
            return unread, everything
    return None, None


def is_chosen(image: Image.Image, label: Item) -> bool:
    """Whether a filter is highlighted, which WhatsApp does with a green background."""
    area = image.crop((label.left - 4, label.top - 3, label.right + 4, label.bottom + 3))
    red, green, blue = np.asarray(area.convert("RGB"), dtype=np.int16).reshape(-1, 3).T
    return float(np.median(green - (red + blue) / 2)) > TINT


def _times(items: Sequence[Item]) -> list[Item]:
    """The times at the right edge of the list. In an open chat further right, there are others."""
    found: list[list[Item]] = []
    for item in items:
        if not (TIME.fullmatch(item.text.strip()) or OLDER.fullmatch(item.text.strip())):
            continue
        if not any(_is_beside(other, item) for other in items):
            continue  # such as the length of a voice message
        group = next((g for g in found if abs(g[0].right - item.right) <= COLUMN), None)
        if group:
            group.append(item)
        else:
            found.append([item])
    if not found:
        return []
    most = max(map(len, found))
    column = min((g for g in found if len(g) >= min(2, most)), key=lambda g: g[0].right)
    edge = column[0].right
    # One that was misread still stands in the column.
    unclear = [
        i
        for i in items
        if i not in column
        and abs(i.right - edge) <= COLUMN
        and sum(c.isdigit() for c in i.text) >= 3
        and len(i.text.strip()) <= 10
        and any(_is_beside(other, i) for other in items)
    ]
    return sorted([*column, *unclear], key=lambda i: i.top)


def _is_beside(name: Item, when: Item) -> bool:
    """Whether a name stands in the same row, to the left of the time."""
    is_level = abs(name.centre[1] - when.centre[1]) <= 0.8 * max(_height(name), _height(when))
    return name is not when and is_level and name.right <= when.left and bool(letters(name.text))


def _chats(
    image: Image.Image, items: Sequence[Item], times: Sequence[Item], now: datetime
) -> tuple[Chat, ...]:
    chats: list[Chat] = []
    gaps = [b.top - a.top for a, b in zip(times, times[1:], strict=False)]
    usual = sorted(gaps)[len(gaps) // 2] if gaps else 6 * _height(times[0]) if times else 0
    for number, when in enumerate(times):
        names = sorted((i for i in items if _is_beside(i, when)), key=lambda i: i.left)
        begin = names[0].left
        gap = min(gaps[number] if number < len(gaps) else usual, usual)
        row = [
            i
            for i in items
            if when.bottom < i.centre[1] < when.top + 0.85 * gap and i not in names
        ]  # fmt: skip
        badge = next(
            (i for i in row if i.left >= when.left - COLUMN and i.text.strip().isdigit()), None
        )
        texts = sorted(
            (i for i in row if i is not badge and i.left >= begin - COLUMN),
            key=lambda i: (round(i.centre[1] / max(8, _height(when))), i.left),
        )
        label = when.text.strip()
        today = _is_today(label, now)
        chats.append(
            Chat(
                " ".join(i.text for i in names),
                label,
                " ".join(i.text for i in texts),
                int(badge.text) if badge else None,
                is_today=today is True,
                is_unclear=today is None,
                is_green=_is_green(image, when),
                is_unsure=any(i.is_unsure for i in (*names, *texts, when)),
            )
        )
    return tuple(chats)


def _is_today(label: str, now: datetime) -> bool | None:
    """None if it is neither a day nor a time that has been today."""
    if OLDER.fullmatch(label):
        return False
    if (found := TIME.fullmatch(label)) is None:
        return None
    hour, minute = int(found[1]), int(found[2])
    if half := found[3]:
        hour = hour % 12 + (12 if half.lower() == "p" else 0)
    if hour > 23 or minute > 59 or time(hour, minute) > now.time():
        return None
    return True


def _is_green(image: Image.Image, label: Item) -> bool:
    area = image.crop((label.left, label.top, label.right, label.bottom)).convert("RGB")
    red, green, blue = np.asarray(area, dtype=np.int16).reshape(-1, 3).T
    return int((green - np.maximum(red, blue) > GREEN).sum()) >= GREEN_POINTS


def _height(item: Item) -> int:
    return max(8, item.bottom - item.top)


def added(known: Sequence[Chat], new: Sequence[Chat]) -> list[Chat]:
    """All entries, each one once, with the longer text if one was cut off at the edge."""
    chats = list(known)
    for chat in new:
        for place, old in enumerate(chats):
            is_same = letters(old.name) == letters(chat.name) or is_alike(old.name, chat.name)
            if is_same and old.when == chat.when:
                if len(chat.preview) > len(old.preview):
                    chats[place] = replace(chat, count=chat.count or old.count)
                break
        else:
            chats.append(chat)
    return chats


def is_longer(known: Sequence[Chat], new: Sequence[Chat]) -> bool:
    return len(added(known, new)) > len(known)


def told(chats: Sequence[Chat], *, is_filtered: bool) -> str:
    """What the model gets. With the filter, everything that is listed is unread."""
    unread = [c for c in chats if is_filtered or c.is_green]
    today = [c for c in unread if c.is_today]
    unclear = [c for c in unread if c.is_unclear]
    older = [c for c in unread if not (c.is_today or c.is_unclear)]
    lines = [f"Ungelesen von heute, seit 00:00 Uhr: {len(today) or 'keine Chats'}"]
    lines += map(_line, today)
    if unclear:
        lines += ["Ungelesen, aber die Uhrzeit ist nicht sicher lesbar:", *map(_line, unclear)]
    if older:
        names = ", ".join(f"{c.name} ({c.when})" for c in older[:5])
        lines.append(f"Ältere ungelesene Chats, nicht von heute: {names}")
    if not is_filtered:
        lines.append(
            "Der Filter „Ungelesen“ war nicht nutzbar. Ungelesenes ist an der grünen Uhrzeit "
            "erkannt; stummgeschaltete Chats können fehlen. Sag das dem Nutzer."
        )
    return "\n".join(lines)


def _line(chat: Chat) -> str:
    unsure = " (?)" if chat.is_unsure else ""
    text = f"„{chat.preview}“" if chat.preview else "Text nicht lesbar"
    notes: list[str] = []
    if chat.count and chat.count > 1:
        notes.append(f"{chat.count} ungelesene, zu sehen ist nur die letzte")
    if chat.is_cut:
        notes.append("gekürzt")
    return f"- {chat.when} | {chat.name} | {text}{unsure}" + (
        f" [{'; '.join(notes)}]" if notes else ""
    )
