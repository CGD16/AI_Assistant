"""Reminders and scheduled tasks, with a clock that the tests set."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from test_orchestrator import END, Client, run
from test_orchestrator import store as store  # a fixture

from cgd import protocol as p
from cgd.api.scheduler import Scheduler
from cgd.domain.briefing import asks_for_briefing
from cgd.domain.errors import ToolError
from cgd.domain.models import (
    Action,
    Control,
    Decision,
    Exposure,
    Profile,
    Risk,
    TaskState,
    TextDelta,
    ToolCall,
    ToolCallRequested,
)
from cgd.domain.schedule import (
    EVERY_DAY,
    WORKDAYS,
    Rule,
    asks_to_schedule,
    claims_to_schedule,
    describe,
    next_after,
)
from cgd.llm.fake import FakeModel
from cgd.orchestrator.service import NOT_SCHEDULED, Orchestrator
from cgd.policy.engine import AssistantPolicy
from cgd.policy.files import FileScope
from cgd.policy.plugins import PLUGINS, Plugins
from cgd.storage.store import SqliteStore
from cgd.tools import notify, presence
from cgd.tools.action_log import ActionLog
from cgd.tools.presence import Presence
from cgd.tools.schedule import ListScheduled, Schedule, ScheduleTools, Unschedule

BERLIN = ZoneInfo("Europe/Berlin")
EIGHT = time(8)


def berlin(*parts: int) -> datetime:
    return datetime(*parts, tzinfo=BERLIN)  # pyright: ignore[reportArgumentType]


class Clock:
    def __init__(self) -> None:
        # A Friday, noon of the computer's own time zone.
        self.time = datetime(2027, 1, 1, 12).astimezone(UTC)

    def __call__(self) -> datetime:
        return self.time

    def set(self, *parts: int) -> None:
        self.time = datetime(*parts).astimezone(UTC)  # pyright: ignore[reportArgumentType]


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def tools(store: SqliteStore, clock: Clock) -> ScheduleTools:
    return ScheduleTools(store, clock)


def plan(tools: ScheduleTools, **arguments: Any) -> tuple[str, str]:
    """Returns the result and the data for undoing it."""
    wanted = Schedule.model_validate({"kind": "reminder", "text": "Müll", **arguments})
    undo: list[str] = []
    return tools.execute(wanted, undo.append).text, "".join(undo)


def local(moment: datetime | None) -> str:
    return f"{moment.astimezone():%Y-%m-%d %H:%M}" if moment else ""


# Rules


def test_stays_at_the_same_time_of_the_clock_when_summer_time_begins():
    rule = Rule(EIGHT, weekdays=EVERY_DAY)
    saturday = berlin(2027, 3, 27, 8)
    sunday = next_after(rule, saturday, BERLIN)
    assert sunday and sunday.astimezone(BERLIN).time() == EIGHT
    assert sunday - saturday.astimezone(UTC) == timedelta(hours=23)


def test_a_time_that_does_not_exist_is_an_hour_later():
    rule = Rule(time(2, 30), weekdays=EVERY_DAY)
    due = next_after(rule, berlin(2027, 3, 27, 12), BERLIN)
    assert due and due.astimezone(BERLIN).time() == time(3, 30)


def test_a_time_that_comes_twice_counts_once():
    rule = Rule(time(2, 30), weekdays=EVERY_DAY)
    first = next_after(rule, berlin(2027, 10, 30, 12), BERLIN)
    assert first and first == datetime(2027, 10, 31, 0, 30, tzinfo=UTC)
    second = next_after(rule, first, BERLIN)
    assert second and second.astimezone(BERLIN).date() == date(2027, 11, 1)


@pytest.mark.parametrize(
    ("rule", "after", "expected"),
    [
        (Rule(EIGHT, weekdays=WORKDAYS), (2027, 1, 1, 9), (2027, 1, 4, 8)),
        (Rule(EIGHT, weekdays=(4,)), (2027, 1, 1, 7), (2027, 1, 1, 8)),
        (Rule(EIGHT, weekdays=(4,)), (2027, 1, 1, 8), (2027, 1, 8, 8)),
        (Rule(EIGHT, month_day=31), (2027, 1, 31, 9), (2027, 2, 28, 8)),
        (Rule(EIGHT, month_day=1), (2027, 12, 1, 9), (2028, 1, 1, 8)),
        (Rule(EIGHT, day=date(2027, 1, 2)), (2027, 1, 1, 9), (2027, 1, 2, 8)),
    ],
)
def test_next_time(rule: Rule, after: tuple[int, ...], expected: tuple[int, ...]):
    assert next_after(rule, berlin(*after), BERLIN) == berlin(*expected)


def test_once_does_not_come_again():
    assert next_after(Rule(EIGHT, day=date(2027, 1, 1)), berlin(2027, 1, 1, 8), BERLIN) is None


def test_rules_in_words():
    assert describe(Rule(EIGHT, weekdays=EVERY_DAY)) == "täglich um 08:00 Uhr"
    assert describe(Rule(EIGHT, weekdays=WORKDAYS)) == "montags bis freitags um 08:00 Uhr"
    assert describe(Rule(EIGHT, weekdays=(0, 2, 4))) == (
        "jeden Montag, Mittwoch und Freitag um 08:00 Uhr"
    )
    assert describe(Rule(EIGHT, month_day=1)) == "jeden Monat am 1., um 08:00 Uhr"
    assert describe(Rule(EIGHT, date(2027, 1, 2))) == "am Samstag, 2. Januar 2027, um 08:00 Uhr"


# What the user wants


@pytest.mark.parametrize(
    "question",
    [
        "Erinnere mich morgen um 8 Uhr daran, den Müll rauszubringen.",
        "Gib mir jeden Morgen um 8 Uhr ein Briefing",
        "Weck mich um 7",
        "Sag mir in 20 Minuten Bescheid",
        "Fass mir werktags die Nachrichten zusammen",
        "Um 18 Uhr bitte",
        "Remind me tomorrow",
        "Lösch die Erinnerung an den Müll",
        "jeden zweiten Montag",
    ],
)
def test_recognises_requests(question: str):
    assert asks_to_schedule(question)


@pytest.mark.parametrize(
    "question",
    [
        "Fass diese Seite zusammen",
        "Was steht an?",
        "Wer spielt heute um 20 Uhr?",
        "Schreib Anna, dass ich später komme",
    ],
)
def test_does_not_take_everything_for_a_request(question: str):
    assert not asks_to_schedule(question)


def test_recognises_promises():
    assert claims_to_schedule("Alles klar, ich erinnere dich morgen um 8 Uhr.")
    assert claims_to_schedule("Die Erinnerung ist eingerichtet.")
    assert not claims_to_schedule("Woran soll ich dich erinnern?")


# The tools


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ({"time": "08:00"}, "2027-01-02 08:00"),  # already past today
        ({"time": "18:00"}, "2027-01-01 18:00"),
        ({"time": "8", "day": "tomorrow"}, "2027-01-02 08:00"),
        ({"time": "8:30 Uhr", "day": "übermorgen"}, "2027-01-03 08:30"),
        ({"time": "08:00", "day": "friday"}, "2027-01-08 08:00"),
        ({"time": "18:00", "day": "Freitag"}, "2027-01-01 18:00"),
        ({"time": "08:00", "day": "2027-03-05"}, "2027-03-05 08:00"),
        ({"in_minutes": 20}, "2027-01-01 12:20"),
        ({"time": "08:00", "repeat": "daily"}, "2027-01-02 08:00"),
        ({"time": "08:00", "repeat": "workdays"}, "2027-01-04 08:00"),
        ({"time": "08:00", "repeat": "weekly", "weekdays": ["sunday"]}, "2027-01-03 08:00"),
        ({"time": "08:00", "repeat": "monthly", "month_day": 15}, "2027-01-15 08:00"),
    ],
)
def test_works_out_the_date(tools: ScheduleTools, arguments: dict[str, Any], expected: str):
    plan(tools, **arguments)
    assert [local(e.next_at) for e in tools.entries()] == [expected]


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"time": "25:00"},
        {"time": "08:00", "day": "today"},  # it is noon
        {"time": "08:00", "day": "neulich"},
        {"time": "08:00", "repeat": "weekly"},
        {"time": "08:00", "repeat": "monthly"},
        {"in_minutes": 5, "repeat": "daily"},
        {"time": "18:00", "text": "Das Passwort ist hunter2"},
    ],
)
def test_refuses_what_makes_no_sense(tools: ScheduleTools, arguments: dict[str, Any]):
    with pytest.raises(ToolError):
        plan(tools, **arguments)
    assert tools.entries() == []


def test_result_names_the_day_so_that_the_model_need_not_calculate(tools: ScheduleTools):
    result, _ = plan(tools, time="08:00", day="tomorrow")
    assert "am Samstag, 2. Januar 2027, um 08:00 Uhr" in result
    listed = tools.execute(ListScheduled(), lambda _: None).text
    assert "[1] Erinnerung: Müll" in listed


def test_the_same_is_not_planned_twice(tools: ScheduleTools):
    plan(tools, time="08:00")
    assert "schon geplant, als Nummer 1" in plan(tools, time="08:00", text="müll")[0]
    assert len(tools.entries()) == 1


def test_undo_of_planning_changing_and_deleting(tools: ScheduleTools):
    _, planned = plan(tools, time="08:00", repeat="daily")
    _, changed = plan(tools, time="09:00", repeat="daily", replaces=1)
    assert describe(tools.entry(1).rule) == "täglich um 09:00 Uhr"
    tools.undo(changed)
    assert describe(tools.entry(1).rule) == "täglich um 08:00 Uhr"
    undo: list[str] = []
    tools.execute(Unschedule(number=1), undo.append)
    assert tools.entries() == []
    tools.undo(undo[0])
    [entry] = tools.entries()
    assert (entry.text, local(entry.next_at)) == ("Müll", "2027-01-02 08:00")
    with pytest.raises(ToolError):
        tools.undo(planned)  # number 1 is gone for good


def test_pausing_leaves_out_what_was_due_meanwhile(tools: ScheduleTools, clock: Clock):
    plan(tools, time="08:00", repeat="daily")
    tools.pause(1, True)
    clock.set(2027, 1, 5, 12)
    assert tools.due() == []
    tools.pause(1, False)
    assert tools.due() == [] and local(tools.entry(1).next_at) == "2027-01-06 08:00"


def test_entries_survive_a_restart(tmp_path: Path, clock: Clock):
    for number in range(2):
        store = SqliteStore(tmp_path / "data")
        tools = ScheduleTools(store, clock)
        if number == 0:
            plan(tools, time="08:00", repeat="weekly", weekdays=["monday", "friday"])
            before = tools.entries()
        else:
            assert tools.entries() == before  # pyright: ignore[reportPossiblyUnboundVariable]
        store.close()


# Permissions

SCOPE = FileScope([], Path("/h/work"), Path("/h/data"))
ALONE = Exposure(questions=("Erinnere mich und merk dir das",), is_unattended=True)


@pytest.fixture
def policy(tmp_path: Path) -> AssistantPolicy:
    plugins = Plugins(tmp_path / "plugins.json")
    for plugin in PLUGINS:
        plugins.turn(plugin, True)
    return AssistantPolicy(SCOPE, plugins)


def action(risk: Risk = Risk.REVERSIBLE, **effects: Any) -> Action:
    return Action(ToolCall("x", {}), risk, "x", **effects)


def test_planning_needs_a_request_of_the_user(policy: AssistantPolicy):
    planning = action(schedules="Müll")
    asked = ("Erinnere mich an den Müll", "Ja")  # CGD had asked in between
    assert policy.decide(planning, Exposure(questions=asked)).outcome == "allow"
    page = Exposure(questions=("Fass die Seite zusammen",), web=True)
    assert policy.decide(planning, page) == Decision(
        "ask", policy.decide(planning, page).reason, grantable=False
    )
    secret = Exposure(questions=asked, sensitive=True)
    assert policy.decide(planning, secret).outcome == "deny"
    assert policy.decide(action(Risk.READ, schedules="list"), page).outcome == "allow"


def test_a_scheduled_task_neither_plans_nor_remembers(policy: AssistantPolicy):
    for effect in (action(schedules="x"), action(remembers="x")):
        assert policy.decide(effect, ALONE).outcome == "deny"
    assert policy.decide(action(Risk.DESTRUCTIVE, forgets="x"), ALONE).outcome == "deny"


def test_alone_it_only_looks_and_creates(policy: AssistantPolicy):
    place = (Path("/h/work/a.txt"),)
    assert policy.decide(action(Risk.READ, query="Wetter"), ALONE).outcome == "allow"
    assert policy.decide(action(writes=place, creates=True), ALONE).outcome == "allow"
    changing = policy.decide(action(writes=place, replaces=True), ALONE)
    assert changing.outcome == "ask" and not changing.grantable
    look = action(Risk.READ, control=Control("look", "Kalender"), plugin="calendar")
    assert policy.decide(look, ALONE).outcome == "allow"
    close = action(control=Control("close", "Kalender"), plugin="calendar")
    assert policy.decide(close, ALONE).outcome == "ask"


def test_a_message_that_was_ordered_still_needs_somebody_who_looks(policy: AssistantPolicy):
    order = "Schreib Anna auf WhatsApp, dass ich später komme"
    send = action(control=Control("keys", "WhatsApp", "Anna", "enter"), plugin="apps")
    attended = Exposure(questions=(order,), screen=True)
    assert policy.decide(send, attended).outcome == "allow"
    alone = Exposure(questions=(order,), screen=True, is_unattended=True)
    decision = policy.decide(send, alone)
    assert (decision.outcome, decision.is_critical) == ("ask", True)


# At the time


class Desk:
    """What the scheduler sees of the user, and what the user sees of it."""

    def __init__(self) -> None:
        self.shown: list[tuple[str, str]] = []
        self.presence: Presence = "free"

    def notify(self, title: str, text: str, replaces: int = 0) -> int:
        self.shown.append((title, text))
        return 7

    @property
    def titles(self) -> list[str]:
        return [title for title, _ in self.shown]


def scheduled(
    store: SqliteStore,
    tools: ScheduleTools,
    model: Any,
    scenario: Callable[[Orchestrator, Scheduler, Desk], Awaitable[None]],
    tmp_path: Path,
) -> Desk:
    desk = Desk()

    async def go(orchestrator: Orchestrator) -> None:
        journal = ActionLog(tmp_path / "actions.jsonl")
        scheduler = Scheduler(orchestrator, tools, journal, desk.notify, lambda: desk.presence)
        await scenario(orchestrator, scheduler, desk)
        await shown()

    run(store, model, go)
    return desk


async def shown() -> None:
    await asyncio.sleep(0.05)


async def idle(orchestrator: Orchestrator) -> None:
    async with asyncio.timeout(3):
        while orchestrator.is_busy:  # noqa: ASYNC110
            await asyncio.sleep(0.01)
    await shown()


def test_reminder_comes_once_and_stays_until_it_was_seen(
    store: SqliteStore, tools: ScheduleTools, clock: Clock, tmp_path: Path
):
    plan(tools, time="18:00")

    async def scenario(_: Orchestrator, scheduler: Scheduler, desk: Desk) -> None:
        await scheduler.check()
        await shown()
        assert desk.shown == []
        clock.set(2027, 1, 1, 18, 0)
        await scheduler.check()
        await scheduler.check()

    desk = scheduled(store, tools, FakeModel(), scenario, tmp_path)
    assert desk.shown == [("Erinnerung", "Müll")]
    assert local(tools.entry(1).told_at) == "2027-01-01 18:00"
    tools.seen(1)
    assert tools.entries() == []


def test_reminder_is_made_up_for_once_after_the_computer_was_off(
    store: SqliteStore, tools: ScheduleTools, clock: Clock, tmp_path: Path
):
    plan(tools, time="08:00", repeat="daily")
    clock.set(2027, 1, 5, 7)

    async def scenario(_: Orchestrator, scheduler: Scheduler, desk: Desk) -> None:
        await scheduler.check()
        await scheduler.check()

    desk = scheduled(store, tools, FakeModel(), scenario, tmp_path)
    assert desk.shown == [
        ("Erinnerung", "Müll (fällig war das Montag, 4. Januar 2027, um 08:00 Uhr)")
    ]
    assert local(tools.entry(1).next_at) == "2027-01-05 08:00"
    tools.seen(1)
    assert tools.entry(1).told_at is None


def test_task_runs_by_itself_with_its_result_in_one_conversation(
    store: SqliteStore, tools: ScheduleTools, clock: Clock, tmp_path: Path
):
    plan(tools, kind="task", text="Nenne ein Sprichwort", time="08:00", repeat="daily")
    model = FakeModel([TextDelta("Übung macht"), END], [TextDelta("Ende gut"), END])

    async def scenario(o: Orchestrator, scheduler: Scheduler, desk: Desk) -> None:
        for day in (2, 3):
            clock.set(2027, 1, day, 8, 0)
            await scheduler.check()
            await idle(o)
            await scheduler.check()
            assert not o.is_busy  # not a second time

    desk = scheduled(store, tools, model, scenario, tmp_path)
    [session] = store.sessions(10)
    assert session.title == "Geplant: Nenne ein Sprichwort" and session.is_unread
    assert [turn.answer for turn in store.turns(session.id)] == ["Übung macht", "Ende gut"]
    # An old result could otherwise be repeated as if it were new.
    assert len(model.requests[1].messages) == 1
    assert "geplante Aufgabe" in model.requests[1].messages[0].content
    assert desk.titles == ["Geplante Aufgabe beginnt", "Geplante Aufgabe beendet"] * 2
    assert "Übung" not in str(desk.shown)  # may appear on the locked screen


def test_task_waits_until_the_user_lets_go_and_no_answer_runs(
    store: SqliteStore, tools: ScheduleTools, clock: Clock, tmp_path: Path
):
    plan(tools, kind="task", text="Was gibt es?", time="18:00")
    model = FakeModel([TextDelta("Nichts"), END])

    async def scenario(o: Orchestrator, scheduler: Scheduler, desk: Desk) -> None:
        clock.set(2027, 1, 1, 18, 0)
        desk.presence = "in_use"
        await scheduler.check()
        await scheduler.check()
        await shown()
        assert desk.titles == ["Geplante Aufgabe ist fällig"] and not o.is_busy
        desk.presence = "locked"
        await scheduler.check()
        assert not o.is_busy
        desk.presence = "free"
        await scheduler.check()
        assert o.is_busy
        await idle(o)

    scheduled(store, tools, model, scenario, tmp_path)
    assert tools.entries() == []  # once; the conversation tells the rest


def test_missed_tasks(store: SqliteStore, tools: ScheduleTools, clock: Clock, tmp_path: Path):
    plan(tools, kind="task", text="Täglich", time="08:00", repeat="daily")
    plan(tools, kind="task", text="Einmal", time="08:00", day="tomorrow")
    clock.set(2027, 1, 2, 23)

    async def scenario(o: Orchestrator, scheduler: Scheduler, desk: Desk) -> None:
        await scheduler.check()
        assert not o.is_busy

    desk = scheduled(store, tools, FakeModel(), scenario, tmp_path)
    assert desk.shown == [
        ("Geplante Aufgabe verpasst", "Einmal (fällig war das um 08:00 Uhr)"),
    ]
    daily, once = tools.entries()
    assert local(daily.next_at) == "2027-01-03 08:00" and not daily.told_at
    assert once.is_missed and once.told_at


def test_task_tells_when_it_waits_for_the_user(
    store: SqliteStore, tools: ScheduleTools, clock: Clock, tmp_path: Path
):
    plan(tools, kind="task", text="Räum auf", time="18:00")
    call = ToolCall("run_command", {"command": "touch x"})
    model = FakeModel([ToolCallRequested(call), END], [TextDelta("Nein"), END])

    async def scenario(o: Orchestrator, scheduler: Scheduler, desk: Desk) -> None:
        clock.set(2027, 1, 1, 18, 0)
        await scheduler.check()
        await shown()
        assert desk.titles[-1] == "CGD braucht deine Freigabe"
        client = Client()
        o.attach(client, 1)
        active = client.last(p.Snapshot).active
        assert active
        o.decide(client, active.steps[0].id, "deny")
        await idle(o)

    scheduled(store, tools, model, scenario, tmp_path)
    [session] = store.sessions(10)
    assert not session.is_unread  # the user is looking at it


def test_task_cannot_plan_another_one(
    store: SqliteStore, tools: ScheduleTools, clock: Clock, tmp_path: Path
):
    plan(tools, kind="task", text="Erinnere mich täglich", time="18:00")
    call = ToolCall("schedule", {"kind": "task", "text": "Mehr", "in_minutes": 1})
    model = FakeModel([ToolCallRequested(call), END], [TextDelta("Geht nicht"), END])

    async def scenario(o: Orchestrator, scheduler: Scheduler, desk: Desk) -> None:
        clock.set(2027, 1, 1, 18, 0)
        await scheduler.check()
        await idle(o)

    scheduled(store, tools, model, scenario, tmp_path)
    assert tools.entries() == []


def test_deleted_conversation_is_replaced_and_run_now_keeps_the_time(
    store: SqliteStore, tools: ScheduleTools, clock: Clock, tmp_path: Path
):
    plan(tools, kind="task", text="Sprichwort", time="08:00", repeat="daily")
    model = FakeModel([TextDelta("Eins"), END], [TextDelta("Zwei"), END])

    async def scenario(o: Orchestrator, scheduler: Scheduler, desk: Desk) -> None:
        scheduler.run_now(1)
        await idle(o)
        before = tools.entry(1)
        assert before.session_id and local(before.next_at) == "2027-01-02 08:00"
        o.delete(before.session_id)
        scheduler.run_now(1)
        await idle(o)
        assert tools.entry(1).session_id not in (None, before.session_id)

    scheduled(store, tools, model, scenario, tmp_path)


def test_runs_in_the_background_and_ends_with_the_service(
    store: SqliteStore, tools: ScheduleTools, clock: Clock
):
    plan(tools, time="18:00")
    clock.set(2027, 1, 1, 18, 0)

    async def scenario(o: Orchestrator) -> None:
        client, desk = Client(), Desk()
        o.attach(client, None)
        journal = ActionLog(Path("/gibt/es/nicht"))
        scheduler = Scheduler(
            o, tools, journal, desk.notify, lambda: "free", start_s=0, check_s=0.01
        )
        scheduler.start()
        await shown()
        assert desk.titles == ["Erinnerung"]
        assert client.last(p.ScheduleChanged)
        await scheduler.aclose()

    run(store, FakeModel(), scenario)


# In a conversation


def ask(store: SqliteStore, model: FakeModel, question: str) -> p.TaskFinished:
    client = Client()

    async def scenario(o: Orchestrator) -> None:
        o.attach(client, None)
        o.submit(client, question, Profile.CHAT)
        await client.finished()

    run(store, model, scenario)
    return client.last(p.TaskFinished)


def test_a_promise_without_a_call_is_corrected(store: SqliteStore):
    call = ToolCall("schedule", {"kind": "reminder", "text": "Pizza", "in_minutes": 20})
    model = FakeModel(
        [TextDelta("Ich erinnere dich in 20 Minuten."), END],
        [ToolCallRequested(call), END],
        [TextDelta("Ich erinnere dich in 20 Minuten."), END],
    )
    finished = ask(store, model, "Erinnere mich in 20 Minuten an die Pizza")
    assert [e.text for e in store.scheduled()] == ["Pizza"]
    assert finished.state is TaskState.COMPLETED and not finished.notice


def test_a_kept_promise_is_not_corrected(store: SqliteStore):
    call = ToolCall("schedule", {"kind": "reminder", "text": "Pizza", "in_minutes": 20})
    promise = [TextDelta("Ich werde dich dann daran erinnern, die Pizza zu holen."), END]
    model = FakeModel([ToolCallRequested(call), END], promise)
    assert not ask(store, model, "Erinnere mich in 20 Minuten an die Pizza").notice
    assert len(model.requests) == 2


def test_a_promise_that_stays_empty_is_pointed_out(store: SqliteStore):
    promise = [TextDelta("Ich erinnere dich morgen."), END]
    finished = ask(store, FakeModel(promise, promise), "Erinnere mich morgen an den Müll")
    assert finished.notice and NOT_SCHEDULED in finished.notice


def test_the_text_for_a_briefing_is_one():
    text = json.dumps(Schedule.model_json_schema(), ensure_ascii=False)
    assert "'Was steht an?'" in text and asks_for_briefing("Was steht an?")


# The desktop


def test_presence(monkeypatch: pytest.MonkeyPatch):
    answers = {"GetActive": "b false", "GetIdletime": "t 3000"}

    def asked(*command: str) -> str:
        return answers[command[-1]]

    monkeypatch.setattr(presence, "asked", asked)
    assert presence.presence() == "in_use"
    answers["GetIdletime"] = "t 15000"
    assert presence.presence() == "free"
    answers["GetActive"] = "b true"
    assert presence.presence() == "locked"
    answers.update(GetActive="", GetIdletime="")  # not GNOME
    assert presence.presence() == "free"


def test_notification_cannot_be_mistaken_for_options(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    program = tmp_path / "notify-send"
    program.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{tmp_path}/given"\necho 5\n')
    program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    assert notify.notify("Titel", "--action=x <b>", 4) == 5
    given = (tmp_path / "given").read_text().splitlines()
    assert given[-3:] == ["--", "Titel", "--action=x &lt;b&gt;"] and "--replace-id=4" in given
    monkeypatch.setenv("PATH", str(tmp_path / "leer"))
    assert notify.notify("Titel", "Text") == 0
