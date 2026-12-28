from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import replace

from cgd.config import Settings
from cgd.domain.models import ChatRequest, ModelEvent, Profile, ThinkingDelta, ThinkingStopped
from cgd.domain.ports import ChatModel


class ModelGateway:
    """Limits thinking: qwen3.5 can otherwise use its whole output budget without answering."""

    def __init__(self, model: ChatModel, settings: Settings):
        self._model = model
        self._settings = settings

    async def stream(self, request: ChatRequest) -> AsyncGenerator[ModelEvent]:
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
