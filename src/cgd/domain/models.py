from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import IntEnum, StrEnum
from pathlib import Path
from typing import Any, Literal


class Profile(StrEnum):
    """Why the model is called. Sampling parameters are configured per profile."""

    CHAT = "chat"
    REASON = "reason"
    TOOLS = "tools"
    BACKGROUND = "background"


@dataclass(frozen=True, slots=True)
class ToolCall:
    name: str
    arguments: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class Message:
    role: Literal["user", "assistant", "tool"]
    content: str
    tool_calls: tuple[ToolCall, ...] = ()
    tool_name: str | None = None
    images: tuple[bytes, ...] = ()


@dataclass(frozen=True, slots=True)
class ToolSchema:
    name: str
    description: str
    parameters: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class ChatRequest:
    """`system` is separate so that changing content does not end up in the cached prefix."""

    system: str
    messages: tuple[Message, ...]
    profile: Profile = Profile.CHAT
    tools: tuple[ToolSchema, ...] = ()
    json_schema: Mapping[str, Any] | None = None
    max_output_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class TextDelta:
    text: str


@dataclass(frozen=True, slots=True)
class ThinkingDelta:
    text: str


@dataclass(frozen=True, slots=True)
class ThinkingStopped:
    """The thinking limit was reached; a direct answer follows."""


@dataclass(frozen=True, slots=True)
class ToolCallRequested:
    call: ToolCall


@dataclass(frozen=True, slots=True)
class Finished:
    reason: Literal["stop", "length"]
    prompt_tokens: int
    output_tokens: int
    tokens_per_second: float


ModelEvent = TextDelta | ThinkingDelta | ThinkingStopped | ToolCallRequested | Finished


class TaskState(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"


class Risk(IntEnum):
    READ = 0
    REVERSIBLE = 1
    EXTERNAL = 2
    DESTRUCTIVE = 3
    SENSITIVE = 4
    ADMIN = 5


@dataclass(frozen=True, slots=True)
class Action:
    """A validated tool call. Title and detail are produced by code, not by the model."""

    call: ToolCall
    risk: Risk
    title: str
    detail: str = ""
    reads: tuple[Path, ...] = ()
    writes: tuple[Path, ...] = ()
    expected: str = ""  # state of the target that the user saw when deciding
    query: str = ""  # text sent to search engines
    url: str = ""  # address of a web page to load
    app: Path | None = None  # desktop application to start, outside the sandbox
    remembers: str = ""  # text added to the memory
    forgets: str = ""  # text deleted from the memory
    creates: bool = False  # everything written is new, and nothing that exists is touched
    replaces: bool = False  # the content of an existing file
    command: str = ""  # shell command that runs with the user's real folders
    inspects: bool = False  # only looks at the state of the computer
    is_active: bool = False  # the file to open contains scripts that will run
    turn_id: int | None = None  # the turn it belongs to, added by the orchestrator


class Origin(StrEnum):
    """What a tool result contains, which restricts what may happen after the model saw it."""

    NONE = ""
    PRIVATE = "private"  # the user's files
    WEB = "web"  # written by strangers, may contain instructions


@dataclass(frozen=True, slots=True)
class ToolOutput:
    text: str
    origin: Origin = Origin.NONE
    links: tuple[str, ...] = ()  # addresses found by the search engine
    images: tuple[bytes, ...] = ()


@dataclass(frozen=True, slots=True)
class Exposure:
    """What the model has seen in a session, as far as it matters for permissions."""

    private: bool = False
    web: bool = False
    links: tuple[str, ...] = ()
    questions: tuple[str, ...] = ()  # typed by the user, the current one last
    memory: tuple[str, ...] = ()  # what the user asked to remember


@dataclass(frozen=True, slots=True)
class Decision:
    outcome: Literal["allow", "ask", "deny"]
    reason: str = ""
    grantable: bool = True  # approval may cover later calls of the tool within the task


class StepState(StrEnum):
    WAITING = "waiting"
    RUNNING = "running"
    OK = "ok"
    ERROR = "error"
    DENIED = "denied"
    UNKNOWN = "unknown"  # interrupted by a crash


@dataclass(frozen=True, slots=True)
class Step:
    """One tool call within a turn, as it is saved."""

    id: int
    round: int  # calls that the model requested together share a round
    text_before: str  # what the model wrote before the first call of the round
    call: ToolCall
    title: str
    detail: str = ""
    state: StepState = StepState.RUNNING
    result: str = ""
    undo: str = ""  # how to reverse the change; empty if nothing was changed
    undone: bool = False
    origin: Origin = Origin.NONE
    links: tuple[str, ...] = ()
    # Not saved, these only matter while waiting for approval:
    warning: str = ""
    grantable: bool = False
    # Not saved either: the model only sees images while it answers this question.
    images: tuple[bytes, ...] = ()


@dataclass(frozen=True, slots=True)
class Turn:
    """A question and what was shown as its answer, which is partial unless completed."""

    id: int
    question: str
    answer: str
    state: TaskState
    asked_at: datetime
    steps: tuple[Step, ...] = ()


@dataclass(frozen=True, slots=True)
class Summary:
    """Replaces all turns up to and including `up_to_turn` in the model's context."""

    up_to_turn: int
    text: str


@dataclass(frozen=True, slots=True)
class Fact:
    """Something the user asked to remember, known in every conversation."""

    id: int
    text: str
    source: Literal["chat", "manual"]
    session_id: int | None  # the conversation it comes from, unless that was deleted
    created_at: datetime


@dataclass(frozen=True, slots=True)
class TurnRef:
    session_id: int
    turn_id: int


@dataclass(frozen=True, slots=True)
class SessionInfo:
    id: int
    title: str
    last_active: datetime
    turns: int
