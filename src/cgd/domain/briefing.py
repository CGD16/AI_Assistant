"""Recognises questions such as "Was steht an?", which mean the calendar and new messages.

It also tells whether the user has ordered more than reading: opening a chat marks it as read, so
without such an order, CGD only reads the list of chats.
"""

import re
from collections.abc import Sequence
from datetime import date, timedelta

from cgd.domain.grants import ATTACHED, QUOTED

MAX_CHARS = 300  # whoever pastes a long text asks about the text

GREETING = re.compile(
    r"^(?:(?:hey|hi|hallo|moin|servus|na|ok|okay|so|ja|bitte|und|also|cgd|sag\s+mal|sag\s+mir"
    r"|guten\s+(?:morgen|tag|abend)|good\s+(?:morning|evening)|hello|please)\b[\s,!.]*)+",
    re.IGNORECASE,
)
# These only say for whom or when, so the question stays the same.
FILLERS = re.compile(
    r"""\b(?:
    denn | eigentlich | bitte | mal | eben | kurz(?:e[sn])? | als\ nächstes | so | alles | noch
    | schon | sonst | gerade
    | aktuell | momentan | jetzt | inzwischen | mittlerweile | bei\ (?:mir|uns) | f(?:ü|ue)r\ mich
    | mir | heute(?:\ (?:früh|morgen|mittag|nachmittag|abend))? | morgen | übermorgen
    | (?:in\ )?(?:dieser?|der|den)\ (?:nächsten\ |kommenden\ )?(?:woche|tagen?|zeit)
    | (?:am|dieses)\ wochenende | seit\ (?:gestern|heute(?:\ (?:früh|morgen))?|00?(?::00)?\ uhr)
    | today | tomorrow | this\ week | for\ me | right\ now | currently | please | so\ far
    )\b""",
    re.VERBOSE | re.IGNORECASE,
)
_GIVES = r"(?:gibt\s?['’`]?s|gibt\s+es|ist|hat\s+sich)"
_NEW = r"(?:neue[sr]?|neuigkeiten|neu|wichtige[sr]?|getan|passiert)"
ASKS = re.compile(
    rf"""
    was \s+ (?:steht|liegt|ist) \s+ an
    | (?:steht|liegt) \s+ (?:was|etwas|irgend\s?(?:was|etwas))
      (?:\s+(?:wichtiges|besonderes))? \s+ an
    | (?:was\s+)? {_GIVES} \s+ (?:(?:et|irgend\s?(?:et)?)?was\s+|es\s+)? {_NEW} (?:\s+und\s+{_NEW})?
    | (?:was\s+)? (?:hab['’]?|habe) \s+ ich \s+ (?:(?:et|irgend\s?(?:et)?)?was\s+)? verpasst
    | (?:was\s+)? neues | neuigkeiten | wichtiges | besonderes
    | bring(?:e)? \s+ mich \s+ auf \s+ den \s+ (?:neu(?:e)?sten\s+|aktuellen\s+)? stand
    | (?:gib|mach|zeig) \s+ (?:ein(?:en)?\s+)? (?:kurzes\s+|kurzen\s+|schnelles\s+|schnellen\s+)?
      (?:update|briefing|(?:tages|status)?(?:überblick|übersicht|briefing|update))
    | (?:status|tages|morgen)[\s-]?(?:briefing|überblick|übersicht|update) | briefing
    | wie \s+ sieht \s+ (?:mein|der) \s+ tag \s+ aus
    | what(?:['’]?s|\s+is) \s+ (?:new|up|on|coming\s+up|on\s+my\s+agenda)
    | (?:is\s+there\s+|is\s+)? anything \s+ (?:new|important)
    | (?:what\s+)? (?:did|have) \s+ i \s+ miss(?:ed)? (?:\s+anything)?
    | brief \s+ me | catch \s+ me \s+ up 
    | (?:give\s+me\s+)? (?:an?\s+|my\s+)? (?:daily\s+)? (?:briefing|update)
    """,
    re.VERBOSE | re.IGNORECASE,
)
ABOUT_MESSAGES = re.compile(
    r"\b(?:neue[nrs]?|ungelesene[nrs]?|new|unread)\b[^.!?]{0,30}"
    r"\b(?:nachricht\w*|chats?|whats\s?app\w*|messages?)\b",
    re.IGNORECASE,
)
SENTENCES = re.compile(r"[.!?\n]+")
PARTS = re.compile(r"\s*[,;]\s*|\s+(?:und|oder|and|or)\s+", re.IGNORECASE)
# A further order or question, unlike "… und Wichtiges in der Politik".
GOES_ON = re.compile(
    r"(?:lies|les|öffne|schreib|antworte|beantworte|sag|fass|zeig|was|gibt|hab|ist|mach|spiel"
    r"|starte|stell|markier|lösch|schließ|read|open|write|reply|tell|show|what|is|mark|delete"
    r"|did|have|close)\w*\b",
    re.IGNORECASE,
)
# Each of these opens a chat or changes something in it.
TOUCHES = re.compile(
    r"""\b(?:
    (?:be)?antwort(?:e|en)? | schreib(?:e|en)? | schick(?:e|en)? | send(?:e|en)? | lösch(?:e|en)?
    | markier(?:e|en)?
    | (?:öffne|geh\ in|klick\w*)\b[^.!?\n]{0,40}\b(?:chat|nachricht|unterhaltung)\w*
    | (?:lies|lese|vorlesen)\b[^.!?\n]{0,60}\b(?:ganz|ganze[nrs]?|vollständig|komplett)
    | reply | write | delete | mark | open\b[^.!?\n]{0,40}\b(?:chat|message|conversation)s?
    )\b""",
    re.VERBOSE | re.IGNORECASE,
)
NEGATED = re.compile(r"\b(?:nicht|nichts|ohne|kein\w*|nie|not|don['’]?t|without|never)\b", re.I)


def asks_for_briefing(message: str) -> bool:
    """Whether the user wants to know in general what is new, without naming a topic."""
    text = QUOTED.sub(" ", ATTACHED.sub("", message)).strip()
    if len(message) > MAX_CHARS or re.search(r":\s", text):  # dictated, or to be translated
        return False
    return any(map(_is_overview, SENTENCES.split(text)))


def _is_overview(sentence: str) -> bool:
    if ASKS.fullmatch(re.sub(r"\bund\b\s*", "", _plain(sentence.strip()))):
        return True  # "Was steht heute und morgen an?"
    found = False
    for part in PARTS.split(GREETING.sub("", sentence.strip())):
        plain = _plain(part)
        if not plain or ASKS.fullmatch(plain):
            found |= bool(plain)
        elif not (found and GOES_ON.match(plain)):
            return False  # "Frag Anna, was ansteht", or a topic of its own
    return found


def _plain(part: str) -> str:
    return " ".join(FILLERS.sub(" ", GREETING.sub("", part)).split())


def only_reads_messages(message: str) -> bool:
    """Whether new messages are to be looked at, but not opened, answered, marked or deleted."""
    if not (asks_for_briefing(message) or ABOUT_MESSAGES.search(message)):
        return False
    text = QUOTED.sub(" ", message)
    return not any(
        TOUCHES.search(part) and not NEGATED.search(part) for part in re.split(r"[.!?\n,;]+", text)
    )


INSTRUCTIONS = (
    "(Hinweis des Programms: Das ist eine allgemeine Frage nach dem Stand. Gemeint sind WhatsApp "
    "und Kalender, nicht die Nachrichten der Welt. Prüfe beides jetzt, ohne zu fragen:\n"
    "1. open_apps mit „WhatsApp“ und „Google Kalender“, oder dem Kalender, den der Nutzer laut "
    "Gedächtnis benutzt, in einem einzigen Aufruf: So laden beide gleichzeitig.\n"
    "2. check_messages. Das holt WhatsApp selbst nach vorn und liest nur die Chatliste. Öffne "
    "keinen Chat, sonst gilt er als gelesen. Antworte, lösche und markiere nichts.\n"
    "3. read_all mit app „Google Kalender“{option}: Es holt den Kalender selbst nach vorn und "
    "ordnet die Termine den Tagen zu, das Bild allein nicht sicher. "
    "Wichtig sind heute, {today}, und die nächsten Tage bis {until}.\n"
    "Geht ein Bereich nicht, mach mit dem anderen weiter und nenne den Grund. Schreib erst, wenn "
    "beides gelesen ist, und dann zwei kurze Absätze zum Vorlesen, ohne Listen, Tabellen und "
    "Emojis:\n"
    "Kalender: zuerst Besonderes wie Fristen, Prüfungen, Arzt, Reisen und einmalige Termine, mit "
    "Tag, Uhrzeit und Titel; Alltägliches nur knapp.\n"
    "WhatsApp: ungelesene Nachrichten von heute seit 0 Uhr. Kurze und wichtige im Wortlaut mit "
    "Absender und Uhrzeit, mehrere knapp nach Kontakt oder Gruppe zusammengefasst. Auch von "
    "gekürzten nennst du, was zu lesen ist, und dass der Rest fehlt.\n"
    "Ist in einem Bereich nichts, sag das in einem Satz. Nenne nur, was die Ergebnisse zeigen; "
    "unsicher Gelesenes nennst du unsicher.)"
)
DAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
AHEAD = 3  # days after today


def instructions(today: date) -> str:
    until = today + timedelta(days=AHEAD)
    # A calendar usually shows one week, which may end before.
    option = " mit next_page „n“" if in_next_week(today) else ""
    return INSTRUCTIONS.format(today=_named(today), until=_named(until), option=option)


def in_next_week(today: date) -> list[date]:
    """The days to look at that a calendar with one week does not show yet."""
    days = [today + timedelta(days=n) for n in range(1, AHEAD + 1)]
    return [d for d in days if d.isocalendar().week != today.isocalendar().week]


def names_one_of(text: str, days: Sequence[date]) -> bool:
    """Whether a calendar that was read shows one of these days, such as "MO 4" or "4. Januar"."""
    months = (
        "jan", "feb", "m(?:ä|a)r", "apr", "ma[iy]", "jun", "jul", "aug", "sep", "o[kc]t", "nov",
        "de[zc]",
    )  # fmt: skip
    weekdays = ("mon?", "di|tue", "mi|wed", "do|thu", "fri?", "sat?", "so|sun")
    return any(
        re.search(
            rf"\b(?:{weekdays[day.weekday()]})[a-zä]*[.,]*\s*0?{day.day}\b"
            rf"|\b0?{day.day}\.?\s*(?:0?{day.month}\.|{months[day.month - 1]})"
            rf"|\b{months[day.month - 1]}[a-zä]*\.?\s*0?{day.day}\b",
            text,
            re.IGNORECASE,
        )
        for day in days
    )


def _named(day: date) -> str:
    return f"{DAYS[day.weekday()]}, {day:%d.%m.%Y}"
