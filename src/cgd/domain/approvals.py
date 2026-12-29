"""Recognises whether the user says yes or no to an approval request, without the model.

Every single word has to belong to such an answer. Therefore neither a longer sentence nor a
question or a television permits anything just because "ja" or "erlauben" occurs in it.
"""

import re
from dataclasses import dataclass
from typing import Literal

MAX_WORDS = 10


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


@dataclass(frozen=True, slots=True)
class Spoken:
    decision: Literal["once", "task", "deny"]
    is_explicit: bool = False  # says that it is permitted, not only "ja"


_EXPLICIT = _words(
    "erlauben erlaube erlaubt erlaubnis freigeben freigegeben bestätigen bestätige bestätigt "
    "genehmigen genehmigt zulassen allow approve approved confirm"
)
_YES = _words("ja jawohl jap jep yes einverstanden")
# "okay" and "genau" also show that somebody is listening, so they are not enough on their own.
_YES_FILLERS = _words(
    "ok okay klar gerne genau natürlich bitte das es dies diese dieser diesen aktion mal nur "
    "einmal einmalig jetzt cgd hey ich dir du darfst please it this"
)
_ORDERS = re.compile(r"\b(?:mach|tu|führ)e? (?:das|es)(?: aus)?\b|\b(?:do it|go ahead)\b")
_TASK = re.compile(
    r"\b(?:für |in )?(?:diese|dieser|die|der|die ganze|der ganzen) (?:aktuellen? )?"
    r"(?:aufgabe|sitzung)\b|\bfor this (?:task|session)\b"
)
_NO = _words(
    "nein nee nö ablehnen abgelehnt ablehne lehne abbrechen abbruch brich verbieten verboten "
    "nicht no deny reject cancel"
)
_NO_FILLERS = _words(
    "ab stopp stop halt lieber auf keinen fall danke erlauben erlaube erlaubt freigeben "
    "bestätigen zulassen ausführen machen mach tun tu lass lassen will möchte soll sollst "
    "diese aufgabe für ich das es bitte jetzt cgd hey du nur mal dies aktion please it this"
)


def spoken_answer(text: str) -> Spoken | None:
    """The answer, or None if it is not perfectly clear."""
    plain = " ".join(re.findall(r"\w+", text.casefold()))
    words = plain.split()
    if not words or len(words) > MAX_WORDS or "?" in text:
        return None
    if _NO & set(words):
        return Spoken("deny") if set(words) <= _NO | _NO_FILLERS else None
    is_task = bool(_TASK.search(plain))
    rest, orders = _ORDERS.subn(" ", _TASK.sub(" ", plain))
    left = set(rest.split())
    is_explicit = bool(left & _EXPLICIT)
    if not left <= _EXPLICIT | _YES | _YES_FILLERS:
        return None
    if not (is_explicit or is_task or orders or left & _YES):
        return None
    return Spoken("task" if is_task else "once", is_explicit)
