"""Plans reminders and tasks for later, and lets the user see, pause and delete all of them."""

import json
import re
import threading
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Any, Literal

from pydantic import Field, TypeAdapter

from cgd.domain.errors import ToolError
from cgd.domain.models import Action, Risk, ToolCall, ToolOutput
from cgd.domain.ports import Timetable
from cgd.domain.schedule import (
    EVERY_DAY,
    WEEKDAYS,
    WORKDAYS,
    Kind,
    Rule,
    Scheduled,
    day_name,
    describe,
    last_until,
    next_after,
)
from cgd.policy.memory import is_credential
from cgd.tools.arguments import Arguments

MAX_TEXT_CHARS = 600
MAX_ENTRIES = 50
MAX_MINUTES = 60 * 24 * 7
UNDO = "schedule:"
CLOCK = re.compile(r"([01]?\d|2[0-3])(?::([0-5]\d))?(?::00)?(?:\s*uhr)?", re.IGNORECASE)
ENGLISH = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
RULE = TypeAdapter(Rule)
DAYS = {"": None, "today": 0, "heute": 0, "tomorrow": 1, "morgen": 1, "übermorgen": 2}
NAMES: dict[Kind, str] = {"reminder": "Erinnerung", "task": "Aufgabe"}
ON_TIME = "Sag dem Nutzer: Das kommt nur pünktlich, wenn CGD dann läuft, sonst beim nächsten Start."

Weekday = Literal["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


class Schedule(Arguments):
    """Remind the user at a certain time, or do a task by yourself then, once or regularly.

    Give the time as the user said it. The program works out the date, and its result tells it:
    repeat that. Without a time, choose a sensible one and say so. Not for appointments that the
    user wants in their calendar.
    """

    kind: Annotated[
        Literal["reminder", "task"],
        Field(
            description="reminder: only show the text, for something the user does. "
            "task: you do it yourself then, such as a briefing or a search"
        ),
    ]
    text: Annotated[
        str,
        Field(
            min_length=1,
            max_length=MAX_TEXT_CHARS,
            description="Without the time, in the user's language. reminder: what to be reminded "
            "of, such as 'Müll rausbringen'. task: the order that you will get then, clear "
            "without this conversation. For a briefing of calendar and messages exactly "
            "'Was steht an?'",
        ),
    ]
    time: Annotated[str, Field(description="HH:MM, 24 hours")] = ""
    in_minutes: Annotated[
        int | None,
        Field(ge=1, le=MAX_MINUTES, description="Instead of time, for 'in 20 minutes'"),
    ] = None
    day: Annotated[
        str,
        Field(
            description="Only for once: today, tomorrow, a weekday such as friday, or YYYY-MM-DD. "
            "Empty: the next time the clock shows this time"
        ),
    ] = ""
    repeat: Literal["once", "daily", "workdays", "weekly", "monthly"] = "once"
    weekdays: Annotated[tuple[Weekday, ...], Field(description="Only for weekly")] = ()
    month_day: Annotated[int | None, Field(ge=1, le=31, description="Only for monthly")] = None
    replaces: Annotated[
        int | None, Field(description="Number of the entry that this changes, if there is one")
    ] = None


class ListScheduled(Arguments):
    """List all reminders and scheduled tasks with their numbers."""


class Unschedule(Arguments):
    """Delete one reminder or scheduled task. list_scheduled tells the number."""

    number: int


class ScheduleTools:
    """May be used from several threads. Listeners are called in the one that changed something."""

    def __init__(self, timetable: Timetable, now: Callable[[], datetime] | None = None):
        self._timetable = timetable
        self.now = now or (lambda: datetime.now(UTC))
        self._lock = threading.RLock()
        self._listeners: list[Callable[[], None]] = []

    def on_change(self, listener: Callable[[], None]) -> None:
        self._listeners.append(listener)

    # For the assistant

    def prepare(self, call: ToolCall, arguments: Schedule | ListScheduled | Unschedule) -> Action:
        match arguments:
            case ListScheduled():
                return Action(call, Risk.READ, "Geplantes ansehen", schedules="list")
            case Unschedule():
                entry = self.entry(arguments.number)
                title = f"{NAMES[entry.kind]} löschen: {entry.text}"
                return Action(call, Risk.REVERSIBLE, title, schedules=entry.text)
            case Schedule():
                entry = self._planned(arguments)
                title = f"{NAMES[entry.kind]} planen: {entry.text}"
                detail = _told(entry)
                if arguments.replaces is not None:
                    detail += f"\nErsetzt: {self.entry(arguments.replaces).text}"
                return Action(call, Risk.REVERSIBLE, title, detail, schedules=entry.text)

    def execute(
        self,
        arguments: Schedule | ListScheduled | Unschedule,
        save_undo: Callable[[str], None],
    ) -> ToolOutput:
        if isinstance(arguments, ListScheduled):
            lines = [f"[{e.id}] {NAMES[e.kind]}: {e.text} ({_told(e)})" for e in self.entries()]
            return ToolOutput("\n".join(lines) or "Es ist nichts geplant.")
        with self._lock:
            if isinstance(arguments, Unschedule):
                old = self.entry(arguments.number)
                save_undo(UNDO + json.dumps({"old": _saved(old)}))
                self.delete(old.id)
                return ToolOutput(f"Gelöscht: {old.text}")
            entry = self._planned(arguments)
            others = [e for e in self.entries() if e.id != arguments.replaces]
            for other in others:
                is_same = other.text.casefold() == entry.text.casefold()
                if is_same and other.rule == entry.rule and other.next_at:
                    return ToolOutput(f"Das ist schon geplant, als Nummer {other.id}.")
            if len(others) >= MAX_ENTRIES:
                raise ToolError("Es ist schon zu viel geplant. Lösche zuerst etwas.")
            undo = {}
            if arguments.replaces is not None:
                old = self.entry(arguments.replaces)
                undo = {"old": _saved(old)}
                entry = replace(entry, id=old.id, session_id=old.session_id)
            entry = self._timetable.save_scheduled(entry)
            save_undo(UNDO + json.dumps({"id": entry.id, **undo}))
        self._changed()
        # Who has planned something before knows this.
        hint = "" if others or arguments.replaces is not None else f" {ON_TIME}"
        return ToolOutput(f"Geplant als Nummer {entry.id}: {_told(entry)}.{hint}")

    def undo(self, data: str) -> str:
        saved = json.loads(data.removeprefix(UNDO))
        with self._lock:
            number = saved.get("id", 0)
            # It may have been deleted since.
            session_id = self.entry(number).session_id if number else None
            if "old" not in saved:
                self.delete(number)
                return "Das ist nicht mehr geplant."
            entry = self._renewed(_restored(saved["old"], session_id, number))
            self._timetable.save_scheduled(entry)
        self._changed()
        return f"Wieder geplant: {_told(entry)}."

    def _planned(self, wanted: Schedule) -> Scheduled:
        text = " ".join("".join(c if c.isprintable() else " " for c in wanted.text).split())
        if not text:
            raise ToolError("Es fehlt, woran erinnert oder was getan werden soll.")
        if is_credential(text):
            raise ToolError("Das sieht nach Zugangsdaten aus. Die werden nicht gespeichert.")
        now = self.now()
        rule = _rule(wanted, now)
        next_at = next_after(rule, now)
        if next_at is None:
            raise ToolError(f"Das liegt in der Vergangenheit: {describe(rule)}.", "IN_THE_PAST")
        return Scheduled(0, wanted.kind, text, rule, next_at)

    # For the user

    def entries(self) -> Sequence[Scheduled]:
        return self._timetable.scheduled()

    def entry(self, number: int) -> Scheduled:
        for entry in self.entries():
            if entry.id == number:
                return entry
        raise ToolError(f"Es gibt nichts Geplantes mit der Nummer {number}.")

    def delete(self, number: int) -> None:
        with self._lock:
            self.entry(number)
            self._timetable.delete_scheduled(number)
        self._changed()

    def pause(self, number: int, is_paused: bool) -> None:
        with self._lock:
            entry = replace(self.entry(number), is_paused=is_paused)
            # What was due meanwhile does not count.
            self._timetable.save_scheduled(entry if is_paused else self._renewed(entry))
        self._changed()

    def seen(self, number: int) -> None:
        """The user has confirmed seeing what was due. Without another time, it is done."""
        with self._lock:
            entry = self.entry(number)
            if entry.next_at is None:
                self._timetable.delete_scheduled(number)
            else:
                entry = replace(entry, told_at=None, is_missed=False)
                self._timetable.save_scheduled(entry)
        self._changed()

    def _renewed(self, entry: Scheduled) -> Scheduled:
        next_at = next_after(entry.rule, self.now())
        if next_at is None and not entry.is_paused:
            raise ToolError(f"Das liegt inzwischen in der Vergangenheit: {describe(entry.rule)}.")
        return replace(entry, next_at=next_at)

    # For the scheduler

    def due(self) -> list[tuple[Scheduled, datetime]]:
        """What has to happen now, and since when."""
        now = self.now()
        return [
            (entry, last_until(entry.rule, entry.next_at, now))
            for entry in self.entries()
            if entry.next_at and entry.next_at <= now and not entry.is_paused
        ]

    def tell(self, entry: Scheduled, due: datetime, *, is_missed: bool = False) -> None:
        """It was due, and stays visible until the user confirms it."""
        self._pass(entry, told_at=due, is_missed=is_missed)

    def skip(self, entry: Scheduled) -> None:
        self._pass(entry)

    def _pass(self, entry: Scheduled, **changes: object) -> None:
        with self._lock:
            current = self.entry(entry.id)
            next_at = next_after(current.rule, self.now())
            self._timetable.save_scheduled(replace(current, next_at=next_at, **changes))  # pyright: ignore[reportArgumentType]
        self._changed()

    def started(self, entry: Scheduled, session_id: int, *, was_due: bool) -> None:
        """A task has begun, so it does not begin a second time, even after a crash."""
        with self._lock:
            current = replace(self.entry(entry.id), session_id=session_id)
            if was_due:
                next_at = next_after(current.rule, self.now())
                current = replace(current, next_at=next_at)
            if current.next_at is None and current.told_at is None:
                self._timetable.delete_scheduled(current.id)  # the conversation tells the rest
            else:
                self._timetable.save_scheduled(current)
        self._changed()

    def _changed(self) -> None:
        for listener in self._listeners:
            listener()


def _rule(wanted: Schedule, now: datetime) -> Rule:
    here = now.astimezone()
    if wanted.in_minutes is not None:
        if wanted.repeat != "once" or wanted.time:
            raise ToolError("in_minutes geht nur einmalig und ohne time.", "INVALID_ARGUMENTS")
        then = (now + timedelta(minutes=wanted.in_minutes)).astimezone()
        return Rule(then.time().replace(microsecond=0), then.date())
    clock = CLOCK.fullmatch(wanted.time.strip())
    if clock is None:
        raise ToolError("Es fehlt eine Uhrzeit, zum Beispiel 08:00.", "INVALID_ARGUMENTS")
    at = time(int(clock[1]), int(clock[2] or 0))
    match wanted.repeat:
        case "daily":
            return Rule(at, weekdays=EVERY_DAY)
        case "workdays":
            return Rule(at, weekdays=WORKDAYS)
        case "weekly":
            days = {ENGLISH.index(day) for day in wanted.weekdays}
            if not days:
                raise ToolError("Für weekly fehlen die weekdays.", "INVALID_ARGUMENTS")
            return Rule(at, weekdays=tuple(sorted(days)))
        case "monthly":
            if wanted.month_day is None:
                raise ToolError("Für monthly fehlt der month_day.", "INVALID_ARGUMENTS")
            return Rule(at, month_day=wanted.month_day)
        case "once":
            return Rule(at, _day(wanted.day.strip().casefold(), at, here))


def _day(name: str, at: time, here: datetime) -> date:
    has_passed = at <= here.time()
    if name in DAYS:
        ahead = DAYS[name]
        return here.date() + timedelta(int(has_passed) if ahead is None else ahead)
    for names in (ENGLISH, tuple(map(str.casefold, WEEKDAYS))):
        if name in names:
            ahead = (names.index(name) - here.weekday()) % 7
            return here.date() + timedelta(7 if ahead == 0 and has_passed else ahead)
    try:
        return date.fromisoformat(name)
    except ValueError as e:
        raise ToolError(f"Unbekannter Tag: {name}", "INVALID_ARGUMENTS") from e


def _told(entry: Scheduled) -> str:
    if entry.is_paused:
        return f"{describe(entry.rule)}, pausiert"
    if entry.rule.day or entry.next_at is None:
        return describe(entry.rule)
    return (
        f"{describe(entry.rule)}, das nächste Mal am {day_name(entry.next_at.astimezone().date())}"
    )


def _saved(entry: Scheduled) -> dict[str, object]:
    rule = RULE.dump_python(entry.rule, mode="json")
    return {"kind": entry.kind, "text": entry.text, "rule": rule, "is_paused": entry.is_paused}


def _restored(saved: dict[str, Any], session_id: int | None, number: int) -> Scheduled:
    rule = RULE.validate_python(saved["rule"], strict=False)
    return Scheduled(
        number, saved["kind"], saved["text"], rule, None, saved["is_paused"], session_id=session_id
    )
