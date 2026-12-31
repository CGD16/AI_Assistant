"""Recognises whether the user opens sensitive data for one session, without relying on the model.

Only a clear statement counts. Whatever is phrased as a question, a condition or a quotation, or
does not name the session, opens nothing.
"""

import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from cgd.domain.forbidden import is_forbidden


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


MAX_CHARS = 400  # whoever pastes a long text does not permit what it says


@dataclass(frozen=True, slots=True)
class Grant:
    """What the user has permitted for the current session. Never saved."""

    logins: bool = True  # passwords, keys, tokens, protected files
    finances: bool = True  # bank, card and identity data
    can_change: bool = False  # otherwise only reading, also aloud
    files: tuple[str, ...] = ()  # if named, nothing else is open
    # A project in which the assistant works on its own. Its credentials can be used there, but
    # the model only sees references to them, see `cgd.policy.vault`.
    project: Path | None = None

    def covers(self, name: str) -> bool:
        """Whether a protected file is open. "token" stands for "token.json" as well."""
        name = name.casefold()
        if is_forbidden(name):
            return False
        named = any(name == f or name.startswith(f"{f}.") for f in self.files)
        return self.logins and (named or not self.files)

    def with_project(self, folder: Path | None) -> "Grant":
        return replace(self, project=folder)

    @property
    def is_reading(self) -> bool:
        """Whether sensitive data may be read and named, not only used in a project."""
        return self.logins or self.finances

    @property
    def on_screen(self) -> "Grant | None":
        """There, it is not known which file something comes from."""
        return None if self.files else self

    @property
    def label(self) -> str:
        reading = self._reading_label if self.is_reading else ""
        if self.project is None:
            return reading
        work = f"in {self.project} selbstständig arbeiten"
        return f"{work}, {reading}" if reading else work

    @property
    def _reading_label(self) -> str:
        if self.files:
            what = ", ".join(self.files)
        elif self.logins and self.finances:
            what = "sensible Daten"
        else:
            what = "Zugangsdaten" if self.logins else "Finanz- und Ausweisdaten"
        return f"{what} {self.rights}"

    @property
    def rights(self) -> str:
        return "lesen, vorlesen und bearbeiten" if self.can_change else "lesen und vorlesen"


def for_project(folder: Path) -> Grant:
    """Opens nothing for reading aloud."""
    return Grant(logins=False, finances=False, project=folder)


Wish = Grant | Literal["revoke", "unclear"] | None

ATTACHED = re.compile(r"(?:\s*\[Anhang: [^\]\n]+\])+\s*$")
QUOTED = re.compile(r"„[^“”\"]*[“”\"]|»[^«]*«|\"[^\"]*\"|“[^”]*”|`[^`]*`")
SENTENCE = re.compile(r"(?<=[.!?;])\s+|\n+")

PERMITS = re.compile(
    r"""
    \bdu\ darfst\b | \bdarfst\ du\b | \bich\ erlaube\b | \berlaube\ ich\b
    | \b(?:ich\ (?:gebe|erteile)|gebe\ ich|erteile\ ich)\ dir\b
        (?=.*\b(?:freigabe|erlaubnis|zugriff)\b)
    | \bdu\ hast\b (?=.*\b(?:freigabe|erlaubnis|zugriff)\b)
    | \bich\ gebe\b (?=.*\bfrei\b)
    | \byou\ (?:may|are\ allowed\ to)\b | \bi\ (?:allow|permit)\ you\b
    | \byou\ have\ (?:my\ )?permission\b
    """,
    re.VERBOSE | re.IGNORECASE,
)
SESSION = re.compile(
    r"\b(?:(?:in|während|für|nur|during|for|in)\s+)*"
    r"(?:diese[rsnm]?|(?:die|der|das|dem)\s+aktuellen?|this|the\s+current)\s+"
    r"(?:sitzung|session|chats?|gesprächs?|unterhaltung|conversation)\b",
    re.IGNORECASE,
)
# May stand before the permission. Anything else could make it reported speech.
OPENERS = _words(
    "ja ok okay also gut hey hallo hi cgd hiermit bitte jetzt ab sofort nun und ausnahmsweise "
    "yes well now"
)
ANY_DATA = re.compile(
    r"\b(?:daten|data|alles|everything)\b|\b(?:sensib|sensitiv|vertraulich|geheim)", re.IGNORECASE
)
LOGINS = re.compile(
    r"passw|kennw|zugangs|\blogin|\bschlüssel|keyring|\btokens?\b|\bapi\b|\bkeys?\b|secret"
    r"|\bpins?\b|credential|(?<!\w)\.env\b",
    re.IGNORECASE,
)
FINANCES = re.compile(
    r"bank|\biban|konto|kredit|\bkarten|finan[zc]|ausweis|reisepass", re.IGNORECASE
)
FILE = re.compile(
    r"(?<![\w./@])(?:\.[a-z][\w-]*(?:\.\w+)*|[\w-]+(?:\.[a-z]\w{1,9})+)", re.IGNORECASE
)
SPOKEN_ENV = re.compile(r"\bpunkt[ -]?env\b", re.IGNORECASE)
READS = re.compile(
    r"les(?:en|e)\b|\blies\b|\w*(?:seh|schau)en\b|zeigen|analysier|zugreif|zugriff|nutzen|benutz"
    r"|verwende|öffnen|auswert|prüfen|\bread|\baccess|\buse\b",
    re.IGNORECASE,
)
CHANGES = re.compile(
    r"bearbeit|änder|umformatier|formatier|schreiben|einfüg|ersetz|eintragen|aktualisier|eingeben"
    r"|tippen|\bedit|\bchange|\bwrite|\bprocess",
    re.IGNORECASE,
)
ONLY_READING = re.compile(
    r"[,;]?\s*\b(?:aber|und|jedoch|but)\s+(?:nicht|nichts|not)\b(.*)$", re.IGNORECASE
)
NEGATED = re.compile(
    r"\b(?:nicht|nichts|kein\w*|nie|niemals|ohne|außer|not|never|no)\b", re.IGNORECASE
)
UNSURE = re.compile(
    r"\?|\b(?:wenn|falls|sobald|sofern|solange|bevor|nachdem|würde|hätte|könnte|vielleicht|ob"
    r"|if|when|unless|maybe|would)\b",
    re.IGNORECASE,
)
REVOKES = re.compile(
    r"""
    \bsperr(?:e|en|st)?\b (?=.*\b(?:das|die|alles|daten|zugriff|wieder|es)\b)
    | \bvergiss\b (?=.*(?:freigabe|erlaubnis|passw|zugangsdaten|sensib|geheim))
    | \b(?:freigabe|erlaubnis|zugriff)\b (?=.*(?:widerruf|beend|zurück|aufheb|aufgehoben|entzieh
        |\bweg\b|\baus\b|vorbei|lösch|\bende\b))
    | \b(?:widerruf\w*|beende|entzieh\w*|lösche?)\b (?=.*\b(?:freigabe|erlaubnis|zugriff)\b)
    | \block\ (?:it|that|them)\b | \brevoke\b | \bforget\ the\ (?:permission|grant)\b
    """,
    re.VERBOSE | re.IGNORECASE,
)

WITHOUT_ASKING = re.compile(r"\bohne\s+(?:\w+\s+)?(?:rück|nach|zwischen)?fragen?\b", re.IGNORECASE)
AUTONOMOUS = re.compile(
    r"\bautonom\w*|\bselbstst?ändig\w*|\beigenständig\w*|\bon\ your\ own\b"
    rf"|{WITHOUT_ASKING.pattern}",
    re.IGNORECASE,
)
PLACE = re.compile(
    r"\b(?:ordner|projekt\w*|verzeichnis|folder|project)\s+(?:„([^“”\"]+)[“”\"]|\"([^\"]+)\""
    r"|([~/\w][~/\w.-]*[\w/]))|(?<![\w/])(~?/[\w./-]*\w)",
    re.IGNORECASE,
)

YES = _words("ja jawohl jap jep jo yes okay ok klar gerne einverstanden")
AFTER_YES = YES | _words(
    "bitte für in diese dieser dieses diesem sitzung session gespräch chat gilt das du darfst "
    "mach es soll die freigabe gelten sie lies vor natürlich sehr gern hey cgd"
)


def wish(message: str, offered: Grant | None = None) -> Wish:
    """What a message of the user says about sensitive data.

    `offered` is what the assistant has asked for at the end of the answer before.
    """
    text = ATTACHED.sub("", message).strip()
    if offered and _agrees(text):
        return offered
    text = SPOKEN_ENV.sub(".env", QUOTED.sub(" „“ ", text))
    is_unclear = False
    found: Grant | None = None
    for sentence in filter(None, SENTENCE.split(text)):
        if PERMITS.search(sentence):
            if (granted := _granted(sentence)) == "revoke":
                return "revoke"
            if isinstance(granted, Grant):
                found = granted
            is_unclear |= granted == "unclear"
        elif REVOKES.search(sentence) and not NEGATED.search(sentence) and "?" not in sentence:
            return "revoke"
    if len(text) > MAX_CHARS:
        return None
    if found and not is_unclear:
        return found
    return "unclear" if (found or is_unclear) else None


def asks_for_autonomy(message: str) -> str | None:
    """The folder in which the user wants the assistant to work on its own, or None.

    It may be empty. This grants nothing yet: the user confirms it with a click.
    """
    text = ATTACHED.sub("", message).strip()
    if len(text) > MAX_CHARS or not (AUTONOMOUS.search(text) and SESSION.search(text)):
        return None
    for sentence in filter(None, SENTENCE.split(text)):
        is_clear = PERMITS.search(sentence) and AUTONOMOUS.search(sentence)
        if is_clear and not (NEGATED.search(WITHOUT_ASKING.sub("", sentence)) or "?" in sentence):
            place = PLACE.search(sentence)
            return next(filter(None, place.groups()), "") if place else ""
    return None


def names_sensitive(message: str) -> bool:
    """Whether a request is about credentials or financial data at all."""
    text = SPOKEN_ENV.sub(".env", ATTACHED.sub("", message))
    return bool(LOGINS.search(text) or FINANCES.search(text))


def _granted(sentence: str) -> Wish:
    can_change = bool(CHANGES.search(sentence))
    if (
        (but := ONLY_READING.search(sentence))
        and CHANGES.search(but[1])
        and not READS.search(but[1])
    ):
        sentence, can_change = sentence[: but.start()], False
    named = dict.fromkeys(f.casefold() for f in FILE.findall(sentence))
    files = tuple(f for f in named if not is_forbidden(f))
    plain = FILE.sub(" ", sentence)
    is_any, is_login, is_money = (bool(kind.search(plain)) for kind in (ANY_DATA, LOGINS, FINANCES))
    if not (is_any or is_login or is_money or files):
        return None  # about something else
    if NEGATED.search(sentence):
        return "revoke"
    permission = PERMITS.search(sentence)
    assert permission
    before = SESSION.sub(" ", sentence[: permission.start()])
    is_statement = {w.casefold() for w in re.findall(r"\w+", before)} <= OPENERS
    is_question = (
        permission[0].casefold() == "darfst du" and not sentence[: permission.start()].strip()
    )
    is_clear = SESSION.search(sentence) and is_statement and not is_question
    if not is_clear or UNSURE.search(sentence) or not (can_change or READS.search(plain)):
        return "unclear"
    if files:
        return Grant(finances=False, can_change=can_change, files=files)
    is_everything = is_any and not (is_login or is_money)
    is_everything |= bool(re.search(r"sensib|vertraulich", plain, re.IGNORECASE))
    return Grant(is_everything or is_login, is_everything or is_money, can_change)


def _agrees(text: str) -> bool:
    words = [w.casefold() for w in re.findall(r"\w+", text)]
    return (
        0 < len(words) <= 14
        and "?" not in text
        and any(w in YES for w in words[:3])
        and set(words) <= AFTER_YES
    )
