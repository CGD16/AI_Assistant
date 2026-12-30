"""Finds files and folders by a keyword, also if it is spoken or not spelled exactly."""

import re
import time
from collections.abc import Callable, Iterable
from difflib import SequenceMatcher

UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue"})
SEPARATORS = re.compile(r"[\W_]+")
NUMBER = re.compile(r"^\d+ (?=\S)")  # as in "05 - Name"
SIMILAR = 0.8

Entry = tuple[str, bool]  # way from where the search starts, and whether it is a folder


def plain(text: str) -> str:
    return SEPARATORS.sub(" ", text.casefold().translate(UMLAUTS)).strip()


def ranked(entries: Iterable[Entry], query: str, deadline: float = float("inf")) -> list[Entry]:
    """What fits, best first: the same name, whole words, parts of words, words spread over the
    way to it. Folders come before files. Similar names only count if nothing else fits."""
    entries = list(entries)
    rate = _rate(query)
    found = [(rank, entry) for entry in entries if (rank := rate(entry)) is not None]
    if not found:
        found = _similar(entries, plain(query), deadline)
    found.sort(key=lambda hit: (hit[0], not hit[1][1], hit[1][0].count("/"), hit[1][0]))
    return [entry for _, entry in found]


def _rate(query: str) -> Callable[[Entry], float | None]:
    needle, wanted = query.casefold(), plain(query)
    words = wanted.split()
    joined = "".join(words)
    exact = [part for part in needle.split() if "." in part]
    around = set(plain(" ".join(p for p in needle.split() if "." not in p)).split())

    def rate(entry: Entry) -> float | None:
        way, is_folder = entry
        name = way.rpartition("/")[2]
        # Whoever types a dot means the exact name or its ending, maybe with folders before it.
        if exact or not words:
            if not exact or needle in name.casefold():
                return 0 if name.casefold() == needle else 2 if needle in name.casefold() else None
            is_there = all(part in name.casefold() for part in exact)
            return 3 if is_there and around <= set(plain(way).split()) else None
        text = plain(name)
        stem = text if is_folder else plain(name.rpartition(".")[0] or name)
        if wanted in (stem, NUMBER.sub("", stem)):
            return 0
        if all(word in text for word in words):
            return 1 if set(words) <= set(text.split()) else 2
        if len(joined) > 4 and joined in text.replace(" ", ""):
            return 2
        if len(words) > 1 and not set(words).isdisjoint(text.split()):
            return 3 if set(words) <= set(plain(way).split()) else None
        return None

    return rate


def _similar(entries: list[Entry], wanted: str, deadline: float) -> list[tuple[float, Entry]]:
    if len(wanted) < 4:
        return []
    found: list[tuple[float, Entry]] = []
    matcher = SequenceMatcher(b=wanted, autojunk=False)
    # Folders first, in case the time is not enough for all files.
    for way, is_folder in sorted(entries, key=lambda entry: not entry[1]):
        if time.monotonic() > deadline:
            break
        name = way.rpartition("/")[2]
        text = NUMBER.sub("", plain(name if is_folder else name.rpartition(".")[0] or name))
        if abs(len(text) - len(wanted)) > len(wanted) // 3:
            continue
        matcher.set_seq1(text)
        if matcher.quick_ratio() >= SIMILAR and (ratio := matcher.ratio()) >= SIMILAR:
            found.append((round(1 - ratio, 1), (way, is_folder)))
    return found
