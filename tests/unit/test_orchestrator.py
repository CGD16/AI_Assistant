import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from cgd import protocol as p
from cgd.config import Settings
from cgd.domain.errors import ModelError, RequestError
from cgd.domain.models import (
    ChatRequest,
    Finished,
    ModelEvent,
    Profile,
    TaskState,
    TextDelta,
)
from cgd.llm.fake import FakeModel
from cgd.orchestrator.service import Orchestrator
from cgd.storage.store import SqliteStore

END = Finished("stop", 10, 5, 50.0)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SqliteStore]:
    store = SqliteStore(tmp_path)
    yield store
    store.close()


class SteppedModel:
    """Produces one word per permitted step."""

    def __init__(self, *words: str):
        self.words = words
        self.steps = asyncio.Semaphore(0)
        self.stopped = False

    async def stream(self, request: ChatRequest) -> AsyncGenerator[ModelEvent]:
        try:
            for word in self.words:
                await self.steps.acquire()
                yield TextDelta(word)
            await self.steps.acquire()
            yield END
        finally:
            self.stopped = True


class Client:
    def __init__(self) -> None:
        self.events: list[p.ServerEvent] = []
        self.done = asyncio.Event()

    def __call__(self, event: p.ServerEvent) -> None:
        self.events.append(event)
        if isinstance(event, p.TaskFinished):
            self.done.set()

    def last[T](self, kind: type[T]) -> T:
        return next(e for e in reversed(self.events) if isinstance(e, kind))

    def text(self) -> str:
        """What a user sees who applies the last snapshot and everything after it."""
        start = max(i for i, e in enumerate(self.events) if isinstance(e, p.Snapshot))
        snapshot = self.events[start]
        assert isinstance(snapshot, p.Snapshot)
        text = snapshot.active.text if snapshot.active else ""
        return text + "".join(e.text for e in self.events[start:] if isinstance(e, p.TextAdded))

    async def finished(self) -> p.TaskFinished:
        async with asyncio.timeout(3):
            await self.done.wait()
        return self.last(p.TaskFinished)


def run(
    store: SqliteStore,
    model: Any,
    scenario: Callable[[Orchestrator], Awaitable[None]],
    **settings: Any,
) -> None:
    async def go() -> None:
        orchestrator = Orchestrator(model, store, Settings(**settings), "sys", "summarise")
        try:
            await scenario(orchestrator)
        finally:
            await asyncio.wait_for(orchestrator.aclose(), 3)

    asyncio.run(go())


async def settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


def test_conversation_continues_after_a_restart(store: SqliteStore):
    model = FakeModel([TextDelta("A1"), END], [TextDelta("A2"), END])

    async def ask(orchestrator: Orchestrator, session: int | None, text: str) -> Client:
        client = Client()
        orchestrator.attach(client, session)
        orchestrator.submit(client, text, Profile.CHAT)
        await client.finished()
        return client

    async def first(o: Orchestrator) -> None:
        client = await ask(o, None, "F1")
        assert client.last(p.Snapshot).session_id == 1
        stats = client.last(p.TaskFinished).stats
        assert stats and stats.context_tokens == 15

    async def second(o: Orchestrator) -> None:
        await ask(o, 1, "F2")

    run(store, model, first)
    run(store, model, second)
    assert [m.content for m in model.requests[1].messages] == ["F1", "A1", "F2"]
    assert len(store.sessions(10)) == 1


def test_answer_survives_disconnect_and_other_clients_miss_nothing(store: SqliteStore):
    model = SteppedModel("eins ", "zwei ", "drei")

    async def scenario(o: Orchestrator) -> None:
        first, second = Client(), Client()
        o.attach(first, None)
        o.submit(first, "zähle", Profile.CHAT)
        model.steps.release()
        await settle()
        o.detach(first)
        model.steps.release()
        await settle()
        o.attach(second, 1)
        model.steps.release()
        model.steps.release()
        assert (await second.finished()).state is TaskState.COMPLETED
        assert second.text() == "eins zwei drei"
        assert first.text() == "eins "

    run(store, model, scenario)
    assert store.turns(1)[0].answer == "eins zwei drei"


def test_cancel_saves_what_was_shown(store: SqliteStore):
    model = SteppedModel("eins ", "zwei ")

    async def scenario(o: Orchestrator) -> None:
        client = Client()
        o.attach(client, None)
        o.submit(client, "zähle", Profile.CHAT)
        with pytest.raises(RequestError, match="läuft bereits"):
            o.submit(client, "noch was", Profile.CHAT)
        model.steps.release()
        await settle()
        o.cancel(1)
        assert (await client.finished()).state is TaskState.CANCELLED

    run(store, model, scenario)
    assert model.stopped
    assert [(t.answer, t.state) for t in store.turns(1)] == [("eins ", TaskState.CANCELLED)]


@pytest.mark.parametrize("steps", [0, 1])
def test_shutdown_saves_running_answers(store: SqliteStore, steps: int):
    model = SteppedModel("eins ", "zwei ")

    async def scenario(o: Orchestrator) -> None:
        client = Client()
        o.attach(client, None)
        o.submit(client, "zähle", Profile.CHAT)
        if steps:
            model.steps.release()
            await settle()

    run(store, model, scenario)
    turn = store.turns(1)[0]
    assert (turn.answer, turn.state) == ("eins " * steps, TaskState.CANCELLED)


def test_failures_are_reported_and_do_not_block_the_session(store: SqliteStore):
    class Flaky:
        calls = 0

        async def stream(self, request: ChatRequest) -> AsyncGenerator[ModelEvent]:
            self.calls += 1
            if self.calls == 1:
                raise ModelError("kaputt")
            yield TextDelta("gut")
            yield END

    async def scenario(o: Orchestrator) -> None:
        for text, state in (("F1", TaskState.FAILED), ("F2", TaskState.COMPLETED)):
            client = Client()
            o.attach(client, 1 if text == "F2" else None)
            o.submit(client, text, Profile.CHAT)
            end = await client.finished()
            assert end.state is state
            assert (end.notice == "kaputt") == (state is TaskState.FAILED)

    run(store, Flaky(), scenario)


def test_long_sessions_are_summarised_while_idle(store: SqliteStore):
    answers = [[TextDelta("A" * 900), END] for _ in range(4)]
    model = FakeModel(*answers, [TextDelta("Kurz"), END], [END], [TextDelta("ok"), END])

    async def scenario(o: Orchestrator) -> None:
        for i in range(5):
            client = Client()
            o.attach(client, None if i == 0 else 1)
            o.submit(client, f"F{i}", Profile.CHAT)
            await client.finished()
            await asyncio.sleep(0.05)

    limits = {"summarise_above_tokens": 1000, "keep_recent_tokens": 700}
    run(store, model, scenario, summarise_after_idle_s=0, **limits)
    summary = store.summary(1)
    assert summary and (summary.up_to_turn, summary.text) == (2, "Kurz")
    warm_up, last = model.requests[5:]
    assert "Kurz" in last.messages[0].content
    assert [m.content for m in last.messages if m.role == "user"][1:] == ["F2", "F3", "F4"]
    # The warm-up is only useful if the next real request starts with exactly the same messages.
    assert (warm_up.system, warm_up.messages[:-1]) == (last.system, last.messages[:-1])
    assert len(store.turns(1)) == 5


def test_a_new_question_cancels_the_pending_summary(store: SqliteStore):
    model = FakeModel([TextDelta("A" * 9000), END], [TextDelta("A" * 9000), END], [END])

    async def scenario(o: Orchestrator) -> None:
        client = Client()
        o.attach(client, None)
        for text in ("F1", "F2", "F3"):
            o.submit(client, text, Profile.CHAT)
            await client.finished()
            client.done.clear()
            await settle()

    run(store, model, scenario, summarise_above_tokens=1000, summarise_after_idle_s=60)
    assert store.summary(1) is None
    assert all(r.profile is Profile.CHAT for r in model.requests)
