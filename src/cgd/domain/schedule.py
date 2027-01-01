"""When reminders and scheduled tasks are due. Only code calculates here, never the model."""

import re
from calendar import monthrange
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Literal

WEEKDAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
MONTHS = (
    "Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
    "November", "Dezember",
)  # fmt: skip
EVERY_DAY = tuple(range(7))
WORKDAYS = tuple(range(5))

Kind = Literal["reminder", "task"]


@dataclass(frozen=True, slots=True)
class Rule:
    """A time of the clock on the wall, so "at 8" stays at 8 in summer and in winter.

    Exactly one of the other fields says on which days.
    """

    at: time
    day: date | None = None  # only once
    weekdays: tuple[int, ...] = ()  # Monday is 0
    month_day: int = 0  # shorter months: their last day


@dataclass(frozen=True, slots=True)
class Scheduled:
    """A reminder, or a task that the assistant does by itself at a certain time."""

    id: int
    kind: Kind
    text: str
    rule: Rule
    next_at: datetime | None  # None: it was due, and does not come again
    is_paused: bool = False
    told_at: datetime | None = None  # was due then, and the user has not confirmed seeing it
    is_missed: bool = False  # a task that was not carried out at `told_at`
    session_id: int | None = None  # the conversation with the results


def next_after(rule: Rule, after: datetime, zone: tzinfo | None = None) -> datetime | None:
    """The first time it is due later than `after`. Without a zone, the one of the computer.

    A time that the change to summer time leaves out is an hour later. One that comes twice in
    autumn counts the first time only.
    """
    for day in _days(rule, after.astimezone(zone).date()):
        due = datetime.combine(day, rule.at, zone).astimezone(UTC)
        if due > after:
            return due
    return None


def _days(rule: Rule, first: date) -> Iterator[date]:
    if rule.day:
        yield rule.day
    elif rule.weekdays:
        days = (first + timedelta(n) for n in range(8))
        yield from (day for day in days if day.weekday() in rule.weekdays)
    else:
        for n in range(3):
            year, month = divmod(first.year * 12 + first.month - 1 + n, 12)
            last = monthrange(year, month + 1)[1]
            yield date(year, month + 1, min(rule.month_day, last))


def last_until(rule: Rule, due: datetime, now: datetime, zone: tzinfo | None = None) -> datetime:
    """The latest time it was due, if it was due several times since `due`."""
    while (later := next_after(rule, due, zone)) and later <= now:
        due = later
    return due


def day_name(day: date) -> str:
    return f"{WEEKDAYS[day.weekday()]}, {day.day}. {MONTHS[day.month - 1]} {day.year}"


def describe(rule: Rule) -> str:
    at = f"um {rule.at:%H:%M} Uhr"
    if rule.day:
        return f"am {day_name(rule.day)}, {at}"
    if rule.month_day:
        return f"jeden Monat am {rule.month_day}., {at}"
    if rule.weekdays == EVERY_DAY:
        return f"täglich {at}"
    if rule.weekdays == WORKDAYS:
        return f"montags bis freitags {at}"
    *names, last = (WEEKDAYS[day] for day in rule.weekdays)
    return f"jeden {', '.join(names)}{' und ' if names else ''}{last} {at}"


# Whether the user wants something for later, without relying on the model.

_TIME = r"(?:\bum\s+\d{1,2}\b|\b\d{1,2}(?:[:.]\d{2})?\s*uhr\b|\bat\s+\d{1,2}\b)"
REQUEST = re.compile(
    rf"""
    \berinner(?:e|n|st|t|ung|ungen)?\b | \bremind(?:er|ers|s)?\b | \bweck(?:e|en|er|st)?\b
    | \bwake\ me\b | \bschedul(?:e|ed|ing)\b
    | \b(?:täglich|wöchentlich|monatlich|werktags|daily|weekly|monthly)\b
    | \b(?:jede[nrs]?|every|each)\s+(?:\w+\s+)?(?:tag|morgen|mittag|abend|nacht|werktag|woche|monat
        |(?:mon|diens|donners|frei|sams|sonn)tag|mittwoch|day|morning|evening|night|weekday|week
        |month|(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b
    | \b(?:mon|diens|donners|frei|sams|sonn)tags\b | \bmittwochs\b
    | \bgeplant\w*\s+(?:aufgabe|erinnerung) | \b(?:tages|morgen)?briefing\b.*{_TIME}
    | \bin\s+(?:\d+|einer|einem|ein\w*|zwei|drei|fünf|zehn|an?)\s+
        (?:viertelstunde|halben\ stunde|minuten?|stunden?|tagen?|wochen?|minutes?|hours?|days?)\b
    """,
    re.VERBOSE | re.IGNORECASE,
)
AT_A_TIME = re.compile(rf"^[^?]*{_TIME}[^?]*$", re.IGNORECASE)
CLAIM = re.compile(
    r"\b(?:ich\s+(?:erinnere|wecke)\s+dich|(?:erinnere|wecke)\s+ich\s+dich"
    r"|ich\s+werde\s+dich\b[^.!?\n]{0,80}\b(?:erinnern|wecken)"
    r"|(?:erinnerung|aufgabe|briefing)\b[^.!?\n]{0,60}"
    r"\b(?:eingerichtet|eingestellt|gestellt|gesetzt|geplant)"
    r"|i(?:['’]ll|\s+will)\s+remind\s+you)\b",
    re.IGNORECASE,
)


def asks_to_schedule(question: str) -> bool:
    """Also for changing or cancelling it, which needs the same words."""
    return bool(REQUEST.search(question) or AT_A_TIME.search(question))


def claims_to_schedule(answer: str) -> bool:
    return CLAIM.search(answer) is not None
