from collections.abc import AsyncGenerator, Sequence
from typing import Protocol

from cgd.domain.models import (
    ChatRequest,
    ModelEvent,
    Profile,
    SessionInfo,
    Summary,
    TaskState,
    Turn,
    TurnRef,
)


class ChatModel(Protocol):
    def stream(self, request: ChatRequest) -> AsyncGenerator[ModelEvent]:
        """Stream one answer; the last event is `Finished`.

        Closing the generator early must stop the generation on the backend.
        """
        ...


class ConversationStore(Protocol):
    """Synchronous on purpose: writes are short, and must also succeed during cancellation."""

    def begin_turn(self, session_id: int | None, question: str, profile: Profile) -> TurnRef:
        """Save a question before the model runs. Without a session, a new one is created."""
        ...

    def finish_turn(self, turn: TurnRef, answer: str, state: TaskState) -> None: ...

    def turns(self, session_id: int) -> Sequence[Turn]:
        """All turns of a session in order, including those that ended without an answer."""
        ...

    def summary(self, session_id: int) -> Summary | None:
        """The newest summary of a session."""
        ...

    def save_summary(self, session_id: int, summary: Summary) -> None: ...

    def sessions(self, limit: int) -> Sequence[SessionInfo]:
        """The most recently used sessions first."""
        ...
