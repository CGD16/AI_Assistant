import asyncio
import base64
import json
import logging
import time
from collections.abc import AsyncGenerator
from typing import Any

import httpx

from cgd.config import Settings
from cgd.domain import telemetry
from cgd.domain.errors import ModelError, ModelNotFound, ModelTimeout, ModelUnavailable
from cgd.domain.models import (
    ChatRequest,
    Finished,
    Message,
    ModelEvent,
    TextDelta,
    ThinkingDelta,
    ToolCall,
    ToolCallRequested,
)

log = logging.getLogger(__name__)

WHOLE = 0.999  # share of the model on the GPU, apart from rounding


class OllamaModel:
    """`ChatModel` on Ollama's native API, which exposes `think` and `num_ctx` per request."""

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self._settings = settings
        self._http = httpx.AsyncClient(
            base_url=settings.ollama_url,
            # Reading is limited per token in `stream`, because loading the model takes longer.
            timeout=httpx.Timeout(None, connect=settings.connect_timeout_s),
            transport=transport,
            trust_env=False,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def stream(self, request: ChatRequest) -> AsyncGenerator[ModelEvent]:
        http_request = self._http.build_request("POST", "/api/chat", json=self._payload(request))
        at_least = self._settings.tool_call_timeout_s if request.tools else 0
        limit = max(self._settings.first_token_timeout_s, at_least)
        response: httpx.Response | None = None
        try:
            async with asyncio.timeout(limit):
                response = await self._http.send(http_request, stream=True)
                if response.is_error:
                    await response.aread()
            self._raise_for_status(response)
            lines = response.aiter_lines()
            while True:
                async with asyncio.timeout(limit):
                    line = await anext(lines, None)
                if line is None:
                    raise ModelError("Ollama hat die Antwort vorzeitig beendet.")
                limit = max(self._settings.token_gap_timeout_s, at_least)
                if not line:
                    continue
                chunk: dict[str, Any] = json.loads(line)
                for event in _events(chunk):
                    yield event
                if chunk.get("done"):
                    return
        except TimeoutError as e:
            raise ModelTimeout(f"Ollama hat {limit:.0f} s lang nicht geantwortet.") from e
        except httpx.ConnectError as e:
            raise ModelUnavailable(
                f"Ollama ist unter {self._settings.ollama_url} nicht erreichbar. "
                "Läuft der Dienst? (systemctl status ollama)"
            ) from e
        except httpx.HTTPError as e:
            raise ModelError(f"Verbindung zu Ollama gestört: {e!r}") from e
        except json.JSONDecodeError as e:
            raise ModelError("Ollama hat eine unlesbare Antwort geschickt.") from e
        finally:
            # Closing the connection is what makes Ollama stop generating.
            if response is not None:
                await response.aclose()

    async def prepare(self) -> None:
        """Load the model onto the GPU before the first question. Never raises.

        If it ended up on the processor, it is loaded once more: by now, the memory may be free.
        """
        start = time.monotonic()
        try:
            await self._load(keep_alive=-1)
            share = await self.gpu_share()
            if share is not None and share < WHOLE:
                await self._load(keep_alive=0)  # unloads it
                await self._load(keep_alive=-1)
                share = await self.gpu_share()
            if share is not None and share < WHOLE:
                log.warning("Only %.0f %% of the model is on the GPU.", share * 100)
            seconds = time.monotonic() - start
            telemetry.note("model.loaded", model=self._settings.model, gpu=share, seconds=seconds)
        except (httpx.HTTPError, ModelError) as e:
            log.warning("The model was not loaded in advance: %s", e)

    async def _load(self, keep_alive: int) -> None:
        # With another context size, Ollama would load it again for the first question.
        options = {"num_ctx": self._settings.context_tokens}
        body = {"model": self._settings.model, "keep_alive": keep_alive, "options": options}
        self._raise_for_status(await self._http.post("/api/generate", json=body))

    async def gpu_share(self) -> float | None:
        """Share of the loaded model that is on the GPU, or None if it is not loaded."""
        try:
            response = await self._http.get("/api/ps", timeout=self._settings.connect_timeout_s)
            response.raise_for_status()
            for model in response.json()["models"]:
                if model["name"] == self._settings.model:
                    return model["size_vram"] / model["size"]
        except httpx.HTTPError:
            pass
        return None

    def _payload(self, request: ChatRequest) -> dict[str, Any]:
        profile = self._settings.profile(request.profile)
        payload: dict[str, Any] = {
            "model": self._settings.model,
            "stream": True,
            "think": profile.max_thinking_tokens > 0,
            "keep_alive": -1,
            "messages": [
                {"role": "system", "content": request.system},
                *(_wire_message(m) for m in request.messages),
            ],
            "options": {
                "num_ctx": self._settings.context_tokens,
                "num_predict": request.max_output_tokens or profile.max_output_tokens,
                "temperature": profile.temperature,
                # The model's default of 1.5 distorts JSON and tool arguments.
                "presence_penalty": 0,
            },
        }
        if request.tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                    },
                }
                for t in request.tools
            ]
        if request.json_schema is not None:
            payload["format"] = request.json_schema
        return payload

    def _raise_for_status(self, response: httpx.Response) -> None:
        if response.status_code == 404:
            name = self._settings.model
            raise ModelNotFound(f"Modell {name} fehlt. Installieren mit: ollama pull {name}")
        if response.is_error:
            raise ModelError(f"Ollama-Fehler {response.status_code}: {response.text[:300]}")


def _wire_message(message: Message) -> dict[str, Any]:
    wire: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.tool_calls:
        wire["tool_calls"] = [
            {"function": {"name": c.name, "arguments": c.arguments}} for c in message.tool_calls
        ]
    if message.tool_name:
        wire["tool_name"] = message.tool_name
    if message.images:
        wire["images"] = [base64.b64encode(i).decode() for i in message.images]
    return wire


def _events(chunk: dict[str, Any]) -> list[ModelEvent]:
    if "error" in chunk:
        raise ModelError(f"Ollama-Fehler: {chunk['error']}")
    message = chunk.get("message", {})
    events: list[ModelEvent] = []
    if thinking := message.get("thinking"):
        events.append(ThinkingDelta(thinking))
    if content := message.get("content"):
        events.append(TextDelta(content))
    for call in message.get("tool_calls") or ():
        function = call["function"]
        events.append(ToolCallRequested(ToolCall(function["name"], function["arguments"])))
    if chunk.get("done"):
        tokens = chunk.get("eval_count", 0)
        seconds = chunk.get("eval_duration", 0) / 1e9
        events.append(
            Finished(
                reason="length" if chunk.get("done_reason") == "length" else "stop",
                prompt_tokens=chunk.get("prompt_eval_count", 0),
                output_tokens=tokens,
                tokens_per_second=tokens / seconds if seconds else 0,
                load_s=chunk.get("load_duration", 0) / 1e9,
                read_s=chunk.get("prompt_eval_duration", 0) / 1e9,
            )
        )
    return events
