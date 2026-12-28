import asyncio
from collections.abc import AsyncGenerator, Iterator
from pathlib import Path

import pytest

from cgd.chat import INCOMPLETE, Conversation
from cgd.config import ProfileSettings, Settings
from cgd.domain.errors import ModelError
from cgd.domain.models import (
    ChatRequest,
    Finished,
    Message,
    ModelEvent,
    Profile,
    TaskState,
    TextDelta,
    ThinkingDelta,
    ThinkingStopped,
    Turn,
)
from cgd.llm.fake import FakeModel
from cgd.llm.gateway import ModelGateway
from cgd.storage.store import SqliteStore

END = Finished("stop", 1, 1, 1.0)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SqliteStore]:
    store = SqliteStore(tmp_path)
    yield store
    store.close()


async def drain(events: AsyncGenerator[ModelEvent]) -> list[ModelEvent]:
    return [e async for e in events]


def test_history_grows_and_the_prefix_stays_identical_even_after_reopening(store: SqliteStore):
    model = FakeModel(*([TextDelta("A"), TextDelta(str(i)), END] for i in range(1, 4)))
    chat = Conversation(model, store, "sys")
    asyncio.run(drain(chat.ask("F1")))
    asyncio.run(drain(chat.ask("F2")))
    reopened = Conversation(model, store, "sys")
    reopened.open(store.sessions(1)[0].id)
    asyncio.run(drain(reopened.ask("F3")))

    _, second, third = model.requests
    assert third.system == second.system
    assert third.messages[: len(second.messages)] == second.messages
    assert [m.content for m in third.messages] == ["F1", "A1", "F2", "A2", "F3"]
    assert len(store.sessions(10)) == 1


def test_interruption_keeps_only_what_was_shown_and_stops_the_model(store: SqliteStore):
    model = FakeModel([TextDelta("eins"), TextDelta("zwei"), END], [END])
    chat = Conversation(model, store, "sys")

    async def go() -> None:
        events = chat.ask("zähle")
        await anext(events)
        await events.aclose()
        await drain(chat.ask("weiter"))

    asyncio.run(go())
    assert model.closed_early == 1
    assert chat.turns[0] == Turn("zähle", "eins", TaskState.CANCELLED)
    assert store.turns(1) == list(chat.turns)
    assert model.requests[1].messages[1] == Message("assistant", "eins" + INCOMPLETE)


def test_failed_question_is_saved_but_not_sent_again(store: SqliteStore):
    class Broken:
        async def stream(self, request: ChatRequest) -> AsyncGenerator[ModelEvent]:
            raise ModelError("kaputt")
            yield

    chat = Conversation(Broken(), store, "sys")
    with pytest.raises(ModelError):
        asyncio.run(drain(chat.ask("F")))
    assert store.turns(1) == [Turn("F", "", TaskState.FAILED)]

    model = FakeModel([END])
    reopened = Conversation(model, store, "sys")
    reopened.open(1)
    asyncio.run(drain(reopened.ask("G")))
    assert model.requests[0].messages == (Message("user", "G"),)


def test_thinking_is_cut_off_and_answered_directly():
    settings = Settings(profiles={Profile.REASON: ProfileSettings(max_thinking_tokens=2)})
    model = FakeModel([ThinkingDelta("x")] * 5, [TextDelta("42"), END])
    request = ChatRequest("sys", (Message("user", "F"),), Profile.REASON)
    events = asyncio.run(drain(ModelGateway(model, settings).stream(request)))
    assert events == [
        ThinkingDelta("x"),
        ThinkingDelta("x"),
        ThinkingStopped(),
        TextDelta("42"),
        END,
    ]
    assert model.closed_early == 1
    assert [r.profile for r in model.requests] == [Profile.REASON, Profile.CHAT]
