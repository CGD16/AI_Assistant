"""What banners and popups say, and which of their buttons put them away.

A button only counts if its whole label is known. Whatever is not listed here is never pressed.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

Kind = Literal["translate", "cookies", "notifications", "update", "tip", "download", "promo"]


def _any(*patterns: str) -> re.Pattern[str]:
    return re.compile("|".join(f"(?:{p})" for p in patterns), re.IGNORECASE)


COOKIES = _any(
    r"\bcookies?\b", r"\bcookie-", r"\beinwilligung", r"\bconsent\b", r"\btracking\b",
    r"datenschutz-?\s?(?:einstellungen|präferenz)", r"privatsphäre-?\s?einstellungen",
    r"privacy (?:settings|preferences|choices)", r"wir (?:und unsere partner )?(?:respektieren|"
    r"schätzen) ihre privatsphäre", r"we (?:value|respect) your privacy",
)  # fmt: skip
_NEEDED = (
    r"(?:(?:technisch|unbedingt|strictly)\s)?"
    r"(?:essen[tz]iell|notwendig|erforderlich|necessary|essential|required)(?:e[ns]?)?"
)
_TAKE = r"(?:akzeptieren|annehmen|zulassen|erlauben|verwenden|nutzen|auswählen)"
# With "nur" or a verb: "Notwendige Cookies" alone is the name of a group, not a button.
ESSENTIAL = _any(
    rf"(?:nur|ausschließlich|lediglich) {_NEEDED}(?: cookies)?(?: {_TAKE})?",
    rf"{_NEEDED}(?: cookies)? {_TAKE}",
    rf"(?:accept|allow|use) (?:only )?{_NEEDED}(?: cookies)?(?: only)?",
    rf"(?:only )?{_NEEDED}(?: cookies)? only",
    rf"only {_NEEDED}(?: cookies)?",
    rf"mit {_NEEDED} cookies fortfahren",
)
REJECT = _any(
    r"(?:alle(?:s)? |optionale |cookies |alle cookies |optionale cookies )?ablehnen",
    r"nicht (?:zustimmen|akzeptieren|einverstanden)",
    r"ohne (?:einwilligung|zustimmung) fortfahren",
    r"(?:ohne zu akzeptieren|ohne zustimmung) (?:fortfahren|weiter)",
    r"(?:reject|decline|refuse|deny)(?: all| optional| non-essential)?(?: cookies)?",
    r"continue without (?:accepting|consent|agreeing)",
    r"(?:do not|don.t) (?:consent|accept|agree)",
)  # fmt: skip
SETTINGS = _any(
    r"(?:individuelle |cookie-?\s?|datenschutz-?\s?|erweiterte |mehr |weitere )*"
    r"(?:einstellungen|optionen|präferenzen)(?: (?:anpassen|verwalten|ändern|öffnen|anzeigen))?",
    r"(?:auswahl )?anpassen", r"individuelle auswahl",
    r"(?:manage|customi[sz]e|cookie|privacy|more|change)(?: my)?(?: cookie| privacy)?"
    r" (?:options|preferences|settings|choices)", r"customi[sz]e",
)  # fmt: skip
ACCEPT = _any(
    r"(?:ich )?(?:alle|alles|allen|sämtliche)?\s?(?:cookies )?"
    r"(?:akzeptieren|annehmen|zulassen|erlauben|zustimmen|auswählen)(?: (?:und|&) \w+)?",
    r"(?:ich )?(?:akzeptiere|stimme)(?: alle| allen)?(?: cookies)?(?: zu)?", r"einverstanden",
    r"(?:yes, )?(?:i )?(?:accept|allow|agree|enable|consent)(?: to)?(?: all)?(?: cookies)?"
    r"(?: (?:and|&) \w+)?", r"ok(?:ay)?", r"verstanden", r"got it",
)  # fmt: skip

_LATER = (
    r"nicht jetzt", r"(?:jetzt )?nicht", r"(?:vielleicht )?später(?: erinnern)?",
    r"(?:mich )?später erinnern", r"nein,? danke", r"not now", r"(?:maybe |remind me )?later",
    r"no,? thanks",
)  # fmt: skip
_CLOSE = (r"schließen", r"close", r"ausblenden", r"dismiss", r"verwerfen")


@dataclass(frozen=True, slots=True)
class Pattern:
    name: str  # for the user
    sign: re.Pattern[str]  # what it is about
    buttons: re.Pattern[str]  # what puts it away
    topic: re.Pattern[str]  # words of a request that is about just this


# In the order in which they are put away.
PATTERNS: Mapping[Kind, Pattern] = {
    "translate": Pattern(
        "Übersetzungs-Hinweis",
        _any(
            r"translate (?:this|the) page", r"translate page", r"page (?:is )?in \w+\. translate",
            r"(?:diese |die )?(?:web)?seite (?:\w+ ){0,3}übersetzen", r"möchten sie .*übersetz",
        ),
        _any(r"cancel", r"abbrechen", r"nicht übersetzen", r"(?:don.t|never) translate",
             *_LATER, *_CLOSE),
        _any(r"übersetz", r"translat"),
    ),
    "cookies": Pattern(
        "Cookie-Banner", COOKIES, _any(ESSENTIAL.pattern, REJECT.pattern),
        _any(r"cookie", r"consent", r"einwilligung"),
    ),
    "notifications": Pattern(
        "Benachrichtigungs-Anfrage",
        _any(
            r"benachrichtigungen (?:zu )?(?:senden|erlauben|aktivieren|anzeigen|erhalten|zulassen)",
            r"(?:send|show|allow|enable|receive)(?: you)? notifications",
        ),
        _any(*_LATER, r"nicht (?:erlauben|zulassen)", r"blockieren", r"block", r"don.t allow",
             *_CLOSE),
        _any(r"benachrichtig", r"notification"),
    ),
    "update": Pattern(
        "Update-Hinweis",
        _any(
            r"(?:update|aktualisierung|neue version)\b.{0,40}\b(?:verfügbar|bereit)",
            r"\bupdate\b.{0,40}\b(?:available|ready)",
            r"new version (?:is )?available", r"(?:restart|relaunch|neu starten) (?:to|zum) update",
        ),
        _any(*_LATER, *_CLOSE),
        _any(r"\bupdate", r"aktualisier", r"\bversion", r"install"),
    ),
    "tip": Pattern(
        "Hinweis zu Funktionen",
        _any(
            r"was ist neu", r"what.s new", r"neue funktion", r"new feature", r"kurze tour",
            r"(?:take|quick) (?:a )?tour", r"\brundgang\b",
        ),
        _any(r"(?:tour )?überspringen", r"skip(?: tour)?", r"verstanden", r"got it", *_LATER,
             *_CLOSE),
        _any(r"was ist neu", r"what.s new", r"neuigkeit", r"neue\w* funktion", r"\btour",
             r"rundgang", r"feature"),
    ),
    "download": Pattern(
        "Download-Hinweis",
        _any(r"download (?:abgeschlossen|complete|completed|fertig)", r"wurde heruntergeladen"),
        _any(*_CLOSE),
        _any(r"download", r"herunterlad", r"heruntergeladen"),
    ),
    "promo": Pattern(
        "Werbe-Einblendung",
        _any(
            r"\bnewsletter\b", r"\b\d{1,2}\s?% (?:rabatt|off|discount)", r"\bgutschein\b",
            r"(?:in|get|hol dir|lade) (?:der|the|die|unsere) app\b", r"open in (?:the )?app",
            r"premium (?:kostenlos )?testen", r"try premium",
        ),
        _any(*_LATER, *_CLOSE, r"(?:weiter )?im browser (?:fortfahren|bleiben)",
             r"continue in browser", r"stay on (?:web|browser)"),
        _any(r"newsletter", r"rabatt", r"gutschein", r"angebot", r"\babo", r"premium"),
    ),
}  # fmt: skip
# Beside these, "Abbrechen" or "Schließen" decides about something else.
DELICATE = _any(
    r"passwor[dt]", r"kennwort", r"nicht gespeichert", r"unsaved", r"änderungen (?:speichern|verw)",
    r"löschen", r"\bdelete\b", r"zahlung", r"payment", r"kreditkarte", r"credit card",
    r"bestellung", r"checkout", r"kündig", r"zwei-?faktor", r"two-?factor",
)  # fmt: skip
MAILS = _any(r"\bg?mail\b", r"outlook", r"posteingang", r"\binbox\b", r"thunderbird")

_POPUP = _any(r"pop-?\s?up", r"banner", r"overlay", r"einblendung", r"hinweis", r"meldung")
_AWAY = _any(
    r"\bweg", r"schließ", r"ablehn", r"entfern", r"abbrech", r"verwerf", r"\bdismiss", r"\bclose",
    r"\breject", r"\bdecline", r"nur (?:essen|notwend)",
)  # fmt: skip
_CONSENTS = _any(
    r"akzeptier", r"\baccept", r"\bzustimm", r"\bstimm\w*\b.*\bzu\b", r"\bannehm",
    r"\bnimm\b.*\ban\b", r"\berlaub", r"\ballow",
)  # fmt: skip
_LIMITS = _any(
    r"\bnicht\b", r"\bkeine?\b", r"\bnur\b", r"\bnie", r"essen[tz]iell", r"notwendig", r"ablehn",
    r"\bnot\b", r"don.t", r"\bonly\b", r"reject", r"necessary", r"\?",
)  # fmt: skip


def label(text: str) -> str:
    """A button without its frame, symbols and double spaces."""
    return " ".join(re.sub(r"^\W+|\W+$", "", text).split())


def is_button(pattern: re.Pattern[str], text: str) -> bool:
    return pattern.fullmatch(label(text)) is not None


def concerns(request: str, kind: Kind) -> bool:
    """Whether the user wants something of such a popup itself, so that it has to stay."""
    is_away, is_popup = _AWAY.search(request), _POPUP.search(request)
    is_topic = PATTERNS[kind].topic.search(request) is not None
    if kind == "translate" and is_topic:  # "Übersetze die Seite und schließ sie dann"
        return not (is_away and is_popup)
    return not is_away and bool(is_popup or is_topic)


def orders_consent(request: str) -> bool:
    """As in "Akzeptiere alle Cookies"."""
    is_about = PATTERNS["cookies"].topic.search(request) or _POPUP.search(request)
    return bool(is_about and _CONSENTS.search(request)) and not _LIMITS.search(request)
