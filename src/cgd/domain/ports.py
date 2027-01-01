from collections.abc import AsyncGenerator, Callable, Iterable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Protocol

from cgd.domain.grants import Grant
from cgd.domain.models import (
    Action,
    ChatRequest,
    Decision,
    Exposure,
    Fact,
    Group,
    GroupKind,
    ModelEvent,
    PluginState,
    Profile,
    SessionChange,
    SessionInfo,
    Step,
    Summary,
    TaskState,
    ToolCall,
    ToolOutput,
    ToolSchema,
    Turn,
    TurnRef,
)
from cgd.domain.passages import Area, Hit, Passage
from cgd.domain.schedule import Scheduled


class ChatModel(Protocol):
    def stream(self, request: ChatRequest) -> AsyncGenerator[ModelEvent]:
        """Stream one answer; the last event is `Finished`.

        Closing the generator early must stop the generation on the backend.
        """
        ...


class Policy(Protocol):
    def decide(self, action: Action, exposure: Exposure) -> Decision:
        """Deterministic and without a model: this is what limits the assistant."""
        ...

    def without_secrets(self, text: str) -> str:
        """What may be saved of a text while sensitive data are open."""
        ...


class Journal(Protocol):
    def add(self, action: str, app: str, outcome: str, source: str = "") -> None:
        """Record for the user what was done. Must not contain anything confidential.

        `source` says how the user has decided: "click" or "voice".
        """
        ...


class Plugins(Protocol):
    """What the user has opened for the assistant. Only a click of the user changes it."""

    def state(self, plugin: str) -> PluginState: ...

    def turn(self, plugin: str, is_on: bool) -> None:
        """Raises `StorageError` if the choice could not be saved; then nothing changes."""
        ...


class Toolbox(Protocol):
    """The methods block and are therefore called in a thread. They raise `ToolError`."""

    @property
    def schemas(self) -> tuple[ToolSchema, ...]: ...

    def project(self, text: str) -> Path:
        """The folder that the user wants to open for work without questions."""
        ...

    def prepare(self, call: ToolCall, grant: Grant | None = None) -> Action:
        """Validate a call and describe its effect without changing anything.

        Says nothing about protected files that the grant does not open.
        """
        ...

    def execute(
        self, action: Action, save_undo: Callable[[str], None], cancelled: Callable[[], bool]
    ) -> ToolOutput:
        """Carry out an authorised action. `save_undo` is called before anything changes.

        Long actions ask `cancelled` regularly; short changes are completed regardless.
        """
        ...

    def undo(self, data: str, grant: Grant | None = None) -> str: ...

    def forget(self, data: str) -> None:
        """Remove what was kept for undoing a change. The change itself stays."""
        ...


class ConversationStore(Protocol):
    """Synchronous on purpose: writes are short, and must also succeed during cancellation."""

    def begin_turn(
        self, session_id: int | None, question: str, profile: Profile, asked_at: datetime
    ) -> TurnRef:
        """Save a question before the model runs. Without a session, a new one is created."""
        ...

    def finish_turn(self, turn: TurnRef, answer: str, state: TaskState) -> None: ...

    def add_step(self, turn: TurnRef, step: Step) -> Step:
        """Save a new step; the returned one has its id."""
        ...

    def save_step(self, step: Step) -> None:
        """Save state, result and undo data of an existing step."""
        ...

    def step(self, session_id: int, step_id: int) -> tuple[TurnRef, Step] | None: ...

    def turns(self, session_id: int) -> Sequence[Turn]:
        """All turns of a session in order, including those that ended without an answer."""
        ...

    def summary(self, session_id: int) -> Summary | None:
        """The newest summary of a session."""
        ...

    def save_summary(self, session_id: int, summary: Summary) -> None: ...

    def delete_session(self, session_id: int) -> None:
        """Remove a session with everything that belongs to it, without leaving traces."""
        ...

    def sessions(self, limit: int, archived: bool | None = None) -> Sequence[SessionInfo]:
        """The most recently used sessions first.

        Those that are pinned or sorted into something are always among them. Without `archived`,
        it does not matter whether they are in the archive.
        """
        ...

    def change_session(self, session_id: int, change: SessionChange) -> bool:
        """Return whether the session exists."""
        ...

    def trash_session(self, session_id: int, is_trashed: bool) -> None:
        """Hide a session everywhere, or bring it back."""
        ...

    def trashed(self) -> Sequence[int]: ...

    def groups(self) -> Sequence[Group]: ...

    def add_group(self, kind: GroupKind, name: str) -> Group: ...

    def rename_group(self, group_id: int, name: str) -> None: ...

    def delete_group(self, group_id: int) -> None:
        """The conversations in it stay."""
        ...


class Memory(Protocol):
    """What the user asked to remember. Implemented by the same store as the conversations."""

    def facts(self) -> Sequence[Fact]:
        """Everything that is currently remembered, oldest first."""
        ...

    def add_fact(self, text: str, turn_id: int | None, replaces: int | None) -> Fact:
        """Save a fact. Without a turn, the user has entered it by hand."""
        ...

    def take_back(self, fact_id: int) -> bool:
        """Undo adding a fact, which restores the one it had replaced. False: not possible."""
        ...

    def delete_fact(self, fact_id: int) -> None:
        """Remove a fact and its earlier versions without leaving traces."""
        ...


class Timetable(Protocol):
    """Reminders and scheduled tasks. Implemented by the same store as the conversations."""

    def scheduled(self) -> Sequence[Scheduled]:
        """All of them, the next one first."""
        ...

    def save_scheduled(self, entry: Scheduled) -> Scheduled:
        """Save a new one, which has the id 0, or a changed one. The returned one has its id."""
        ...

    def delete_scheduled(self, number: int) -> None: ...


class Embedder(Protocol):
    """Turns texts into vectors that are close to each other if the meaning is similar."""

    @property
    def name(self) -> str:
        """Vectors of different models cannot be compared."""
        ...

    @property
    def is_installed(self) -> bool: ...

    def of_passages(self, texts: Sequence[str]) -> Sequence[bytes]: ...

    def closest(
        self, query: str, vectors: Sequence[tuple[int, bytes]], limit: int
    ) -> Sequence[tuple[int, float]]:
        """The ids of the closest vectors with their similarity, the best first."""
        ...

    def fitting(
        self, query: str, vectors: Sequence[tuple[int, bytes]]
    ) -> Sequence[tuple[int, float]]:
        """Only those that are probably about the same, the best first. Can be none."""
        ...


class Archive(Protocol):
    """Past conversations and the user's documents. Implemented by the same store."""

    def conversations(
        self, since: datetime | None, until: datetime | None, without_turn: int | None, limit: int
    ) -> Sequence[SessionInfo]:
        """Those that were active in a period, without the one that the turn belongs to."""
        ...

    def groups(self) -> Sequence[Group]: ...

    def turns(self, session_id: int) -> Sequence[Turn]: ...

    def find_words(self, area: Area, words: Sequence[str], limit: int) -> Sequence[int]:
        """Passages with any of the words, the best first. Each has three letters or more."""
        ...

    def containing(self, term: str) -> Sequence[tuple[int, int]]:
        """Session and passage wherever a term occurs in a conversation, also inside words."""
        ...

    def vectors(self, area: Area, model: str) -> Sequence[tuple[int, bytes]]: ...

    def hits(self, ids: Sequence[int]) -> Sequence[Hit]: ...

    def without_vector(self, model: str, limit: int) -> Sequence[tuple[int, str]]: ...

    def save_vectors(self, model: str, vectors: Mapping[int, bytes]) -> None: ...

    def documents(self) -> Mapping[str, tuple[int, int]]:
        """Path, time of the last change in nanoseconds, and size of all that are known."""
        ...

    def save_document(
        self, path: str, modified_ns: int, size: int, found: Sequence[Passage], problem: str = ""
    ) -> None:
        """Replace what is known of a document in one step."""
        ...

    def remove_documents(self, paths: Iterable[str]) -> None:
        """Forget these documents without leaving traces."""
        ...

    def passage_counts(self) -> tuple[int, int, int]:
        """Documents that were read, their passages, and all passages without a vector."""
        ...
