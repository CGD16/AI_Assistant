import asyncio
import time
from pathlib import Path

import pytest

from cgd.app import system_prompt
from cgd.config import Settings
from cgd.domain.models import (
    ChatRequest,
    Finished,
    Message,
    Profile,
    TextDelta,
    ToolCallRequested,
    ToolSchema,
)
from cgd.llm.ollama import OllamaModel
from cgd.policy.files import FileScope

pytestmark = pytest.mark.gpu


def user(text: str, profile: Profile = Profile.CHAT, *tools: ToolSchema) -> ChatRequest:
    return ChatRequest("Du bist ein knapper Assistent.", (Message("user", text),), profile, tools)


def test_answers_on_the_gpu_and_stops_when_closed():
    async def go() -> None:
        model = OllamaModel(Settings())
        try:
            events = [e async for e in model.stream(user("Antworte nur mit dem Wort: Hallo"))]
            assert "hallo" in "".join(e.text for e in events if isinstance(e, TextDelta)).lower()
            assert isinstance(events[-1], Finished)
            assert await model.gpu_share() == 1

            long = model.stream(user("Schreibe eine sehr lange Geschichte mit 1500 Wörtern."))
            for _ in range(5):
                await anext(long)
            await long.aclose()
            # If the story were still being generated, this would wait about 40 s.
            start = time.monotonic()
            await anext(model.stream(user("Sag: Ja")))
            assert time.monotonic() - start < 2
        finally:
            await model.aclose()

    asyncio.run(go())


def test_calculates_correctly_after_short_answers():
    """Regression: without the prompt rule on calculations, 8 of 8 answers were wrong."""
    history = (
        Message("user", "Wie heiße ich? Ich bin Alex. Ein Satz."),
        Message("assistant", "Du heißt Alex."),
        Message("user", "Ein Zug fährt 9:40 ab, 85 km/h, 212 km. Wann kommt er an?"),
    )

    async def go() -> str:
        model = OllamaModel(Settings())
        try:
            events = model.stream(
                ChatRequest(
                    system_prompt(Settings(), FileScope([], Path("/w"), Path("/d"))), history
                )
            )
            return "".join([e.text async for e in events if isinstance(e, TextDelta)])
        finally:
            await model.aclose()

    text = asyncio.run(go())
    assert "12:10" in text or "12:09" in text


def test_requests_a_tool():
    schema = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}
    tool = ToolSchema("open_app", "Startet eine Anwendung", schema)

    async def go() -> None:
        model = OllamaModel(Settings())
        try:
            request = user("Öffne Firefox", Profile.TOOLS, tool)
            calls = [
                e.call async for e in model.stream(request) if isinstance(e, ToolCallRequested)
            ]
        finally:
            await model.aclose()
        assert [c.name for c in calls] == ["open_app"]
        assert "firefox" in str(calls[0].arguments["name"]).lower()

    asyncio.run(go())
