"""Whether a click goes where it is meant to go."""

import re
from difflib import SequenceMatcher

from cgd.tools.screen import Item, is_alike, letters, numbers

SAME_GOAL = 0.9
# These only say something. A click on them is meant for something else, except if the program
# shows by highlighting that there is more.
ZONE = re.compile(
    r"(?:\W*(?:MEZ|MESZ|CET|CEST|UTC|GMT)(?:\s*[+-]?\s*\d{1,2}(?::?\d{2})?)?\b\W*)+", re.I
)
WEEKDAY = re.compile(r"\W*(?:mo|di|mi|do|fr|sa|so|mon|tue|wed|thu|fri|sat|sun)\W*", re.IGNORECASE)
MONTH = (
    r"(?:jan|feb|mär|mar|apr|mai|may|jun|jul|aug|sep|okt|oct|nov|dez|dec)[a-zäé]*"  # and the rest
)
DATE = re.compile(rf"\b\d{{1,2}}\.?\s*{MONTH}\b|\b{MONTH}\.?\s*\d{{1,2}}\b", re.IGNORECASE)
TIME_GOAL = re.compile(r"uhrzeit|endzeit|startzeit|anfangszeit|\b(?:start|end)\s?time\b", re.I)
DATE_GOAL = re.compile(r"datum|\btag\b|\bdate\b|\bday\b", re.IGNORECASE)
DAY_IN_GOAL = re.compile(rf"\b(\d{{1,2}})(?:\.|\s*{MONTH})", re.IGNORECASE)
FILLERS = frozenset(
    {
        "der", "die", "das", "den", "dem", "des", "ein", "eine", "einen", "auf", "in", "im", "an",
        "am", "um", "zu", "von", "für", "und", "uhr", "mit", "the", "a", "to", "on", "of", "for",
        "at", "set", "ändern", "setzen", "stellen", "einstellen", "wählen", "auswählen",
        "anpassen", "eingeben", "eintragen", "öffnen", "klicken", "anklicken", "festlegen",
        "korrigieren", "change", "select", "open", "enter", "pick", "click", "adjust",
    }
)  # fmt: skip
SAVE_GOAL = re.compile(r"(?:\w+\s+){0,3}(?:speichern|save|sichern)\W*", re.IGNORECASE)
SAVES = re.compile(
    r"speicher|sicher|save|\bok\b|fertig|done|bestätig|confirm|übernehm|erstell|create|hinzufüg|add",
    re.IGNORECASE,
)
SAVE_BUTTON = re.compile(r"\W*(?:speichern|sichern|save)\W*", re.IGNORECASE)
CLOSES = re.compile(r"schließ|close|abbrech|cancel|verwerf", re.IGNORECASE)
CROSS = re.compile(r"\W*[x×✕✖]?\W*", re.IGNORECASE)
SAVED = re.compile(
    r"\b(?:gespeichert|gesichert|(?:termin|ereignis|kontakt|eintrag)\s(?:wurde\s)?"
    r"(?:erstellt|hinzugefügt|aktualisiert)|(?:event|changes?|appointment)\s(?:was\s|were\s)?"
    r"(?:saved|created|updated)|saved)\b",
    re.IGNORECASE,
)
NOT_SAVED = re.compile(r"\b(?:nicht|noch|un|not|nie|zuletzt|last|automatisch)\b", re.IGNORECASE)


ARROWS = frozenset("<>‹›«»←→+")


def fits(label: str, target: str) -> bool:
    """Whether a description could mean this text. A single letter in it is not enough."""
    a, b = letters(label), letters(target)
    if a and a == b:
        return True
    if not a or not b:
        return label.strip() == target.strip()
    said, meant = numbers(label), numbers(target)
    if not (said <= meant or meant <= said):
        return False  # "2. Januar" is not "12. Januar"
    if min(len(a), len(b)) < 4:
        short, long = (a, target) if len(a) < len(b) else (b, label)
        is_word = len(short) > 1 or short.isdigit()
        return is_word and short in map(letters, re.split(r"[\s.,:/()„“\"'-]+", long))
    if a in b or b in a or is_alike(label, target):
        return True
    words = {letters(word) for word in target.split()}
    return any(len(word) > 3 and word in a for word in words)


def is_scrap(item: Item) -> bool:
    """Whether what was read here may not be a text at all."""
    plain = letters(item.text)
    return item.is_unsure or (len(plain) < 2 and not plain.isdigit())


def is_mere_label(label: str, goal: str) -> bool:
    """Whether a text looks like a sign, a unit or a scrap instead of something to click on."""
    text = label.strip()
    if not text or (CLOSES.search(goal) and CROSS.fullmatch(text)):
        return False
    plain = letters(text)
    if plain.isdigit() or text in ARROWS:
        return False  # a day, or a page
    if ZONE.fullmatch(text) or WEEKDAY.fullmatch(text) or len(plain) < 2:
        return True
    words = text.split()
    has_no_word = len(words) > 2 and max(len(letters(w)) for w in words) < 3
    is_middle_of_sentence = len(words) > 3 and text[0].islower()
    return has_no_word or is_middle_of_sentence


def contradiction(label: str, goal: str) -> str:
    """Why a text cannot be what a step needs, or an empty text."""
    if not label:
        return ""
    if TIME_GOAL.search(goal) and not DATE_GOAL.search(goal) and DATE.search(label):
        return "Das ist ein Datum, gesucht ist aber eine Uhrzeit."
    days = {int(day) for day in DAY_IN_GOAL.findall(goal)}
    plain = letters(label)
    is_day = plain.isdigit() and 1 <= int(plain) <= 31 and len(plain) <= 2
    if days and is_day and int(plain) not in days and not TIME_GOAL.search(goal):
        return "Das ist ein anderer Tag."
    if SAVE_GOAL.fullmatch(goal.strip()) and not SAVES.search(label):
        return "Das ist kein Knopf zum Speichern."
    return ""


def same_goal(a: str, b: str) -> bool:
    """Whether two descriptions are about the same step, also in other words."""
    if (first := _subject(a)) and (second := _subject(b)):
        a, b = first, second
    a, b = letters(a), letters(b)
    return a == b or SequenceMatcher(None, a, b).ratio() >= SAME_GOAL


def _subject(goal: str) -> str:
    """What a step is about: "Die Endzeit auf 12:00 setzen" is about "endzeit"."""
    has_value = TIME_GOAL.search(goal) or DATE_GOAL.search(goal)
    words = re.findall(r"[^\W\d]+" if has_value else r"\w+", goal.casefold())
    return " ".join(word for word in words if word not in FILLERS)


def is_save_button(label: str) -> bool:
    return SAVE_BUTTON.fullmatch(label) is not None


def says_saved(text: str) -> bool:
    """A short message such as "Termin gespeichert", not a menu or a sentence about saving."""
    return len(text) < 80 and SAVED.search(text) is not None and not NOT_SAVED.search(text)
