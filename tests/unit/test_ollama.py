import asyncio
import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from cgd.config import Settings
from cgd.domain.errors import ModelError, ModelNotFound, ModelTimeout, ModelUnavailable
from cgd.domain.models import (
    ChatRequest,
    Finished,
    Message,
    ModelEvent,
    Profile,
    TextDelta,
    ThinkingDelta,
    ToolCall,
    ToolCallRequested,
)
from cgd.llm.ollama import OllamaModel

REQUEST = ChatRequest("sys", (Message("user", "hi"),))
DONE: dict[str, Any] = {
    "message": {"content": ""},
    "done": True,
    "done_reason": "stop",
    "prompt_eval_count": 7,
    "eval_count": 10,
    "eval_duration": 500_000_000,
}


def collect(
    handler: Callable[[httpx.Request], Any], request: ChatRequest = REQUEST, **settings: Any
) -> list[ModelEvent]:
    async def go() -> list[ModelEvent]:
        model = OllamaModel(Settings(**settings), httpx.MockTransport(handler))
        try:
            return [e async for e in model.stream(request)]
        finally:
            await model.aclose()

    return asyncio.run(go())


def reply(*chunks: dict[str, Any]) -> Callable[[httpx.Request], httpx.Response]:
    return lambda _: httpx.Response(200, text="\n".join(json.dumps(c) for c in chunks))


def test_translates_every_event_kind():
    call = {"function": {"name": "open", "arguments": {"app": "Firefox"}}}
    events = collect(
        reply(
            {"message": {"thinking": "hm"}},
            {"message": {"content": "Hallo"}},
            {"message": {"content": "", "tool_calls": [call]}},
            DONE,
        )
    )
    assert events == [
        ThinkingDelta("hm"),
        TextDelta("Hallo"),
        ToolCallRequested(ToolCall("open", {"app": "Firefox"})),
        Finished("stop", 7, 10, 20.0),
    ]


@pytest.mark.parametrize(("profile", "think"), [(Profile.CHAT, False), (Profile.REASON, True)])
def test_sends_fixed_context_and_thinking_per_profile(profile: Profile, think: bool):
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return reply(DONE)(request)

    collect(handler, ChatRequest("sys", (Message("user", "x", images=(b"\x01",)),), profile))
    assert seen[0]["think"] is think
    assert seen[0]["options"]["num_ctx"] == 32768
    assert seen[0]["options"]["presence_penalty"] == 0
    assert seen[0]["messages"] == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "x", "images": ["AQ=="]},
    ]


def refuse(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused")


async def hang(request: httpx.Request) -> httpx.Response:
    await asyncio.sleep(10)
    raise AssertionError


def raw(status: int, text: str) -> Callable[[httpx.Request], httpx.Response]:
    return lambda _: httpx.Response(status, text=text)


@pytest.mark.parametrize(
    ("handler", "error"),
    [
        (refuse, ModelUnavailable),
        (hang, ModelTimeout),
        (raw(404, "x"), ModelNotFound),
        (raw(500, "boom"), ModelError),
        (reply({"error": "out of memory"}), ModelError),
        (reply({"message": {"content": "abgeris"}}), ModelError),
        (raw(200, "kein json"), ModelError),
    ],
)
def test_reports_failures_as_model_errors(
    handler: Callable[[httpx.Request], Any], error: type[ModelError]
):
    with pytest.raises(error):
        collect(handler, first_token_timeout_s=0.05)


def prepare(shares: list[float], status: int = 200) -> list[dict[str, Any]]:
    """The requests that load or unload the model, if it is on the GPU by these shares."""
    loads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/ps":
            model = {"name": Settings().model, "size": 100, "size_vram": shares.pop(0) * 100}
            return httpx.Response(200, json={"models": [model]})
        assert request.url.path == "/api/generate"
        loads.append(json.loads(request.content))
        return httpx.Response(status, json={"done": True})

    async def go() -> None:
        model = OllamaModel(Settings(), httpx.MockTransport(handler))
        try:
            await model.prepare()
        finally:
            await model.aclose()

    asyncio.run(go())
    return loads


def test_loads_the_model_in_advance_as_a_question_would():
    [load] = prepare([1])
    assert "prompt" not in load and load["keep_alive"] == -1
    assert load["options"]["num_ctx"] == Settings().context_tokens


def test_loads_the_model_once_more_if_it_is_not_on_the_gpu(caplog: pytest.LogCaptureFixture):
    assert [r["keep_alive"] for r in prepare([0, 1])] == [-1, 0, -1]
    assert not caplog.records
    assert [r["keep_alive"] for r in prepare([0.4, 0.4])] == [-1, 0, -1]
    assert "Only 40 %" in caplog.text


def test_loading_in_advance_may_fail(caplog: pytest.LogCaptureFixture):
    assert len(prepare([], status=500)) == 1
    assert "not loaded in advance" in caplog.text
