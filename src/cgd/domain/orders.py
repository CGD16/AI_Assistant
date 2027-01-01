"""Recognises whether the user has already ordered that something is sent, without the model.

Only then does a message leave without another question. Whatever is a question, a condition or
dictated text orders nothing.
"""

import re
from collections.abc import Sequence
from typing import Literal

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


# Who dictates a message for a messenger wants it to go out. This is how such an order begins.
_OTHERS = r"(?!\s+(?:mir|mich|uns|mal|me|us)\b)"
_WRITE = re.compile(
    rf"""
    (?:^|[,;]\s*|\b(?:und|dann|and|then|bitte|please|cgd|whats\s?app)\s+)
    (?:
        (?:schreibe?|antworte?|schicke?|sende?|texte|write|reply|answer|send|text|message)
            \b{_OTHERS}
        | (?:sage?|frage?|tell|ask)\b{_OTHERS}(?=\s+\w)
        | (?:kannst|könntest|würdest|can|could)\s+(?:du|you)\b{_OTHERS}
            (?:\s+(?!mir\b|uns\b|me\b|us\b)[\w-]+){{0,8}}?
            \s+(?:schreiben|antworten|schicken|senden|sagen|fragen|write|tell|ask|text|message)\b
    )
    """,
    re.VERBOSE | re.IGNORECASE,
)
# Where the dictated words begin.
_CONTENT = re.compile(
    r"""
    (?::(?!\d|//)|\bdoppelpunkt\b)\s*(?=\S) | [„»“"](?=\S) | \b(?:dass|ob|that|whether)\s+(?=\S)
    | (?<=\w\s)(?<!kannst\s)(?<!könntest\s)(?<!würdest\s)(?<!can\s)(?<!could\s)
        (?:ich|wir|du|bin|sind|hallo|hi|hey|danke|guten|gute|alles\s+gute|i['’]?m|i|we|hello
        |thanks)\b(?=\s*\S)
    """,
    re.VERBOSE | re.IGNORECASE,
)
_ELSEWHERE = re.compile(
    r"mail\b|\b(?:datei|dokument|skript|script|programm|notiz\w*|brief|kommentar|file|document"
    r"|note)\b",
    re.IGNORECASE,
)
_WAIT = re.compile(
    r"""
    \b(?:nicht|nichts|kein\w*|nie|ohne|wenn|falls|sobald|bevor|erst|später|vielleicht|zeig\w*
        |not|don|if|when|before|later)\b
    """,
    re.VERBOSE | re.IGNORECASE,
)
# This counts in any place, as it is hardly ever part of a message. In doubt, CGD asks.
_HOLD = re.compile(
    r"""
    \b(?:nicht|nichts|ohne)\b[^.!?\n]{0,25}\b(?:\w*schick\w*|\w*send\w*|ab)\b
    | \b(?:schick|send)\w*\b[^.!?\n]{0,25}\b(?:nicht|erst|später|selbst|selber)\b
    | \bentw(?:urf|ürfe)\b | \bdraft\b | \bnur\s+(?:\w+\s+)?(?:tippen|eintippen|vorbereiten)\b
    | \b(?:zeig|lies|lese)\w*\b[^.!?\n]{0,25}\b(?:mir|vor|vorher)\b
    | \bfrag\w*\s+mich\b | \b(?:bevor|ehe)\s+(?:du|es|sie)\b
    | \b(?:wenn|sobald|falls)\s+ich\b[^.!?\n]{0,20}\bsage?\b
    | \b(?:don['’]?t|do\s+not|without)\b[^.!?\n]{0,15}\bsend | \bshow\s+(?:it\s+to\s+)?me\b
    """,
    re.VERBOSE | re.IGNORECASE,
)
_DONE = re.compile(
    r"(?:(?:ja|ok|okay|gut|so|das|ist|es|fertig|passt|stimmt|wars|war['’]?s|perfekt|super|genau"
    r"|done|that['’]?s it)[\s,.!]*)+",
    re.IGNORECASE,
)
# Instead of the words that CGD has asked for.
_OTHER_ORDER = re.compile(
    r"\W*(?:nein|nicht|doch|stopp?|halt|warte|vergiss|lass|egal|abbrechen|öffne|such\w*|zeig\w*"
    r"|lies|les|schließ\w*|geh|wer|was|welche\w*|no|stop|cancel|wait|never|open|show|read|what)\b",
    re.IGNORECASE,
)


def dictates_message(questions: Sequence[str]) -> bool:
    """As in "Schreib Anna auf WhatsApp: Ich komme später". Then it can be sent in a messenger.

    The words can also follow when CGD asks for them, and "fertig" belongs to the order before it.
    """
    if not questions:
        return False
    *before, now = questions
    if _HOLD.search(now):
        return False
    if resumes(now) or _DONE.fullmatch(now.strip()):
        before = [q for q in before if not resumes(q)]
        return bool(before) and _writes(before[-1]) != "no"
    if (wish := _writes(now)) != "no":
        return wish == "complete"
    return bool(before) and _writes(before[-1]) == "open" and not _OTHER_ORDER.match(now.strip())


def _writes(message: str) -> Literal["no", "open", "complete"]:
    """Whether a message is to be written, and whether its words are there already."""
    text = ATTACHED.sub("", message).strip()
    if _HOLD.search(text):
        return "no"
    content = _CONTENT.search(text)
    # What is dictated or pasted orders nothing.
    head = SENTENCE.split((text[: content.start()] if content else text).strip())[-1]
    order = _WRITE.search(head)
    if not order or len(head) > MAX_CHARS:
        return "no"
    if _ELSEWHERE.search(head) or _WAIT.search(head):
        return "no"
    return "complete" if content else "open"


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
