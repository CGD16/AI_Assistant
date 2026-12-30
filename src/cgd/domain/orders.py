"""Recognises whether the user has already ordered that something is sent, without the model.

Only then does a message leave without another question. Whatever is a question, a condition or
dictated text orders nothing.
"""

import re
from collections.abc import Sequence

from cgd.domain.grants import ATTACHED, QUOTED, SENTENCE

MAX_CHARS = 400  # whoever pastes a long text does not order what it says

_THING = r"(?!\s+(?:mir|uns)\b)"  # "schick mir ..." asks for something to be shown
_SEND = rf"(?:schick|schicke|sende|verschick|verschicke|versende|send){_THING}\b"
_ORDER = re.compile(
    rf"""
    ^(?:(?:ok|okay|ja|gut|bitte|dann|jetzt|und|hey|cgd)[\s,]+)* {_SEND}
    | \b(?:und|and|then|anschließend|danach) \s+ (?:(?:dann|danach|bitte|then)\s+)* {_SEND}
    | \b(?:und|and) \s+ (?:\w+\s+){{0,3}} (?:abschicken|absenden|versenden|verschicken)\b
    | ^(?:(?:ok|okay|ja|gut|bitte|jetzt)[\s,]+)* (?:abschicken|absenden)\b
    """,
    re.VERBOSE | re.IGNORECASE,
)
_NOT_YET = re.compile(
    r"\?|\b(?:nicht|nichts|kein\w*|nie|ohne|entwurf|entwürfe|draft|wenn|falls|sobald|bevor|erst"
    r"|später|morgen|vielleicht|würde|könnte|frag\w*|zeig\w*|not|don|if|when|before|later|ask)\b",
    re.IGNORECASE,
)


def orders_sending(message: str) -> bool:
    """As in "Schreib Anna, dass ich später komme, und schick es ab"."""
    text = QUOTED.sub(" ", ATTACHED.sub("", message)).strip()
    # What follows a colon is dictated.
    text = text.partition(":")[0]
    if len(message) > MAX_CHARS or _NOT_YET.search(_without_content(text)):
        return False
    return any(_ORDER.search(sentence.strip()) for sentence in SENTENCE.split(text))


_STORE = r"""(?:
    (?:de)?install(?:ier(?:e|en)?|ation|ieren|ing)?\b | uninstall\b | \w*updates?\b | upgrades?\b
    | aktualisier(?:e|en)\b | \w*store\b | flathub\b | flatpaks?\b | paketverwaltung\b
    | gnome[\s-]software\b | software[\s-]?(?:cent(?:er|re)|zentrum|verwaltung|katalog)\b
    )"""
_WANTS_STORE = re.compile(
    rf"""\b{_STORE}
    | \b(?:öffne|starte|zeig|wechsle|wechsel|geh|hol|open|start|show|launch)\b
      [^.!?]* \bsoftware\W*$""",
    re.VERBOSE | re.IGNORECASE,
)
_NO_STORE = re.compile(
    rf"""\b(?:nicht|kein\w*|ohne|statt|anstatt|not|no|without|don.t) \s+
      (?:[\w-]+\s+){{0,3}}? {_STORE}
    | \b{_STORE} \s+ (?:bitte\s+)? nicht\b""",
    re.VERBOSE | re.IGNORECASE,
)


def orders_store(questions: Sequence[str]) -> bool:
    """Whether the user wants to install, update or look for programs, or asks for the store."""
    # "Ja, weiter" belongs to the question before it.
    wanted = [q for q in questions if not resumes(q)][-1:]
    text = QUOTED.sub(" ", ATTACHED.sub("", wanted[0] if wanted else "")).partition(":")[0]
    return bool(_WANTS_STORE.search(_NO_STORE.sub(" ", text).strip()))


_GO_ON = re.compile(
    r"\b(?:weiter|weiter(?:machen|gehen)|fortfahren|fortsetzen|fahr\w*\b.*\bfort|setz\w*\b.*\bfort"
    r"|continue|go on|resume|carry on)\b",
    re.IGNORECASE,
)
_YES = re.compile(
    r"(?:(?:ja|jawohl|yes|ok|okay|gerne?|bitte|klar|mach das)[\s,.!]*)+", re.IGNORECASE
)
_BUT = re.compile(r"\b(?:nicht|nein|stopp?|warte|aber|sondern|statt\w*|no|not|don|wait)\b", re.I)


def resumes(message: str) -> bool:
    """Whether the user only says that the last task goes on, as in "Ja, bitte weiter"."""
    text = message.strip()
    if len(text.split()) > 10 or _BUT.search(text):
        return False
    return bool(_GO_ON.search(text) or _YES.fullmatch(text))


def _without_content(text: str) -> str:
    """Without "dass ich später komme", which says nothing about when to send."""
    return re.sub(r"\bdass\b.*?(?=,?\s+und\b|[.!?]|$)", " ", text, flags=re.IGNORECASE)
