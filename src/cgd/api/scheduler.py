"""Brings reminders at their time, and lets CGD work on scheduled tasks by itself."""

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Protocol

from cgd import protocol as p
from cgd.domain import telemetry
from cgd.domain.errors import RequestError, StorageError, ToolError
from cgd.domain.models import Profile, StepState, TaskState
from cgd.domain.ports import Journal
from cgd.domain.schedule import Scheduled, day_name
from cgd.orchestrator.service import Orchestrator
from cgd.tools.presence import IDLE_SECONDS, Presence
from cgd.tools.schedule import ScheduleTools

log = logging.getLogger(__name__)

# The clock of the event loop stands still while the computer sleeps, so it is asked often.
CHECK_SECONDS = 10.0
START_SECONDS = 10.0  # until the page is there and the user sees what begins
TOO_LATE = timedelta(hours=12)  # a briefing for the morning is of no use in the night
TITLE_CHARS = 60


class Notify(Protocol):
    def __call__(self, title: str, text: str, replaces: int = 0) -> int: ...


class Scheduler:
    """For the orchestrator, it is one more client. So it learns when a task waits or is done."""

    def __init__(
        self,
        orchestrator: Orchestrator,
        tools: ScheduleTools,
        journal: Journal,
        notify: Notify,
        presence: Callable[[], Presence],
        *,
        start_s: float = START_SECONDS,
        check_s: float = CHECK_SECONDS,
    ):
        self._orchestrator = orchestrator
        self._tools = tools
        self._journal = journal
        self._notify = notify
        self._presence = presence
        self._start_s = start_s
        self._check_s = check_s
        self._task: asyncio.Task[None] | None = None
        self._shown: set[asyncio.Task[None]] = set()
        self._notice = 0  # the notification about the current task, which is replaced
        self._waits: set[tuple[int, datetime]] = set()  # the user knows that these begin later
        self._current: Scheduled | None = None
        self._session: int | None = None
        self._asked: set[str] = set()

    def start(self) -> None:
        loop = asyncio.get_running_loop()

        def changed() -> None:
            loop.call_soon_threadsafe(self._changed)

        self._tools.on_change(changed)
        self._task = asyncio.create_task(self._run())

    async def aclose(self) -> None:
        for task in (self._task, *self._shown):
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    def _changed(self) -> None:
        self._orchestrator.announce(p.ScheduleChanged())

    async def _run(self) -> None:
        await asyncio.sleep(self._start_s)
        while True:
            try:
                await self.check()
            except (RequestError, StorageError, ToolError) as e:
                log.warning("What is due could not be handled: %s", type(e).__name__)
            except Exception:
                log.exception("What is due could not be handled.")
            await asyncio.sleep(self._check_s)

    async def check(self) -> None:
        """Do everything that is due. One task at a time, and only if no other answer runs."""
        for entry, due in self._tools.due():
            late = self._tools.now() - due
            if entry.kind == "reminder":
                self._tools.tell(entry, due)
                self._note("reminder", late)
                self._show("Erinnerung", f"{entry.text}{_since(due, late)}")
            elif late > TOO_LATE:
                self._miss(entry, due, late)
            elif not self._orchestrator.is_busy and await self._is_free(entry, due):
                # Meanwhile, the user may have asked something, or changed the entry.
                if self._orchestrator.is_busy or entry not in self._tools.entries():
                    continue
                self._note("task", late)
                self._begin(entry, was_due=True)

    def _miss(self, entry: Scheduled, due: datetime, late: timedelta) -> None:
        self._note("missed", late)
        if entry.rule.day is None:
            self._tools.skip(entry)  # it comes again, so an old one does not matter
            return
        self._tools.tell(entry, due, is_missed=True)
        self._show("Geplante Aufgabe verpasst", f"{entry.text}{_since(due, late)}")

    async def _is_free(self, entry: Scheduled, due: datetime) -> bool:
        """A task may bring windows to the front, so it must not begin while the user types."""
        presence = await asyncio.to_thread(self._presence)
        if presence == "in_use" and (entry.id, due) not in self._waits:
            self._waits.add((entry.id, due))
            self._show(
                "Geplante Aufgabe ist fällig",
                f"„{entry.text}“ beginnt, sobald Maus und Tastatur {IDLE_SECONDS} Sekunden ruhen.",
                is_current=True,
            )
        return presence == "free"

    def run_now(self, number: int) -> None:
        """The user wants to see at once what a task does. Its next time stays the same."""
        entry = self._tools.entry(number)
        if entry.kind != "task":
            raise ToolError("Das ist eine Erinnerung, keine Aufgabe.")
        if self._orchestrator.is_busy:
            raise RequestError("Bitte warte, bis die laufende Antwort fertig ist.")
        self._begin(entry, was_due=False)

    def _begin(self, entry: Scheduled, *, was_due: bool) -> None:
        self._asked.clear()
        self._session = None
        try:
            self._orchestrator.attach(self._hear, entry.session_id)
        except RequestError:  # the user has deleted the conversation
            self._orchestrator.attach(self._hear, None)
        is_new = self._session is None
        try:
            self._orchestrator.submit(self._hear, entry.text, Profile.CHAT, unattended=True)
        except BaseException:
            self._orchestrator.detach(self._hear)
            raise
        self._current = entry
        assert self._session is not None
        self._tools.started(entry, self._session, was_due=was_due)
        if is_new:
            title = f"Geplant: {entry.text}"[:TITLE_CHARS]
            self._orchestrator.change(self._session, {"title": title})
        self._journal.add("Geplante Aufgabe begonnen", "CGD", "ausgeführt")
        self._show(
            "Geplante Aufgabe beginnt",
            f"„{entry.text}“. Benutzt du Maus oder Tastatur, lässt CGD beides los.",
            is_current=True,
        )

    def _hear(self, event: p.ServerEvent) -> None:
        match event:
            case p.Snapshot():
                self._session = event.session_id
            case p.StepChanged(step=step) if step.state is StepState.WAITING:
                if step.approval not in self._asked and self._current:
                    self._asked.add(step.approval)
                    text = f"„{self._current.text}“ wartet im Gespräch auf deine Antwort."
                    self._show("CGD braucht deine Freigabe", text, is_current=True)
            case p.TaskFinished():
                # The orchestrator is still telling everybody that it is done.
                asyncio.get_running_loop().call_soon(self._finished, event.state)
            case _:
                pass

    def _finished(self, state: TaskState) -> None:
        entry, self._current = self._current, None
        self._orchestrator.detach(self._hear)
        if entry is None or self._session is None:
            return
        session_id = self._session
        try:
            if not self._orchestrator.is_watched(session_id, besides=self._hear):
                self._orchestrator.change(session_id, {"is_unread": True})
        except (RequestError, StorageError) as e:
            log.warning("The result was not marked as unread: %s", type(e).__name__)
        title = {
            TaskState.COMPLETED: "Geplante Aufgabe beendet",
            TaskState.CANCELLED: "Geplante Aufgabe abgebrochen",
        }.get(state, "Geplante Aufgabe gescheitert")
        # What was read is private, and a notification may appear on the locked screen.
        self._show(title, f"„{entry.text}“. Das Ergebnis steht in CGD.", is_current=True, ends=True)

    def _show(self, title: str, text: str, *, is_current: bool = False, ends: bool = False) -> None:
        """Without waiting for the desktop, but in order."""
        before = list(self._shown)

        async def show() -> None:
            await asyncio.gather(*before, return_exceptions=True)
            number = await asyncio.to_thread(
                self._notify, title, text, self._notice if is_current else 0
            )
            if is_current:
                self._notice = 0 if ends else number  # the next task gets its own

        task = asyncio.create_task(show())
        self._shown.add(task)
        task.add_done_callback(self._shown.discard)

    def _note(self, what: str, late: timedelta) -> None:
        telemetry.note("schedule.due", kind=what, late_s=late.total_seconds())


def _since(due: datetime, late: timedelta) -> str:
    """Only if it comes late, for example because the computer was off."""
    if late < timedelta(minutes=2):
        return ""
    at = due.astimezone()
    is_today = at.date() == (due + late).astimezone().date()
    day = "" if is_today else f"{day_name(at.date())}, "
    return f" (fällig war das {day}um {at:%H:%M} Uhr)"
