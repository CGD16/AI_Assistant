from collections.abc import AsyncGenerator, Sequence

from cgd.domain.models import ChatRequest, ModelEvent


class FakeModel:
    """Replays scripted answers, so that tests need no GPU."""

    def __init__(self, *answers: Sequence[ModelEvent]):
        self._answers = list(answers)
        self.requests: list[ChatRequest] = []
        self.closed_early = 0

    async def stream(self, request: ChatRequest) -> AsyncGenerator[ModelEvent]:
        self.requests.append(request)
        try:
            for event in self._answers.pop(0):
                yield event
        except GeneratorExit:
            self.closed_early += 1
            raise
