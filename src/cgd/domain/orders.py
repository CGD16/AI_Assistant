"""Recognises whether the user has already ordered that something is sent, without the model.

Only then does a message leave without another question. Whatever is a question, a condition or
dictated text orders nothing.
"""

import re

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
