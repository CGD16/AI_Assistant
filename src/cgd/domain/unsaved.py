"""Recognises when a program asks whether to save, and which of its buttons lose something."""

import re
from collections.abc import Iterable
from typing import Literal

from cgd.domain.grants import ATTACHED, QUOTED

Question = Literal["", "unsaved", "running"]  # what would be lost: changes, or what still runs


def _any(*patterns: str) -> re.Pattern[str]:
    return re.compile("|".join(f"(?:{p})" for p in patterns), re.IGNORECASE)


_UNSAVED = _any(
    r"nicht gespeichert", r"ungespeichert", r"\bunsaved\b", r"not (?:been )?saved",
    r"\b(?:änderung|dokument|datei|entwurf|entwürfe)\w*\b.{0,60}"
    r"\b(?:speichern|sichern|verwerfen|verloren)\b",
    r"\bsave\b.{0,40}\b(?:changes?|document|file|draft|before)\b",
    r"\bchanges?\b.{0,60}\b(?:lost|discarded|saved)\b",
    r"\bspeichern\b.{0,40}\b(?:bevor|vor dem)\b",
)  # fmt: skip
_RUNNING = _any(
    r"\b(?:prozess|befehl|programm|vorgang)\w*\b.{0,60}\b(?:läuft|laufen|ausgeführt|beendet)\b",
    r"\b(?:process|command|program)\w*\b.{0,60}\b(?:running|killed|terminated?)\b",
)  # fmt: skip
_LOSES = _any(
    r"(?:alle |alles |änderungen )?verwerfen", r"nicht (?:speichern|sichern)",
    r"(?:schließen |beenden )?ohne (?:zu )?(?:speichern|sichern)(?: schließen| beenden)?",
    r"trotzdem (?:schließen|beenden|verlassen)", r"(?:seite )?verlassen",
    r"discard(?: all)?(?: changes)?", r"do(?:n.t| not) save",
    r"(?:close|quit|exit) without saving", r"(?:close|quit|exit|leave) anyway",
    r"leave(?: page)?",
)  # fmt: skip
_ENDS = _any(
    r"(?:fenster |tab )?schließen", r"beenden", r"close(?: window| tab)?", r"kill", r"quit"
)
_STAYS = _any(
    r"(?:alle |änderungen )?(?:speichern|sichern)(?: unter)?(?: und \w+)?", r"abbrechen", r"zurück",
    r"bleiben", r"auf (?:der )?seite bleiben",
    r"save(?: all| as| changes)?(?: and \w+)?", r"cancel", r"go back", r"stay(?: on page)?",
)  # fmt: skip

_ORDER = _any(
    r"ohne (?:es |sie |ihn |etwas |alles )?(?:zu |ab)?\s?(?:zu)?(?:speichern|sichern)",
    r"\bnicht (?:ab|zu )?(?:speichern|sichern)\b", r"\bspeicher\w* (?:es |sie |das |ihn )?nicht\b",
    r"\bverwirf\b", r"\bverwerfen\b", r"\bdiscard", r"without saving", r"\bdo(?:n.t| not) save\b",
)  # fmt: skip
_NOT = _any(
    r"\?", r"\bnicht\b.{0,20}\bverw[ei]rf", r"\bverw[ei]rf\w*\b.{0,30}\b(?:nicht|nichts|kein\w*)\b",
    r"\bnichts\b", r"\bnie\b", r"(?:not|don.t|never)\b.{0,20}\bdiscard", r"\bwenn\b", r"\bfalls\b",
)  # fmt: skip


def _label(text: str) -> str:
    return " ".join(re.sub(r"^\W+|\W+$", "", text).split())


def question_in(texts: Iterable[str]) -> Question:
    """What a program asks on the screen before it closes, or nothing."""
    texts = list(texts)
    labels = [_label(text) for text in texts]
    stays = any(map(_STAYS.fullmatch, labels))
    if any(map(_LOSES.fullmatch, labels)) and (stays or any(map(_UNSAVED.search, texts))):
        return "unsaved"
    if stays and any(map(_ENDS.fullmatch, labels)) and any(map(_RUNNING.search, texts)):
        return "running"
    return ""


def loses(question: Question, label: str, target: str) -> bool:
    """Whether a click in answer to this question could lose something."""
    if not question:
        return False
    texts = [_label(text) for text in (label, target)]
    if any(map(_LOSES.fullmatch, texts)):
        return True
    if question == "running" and any(map(_ENDS.fullmatch, texts)):
        return True
    # A symbol or a text that could not be read: only what it is said to be tells.
    return not _label(label) and _STAYS.fullmatch(texts[1]) is None


def orders_discarding(request: str) -> bool:
    """As in "Schließ den Editor, ohne zu speichern"."""
    text = QUOTED.sub(" ", ATTACHED.sub("", request))
    return _ORDER.search(text) is not None and _NOT.search(text) is None
