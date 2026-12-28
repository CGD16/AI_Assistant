import asyncio
from collections.abc import AsyncGenerator

import pytest

from cgd.config import ProfileSettings, Settings
from cgd.domain.errors import ModelError
from cgd.domain.models import (
    ChatRequest,
    Finished,
    Message,
    ModelEvent,
    Profile,
    TextDelta,
    ThinkingDelta,
    ThinkingStopped,
)
from cgd.llm.fake import FakeModel
from cgd.llm.gateway import ModelGateway

END = Finished("stop", 1, 1, 1.0)


def request(profile: Profile) -> ChatRequest:
    return ChatRequest("sys", (Message("user", profile),), profile)


async def drain(events: AsyncGenerator[ModelEvent]) -> list[ModelEvent]:
    return [e async for e in events]


def test_thinking_is_cut_off_and_answered_directly():
    settings = Settings(profiles={Profile.REASON: ProfileSettings(max_thinking_tokens=2)})
    model = FakeModel([ThinkingDelta("x")] * 5, [TextDelta("42"), END])
    events = asyncio.run(drain(ModelGateway(model, settings).stream(request(Profile.REASON))))
    assert events == [
        ThinkingDelta("x"),
        ThinkingDelta("x"),
        ThinkingStopped(),
        TextDelta("42"),
        END,
    ]
    assert model.closed_early == 1
    assert [r.profile for r in model.requests] == [Profile.REASON, Profile.CHAT]


class SlowModel:
    """Records how many generations overlap."""

    def __init__(self) -> None:
        self.running = 0
        self.log: list[str] = []

    async def stream(self, request: ChatRequest) -> AsyncGenerator[ModelEvent]:
        self.running += 1
        assert self.running == 1, "two generations at the same time"
        try:
            for _ in range(5):
                await asyncio.sleep(0.01)
                yield TextDelta(".")
            self.log.append(request.profile)
            yield END
        finally:
            self.running -= 1


def test_user_requests_interrupt_background_work_and_run_one_at_a_time():
    model = SlowModel()
    gateway = ModelGateway(model, Settings())

    async def go() -> None:
        first = asyncio.create_task(drain(gateway.stream(request(Profile.BACKGROUND))))
        waiting = asyncio.create_task(drain(gateway.stream(request(Profile.BACKGROUND))))
        await asyncio.sleep(0.02)
        chats = [
            asyncio.create_task(drain(gateway.stream(request(Profile.CHAT)))) for _ in range(3)
        ]
        with pytest.raises(ModelError, match="unterbrochen"):
            await first
        await asyncio.gather(*chats)
        await waiting

    asyncio.run(asyncio.wait_for(go(), 5))
    assert model.log == ["chat", "chat", "chat", "background"]


def test_cancelled_request_frees_the_gpu():
    gateway = ModelGateway(SlowModel(), Settings())

    async def go() -> None:
        task = asyncio.create_task(drain(gateway.stream(request(Profile.CHAT))))
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert END in await drain(gateway.stream(request(Profile.BACKGROUND)))

    asyncio.run(asyncio.wait_for(go(), 5))
