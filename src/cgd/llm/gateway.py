from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import replace

from cgd.config import Settings
from cgd.domain.errors import ModelError
from cgd.domain.models import ChatRequest, ModelEvent, Profile, ThinkingDelta, ThinkingStopped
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
        try:
            async with gate, aclosing(self._limited(request)) as events:
                async for event in events:
                    yield event
        except Preempted as e:
            raise ModelError("Hintergrundaufgabe wurde unterbrochen.") from e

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
