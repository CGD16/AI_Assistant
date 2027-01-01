import time
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import replace

from cgd.config import Settings
from cgd.domain import telemetry
from cgd.domain.errors import ModelError
from cgd.domain.models import (
    ChatRequest,
    Finished,
    ModelEvent,
    Profile,
    ThinkingDelta,
    ThinkingStopped,
)
from cgd.domain.ports import ChatModel
from cgd.llm.gpu_gate import GpuGate, Preempted


class ModelGateway:
    """Shares the GPU between requests and limits thinking.

    Without a limit, qwen3.5 can use its whole output budget without answering.
    """

    def __init__(self, model: ChatModel, settings: Settings):
        self._model = model
        self._settings = settings
        self._gate = GpuGate()

    async def stream(self, request: ChatRequest) -> AsyncGenerator[ModelEvent]:
        background = request.profile is Profile.BACKGROUND
        gate = self._gate.background() if background else self._gate.interactive()
        asked = time.monotonic()
        started = first = None
        outcome = "stopped"  # by whoever has asked
        finished: Finished | None = None
        try:
            async with gate, aclosing(self._limited(request)) as events:
                started = time.monotonic()
                async for event in events:
                    first = first or time.monotonic()
                    if isinstance(event, Finished):
                        finished, outcome = event, event.reason
                    yield event
        except Preempted as e:
            outcome = "preempted"
            raise ModelError("Hintergrundaufgabe wurde unterbrochen.") from e
        except Exception as e:
            outcome = type(e).__name__
            raise
        finally:
            now = time.monotonic()
            telemetry.note(
                "model",
                profile=request.profile,
                outcome=outcome,
                seconds=now - asked,
                queue_s=(started or now) - asked,
                first_s=first - started if first and started else None,
                load_s=finished.load_s if finished else None,
                read_s=finished.read_s if finished else None,
                prompt_tokens=finished.prompt_tokens if finished else None,
                output_tokens=finished.output_tokens if finished else None,
                tokens_per_second=finished.tokens_per_second if finished else None,
                messages=len(request.messages),
                images=sum(len(m.images) for m in request.messages),
            )

    async def _limited(self, request: ChatRequest) -> AsyncGenerator[ModelEvent]:
        limit = self._settings.profile(request.profile).max_thinking_tokens
        used = 0
        async with aclosing(self._model.stream(request)) as events:
            async for event in events:
                if isinstance(event, ThinkingDelta):
                    used += 1  # Ollama sends about one token per chunk.
                    if used > limit:
                        break
                yield event
            else:
                return
        yield ThinkingStopped()
        async with aclosing(self._model.stream(replace(request, profile=Profile.CHAT))) as events:
            async for event in events:
                yield event
