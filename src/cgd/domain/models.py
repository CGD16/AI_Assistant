from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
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


@dataclass(frozen=True, slots=True)
class Turn:
    """A question and what was shown as its answer, which is partial unless completed."""

    id: int
    question: str
    answer: str
    state: TaskState


@dataclass(frozen=True, slots=True)
class Summary:
    """Replaces all turns up to and including `up_to_turn` in the model's context."""

    up_to_turn: int
    text: str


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
