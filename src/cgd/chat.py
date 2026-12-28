from collections.abc import AsyncGenerator
from contextlib import aclosing

from cgd.domain.models import (
    ChatRequest,
    Finished,
    Message,
    ModelEvent,
    Profile,
    TaskState,
    TextDelta,
    Turn,
)
from cgd.domain.ports import ChatModel, ConversationStore

INCOMPLETE = " [Antwort hier abgebrochen]"


class Conversation:
    """The current session. Every turn is saved before and after the model runs."""

    def __init__(self, model: ChatModel, store: ConversationStore, system: str):
        self._model = model
        self._store = store
        self._system = system
        self._session_id: int | None = None
        self._turns: list[Turn] = []

    @property
    def turns(self) -> tuple[Turn, ...]:
        return tuple(self._turns)

    def start_new(self) -> None:
        """The session is only created with the first question, so no empty ones are saved."""
        self._session_id = None
        self._turns = []

    def open(self, session_id: int) -> None:
        self._turns = list(self._store.turns(session_id))
        self._session_id = session_id

    async def ask(self, text: str, profile: Profile = Profile.CHAT) -> AsyncGenerator[ModelEvent]:
        request = ChatRequest(self._system, (*self._history(), Message("user", text)), profile)
        ref = self._store.begin_turn(self._session_id, text, profile)
        self._session_id = ref.session_id
        answer = ""
        state = TaskState.CANCELLED
        try:
            async with aclosing(self._model.stream(request)) as events:
                async for event in events:
                    if isinstance(event, TextDelta):
                        answer += event.text
                    elif isinstance(event, Finished):
                        state = TaskState.COMPLETED
                    yield event
        except Exception:
            state = TaskState.FAILED
            raise
        finally:
            self._turns.append(Turn(text, answer, state))
            self._store.finish_turn(ref, answer, state)

    def _history(self) -> list[Message]:
        """Turns without an answer are left out: the model expects alternating roles."""
        history: list[Message] = []
        for turn in self._turns:
            if turn.answer:
                suffix = "" if turn.state is TaskState.COMPLETED else INCOMPLETE
                history.append(Message("user", turn.question))
                history.append(Message("assistant", turn.answer + suffix))
        return history
