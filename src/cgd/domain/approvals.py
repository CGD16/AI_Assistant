"""Recognises whether the user says yes or no to an approval request, without the model.

The answer may have several sentences and many forms, but every single word has to belong to such
an answer. Therefore neither a condition nor a question or a television permits anything just
because "ja" or "erlauben" occurs in it.
"""

import re
from dataclasses import dataclass
from typing import Literal

MAX_WORDS = 30
MAX_REPEATS = 4  # speech recognition repeats a word endlessly if it hears only noise


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


@dataclass(frozen=True, slots=True)
class Spoken:
    decision: Literal["once", "task", "session", "deny"]
    is_explicit: bool = False  # says that it is permitted, not only "ja"


_EXPLICIT = _words(
    "erlauben erlaube erlaubt erlaubnis freigeben freigegeben bestätigen bestätige "
    "bestätigt genehmigen genehmige genehmigt zulassen allow approve approved confirm"
)
_YES = _words("ja jawohl jap jep yes einverstanden")
# "okay" and "genau" also show that somebody is listening, so they are not enough on their own.
_FILLERS = _words(
    "ok okay klar gerne gern genau natürlich selbstverständlich sicher gut super prima passt also "
    "na und bitte danke das es dies diese dieser diesen aktion schritt mal nur ruhig einfach "
    "einmal einmalig jetzt sofort hiermit cgd hey ich dir du please it this"
)

# Whole phrases, because their words alone, or in another order, could be a question.
_DO = r"(?:machen|tun|ausführen|durchführen|weitermachen|fortfahren|loslegen|anfangen)"
_IT = r"(?:(?:das|es|dies|jetzt|gerne?|ruhig|mal|einfach|bitte|natürlich|auch) )*"
_CONSENT = r"(?:erlaubnis|genehmigung|zustimmung|freigabe|einverständnis|okay|ok)"
_PERMITS = re.compile(
    rf"\b(?:du (?:hast|bekommst|kriegst|erhältst) (?:dafür |dazu |hiermit |jetzt )*"
    rf"(?:meine |die |mein )?{_CONSENT}"
    rf"|(?:ich )?(?:gebe?|erteile) dir (?:dafür |dazu |hiermit |jetzt )*(?:meine |die |mein )?"
    rf"{_CONSENT}"
    rf"|(?:meine |die )?{_CONSENT} (?:ist )?erteilt|(?:meine |die )?{_CONSENT} (?:hast|bekommst) du"
    rf"|du darfst {_IT}{_DO}|(?:das|es) darfst du(?: {_IT}{_DO})?|du darfst(?: das| es)?"
    r"|you may(?: do (?:it|that))?|you have my permission)\b"
)
_ORDERS = re.compile(
    rf"\b(?:(?:mach|tu|führ)e? {_IT}(?:das|es)(?: {_IT}aus)?"
    r"|mach (?:bitte |ruhig |einfach |mal )*weiter"
    r"|mach (?:ruhig|mal|bitte)|leg (?:bitte |ruhig )*los|fang (?:bitte |ruhig )*an"
    rf"|fahr (?:bitte |ruhig )*fort|nur zu|du kannst {_IT}{_DO}|(?:das|es) kannst du {_IT}{_DO}"
    r"|(?:das |es )?(?:bitte )?(?:ausführen|fortfahren|weitermachen)"
    r"|(?:da |dem )?stimme ich (?:dem |da )?zu|ich stimme (?:dem |da )?zu"
    r"|(?:ich )?bin (?:damit |da )?einverstanden|(?:das|es) (?:ist|geht) (?:für mich )?"
    r"(?:so )?(?:in ordnung|okay|ok|klar)|von mir aus|(?:ich )?habe? nichts dagegen"
    r"|do it|go ahead)\b"
)
_TASK = re.compile(
    r"\b(?:für |in |während |bis zum ende )?(?:diese[rsm]?|die|der|das|dem) "
    r"(?:ganzen? |gesamten? )?(?:aktuellen? )?(?:aufgabe|sitzung|gespräch)\b"
    r"|\bfor this (?:task|session)\b"
)
_SESSION = re.compile(r"\b(?:sitzung|gespräch|session)\b")
_NO = _words(
    "nein nee nö ablehnen abgelehnt ablehne lehne abbrechen abbruch brich verbieten verbiete "
    "verboten nicht kein keine keinen niemals no deny reject cancel"
)
_NO_FILLERS = _words(
    "ab stopp stop halt lieber doch auf keinen fall danke ausführen machen mach tun tu lass lassen "
    "will möchte soll sollst darfst hast bekommst kriegst gebe erteile meine die stimme zu dem "
    "bin damit ist in ordnung einverstanden aufgabe für weiter weitermachen fortfahren zustimmung "
    "genehmigung freigabe"
)


def spoken_answer(text: str) -> Spoken | None:
    """The answer, or None if it is not perfectly clear."""
    plain = " ".join(re.findall(r"\w+", text.casefold()))
    words = plain.split()
    if not words or len(words) > MAX_WORDS or "?" in text:
        return None
    if any(words.count(word) > MAX_REPEATS for word in words):
        return None
    if _NO & set(words):
        # Whoever says both yes and no has not decided.
        return Spoken("deny") if set(words) <= _NO | _NO_FILLERS | _FILLERS | _EXPLICIT else None
    rest, tasks = _TASK.subn(" ", plain)
    # Without the task, "du darfst das für diese Aufgabe machen" is one phrase again.
    rest, permits = _PERMITS.subn(" ", " ".join(rest.split()))
    rest, orders = _ORDERS.subn(" ", " ".join(rest.split()))
    left = set(rest.split())
    if not left <= _EXPLICIT | _YES | _FILLERS:
        return None
    is_explicit = bool(permits or left & _EXPLICIT)
    if not (is_explicit or tasks or orders or left & _YES):
        return None
    if not tasks:
        return Spoken("once", is_explicit)
    return Spoken("session" if _SESSION.search(plain) else "task", is_explicit)
