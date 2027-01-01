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


class FakeEmbedder:
    """Implements the `Embedder` port: words of the same group have the same meaning."""

    name = "fake"

    def __init__(self, *groups: str, is_installed: bool = True):
        self._groups = [group.split() for group in groups]
        self.is_installed = is_installed

    def of_passages(self, texts: Sequence[str]) -> Sequence[bytes]:
        return [bytes(self._meaning(text)) for text in texts]

    def closest(
        self, query: str, vectors: Sequence[tuple[int, bytes]], limit: int
    ) -> Sequence[tuple[int, float]]:
        wanted = self._meaning(query)
        likeness = [
            (i, float(sum(a * b for a, b in zip(wanted, vector, strict=True))))
            for i, vector in vectors
        ]
        return sorted(likeness, key=lambda found: -found[1])[:limit]

    def fitting(
        self, query: str, vectors: Sequence[tuple[int, bytes]]
    ) -> Sequence[tuple[int, float]]:
        return [found for found in self.closest(query, vectors, len(vectors)) if found[1] > 0]

    def _meaning(self, text: str) -> list[int]:
        return [int(any(word in text.lower() for word in group)) for group in self._groups]
