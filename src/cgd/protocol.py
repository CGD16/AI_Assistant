"""Messages between the service and its clients, sent as JSON over a WebSocket.

After (re)connecting, a client attaches to a session and receives a snapshot that includes
the text of a running answer. The events that follow continue exactly from there.
"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from cgd.domain.models import Profile, StepState, TaskState


class Wire(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# Client to service


class Attach(Wire):
    type: Literal["session.attach"] = "session.attach"
    session_id: int | None = None  # None: the next input starts a new session


class InputText(Wire):
    type: Literal["input.text"] = "input.text"
    text: Annotated[str, Field(min_length=1, max_length=200_000)]
    profile: Literal[Profile.CHAT, Profile.REASON] = Profile.CHAT


class CancelTask(Wire):
    type: Literal["task.cancel"] = "task.cancel"
    task_id: int


class DecideApproval(Wire):
    """The id stands for exactly the action that was shown; it cannot change afterwards."""

    type: Literal["approval.decide"] = "approval.decide"
    step_id: int
    decision: Literal["once", "task", "deny"]  # task: see StepView.grantable


class UndoStep(Wire):
    type: Literal["step.undo"] = "step.undo"
    step_id: int


ClientEvent = Annotated[
    Attach | InputText | CancelTask | DecideApproval | UndoStep, Field(discriminator="type")
]
client_event: TypeAdapter[ClientEvent] = TypeAdapter(ClientEvent)


# Service to client


class StepView(Wire):
    id: int
    text_before: str
    title: str
    detail: str
    state: StepState
    result: str
    can_undo: bool
    undone: bool
    warning: str = ""  # what to look out for before approving
    grantable: bool = False  # approval can be extended to the whole task


class TurnView(Wire):
    question: str
    steps: list[StepView]
    answer: str
    state: TaskState


class ActiveTask(Wire):
    task_id: int
    question: str
    steps: list[StepView] = []
    text: str = ""  # since the last step
    thinking: Literal["no", "running", "limit"] = "no"


class Snapshot(Wire):
    type: Literal["session.snapshot"] = "session.snapshot"
    session_id: int | None
    turns: list[TurnView]  # finished turns only
    active: ActiveTask | None


class TaskStarted(Wire):
    type: Literal["task.started"] = "task.started"
    task: ActiveTask


class Thinking(Wire):
    type: Literal["task.thinking"] = "task.thinking"
    task_id: int
    thinking: Literal["running", "limit"]


class TextAdded(Wire):
    type: Literal["text.delta"] = "text.delta"
    task_id: int
    text: str


class StepChanged(Wire):
    """A step is new or has changed. A new step takes over the text streamed before it."""

    type: Literal["task.step"] = "task.step"
    task_id: int
    step: StepView


class Stats(Wire):
    first_text_s: float
    tokens_per_second: float
    context_tokens: int


class TaskFinished(Wire):
    type: Literal["task.finished"] = "task.finished"
    task_id: int
    state: TaskState
    notice: str | None = None  # why it failed, or a restriction of the answer
    stats: Stats | None = None


class SessionsChanged(Wire):
    type: Literal["sessions.changed"] = "sessions.changed"


class ErrorEvent(Wire):
    type: Literal["error"] = "error"
    message: str


ServerEvent = Annotated[
    Snapshot
    | TaskStarted
    | Thinking
    | TextAdded
    | StepChanged
    | TaskFinished
    | SessionsChanged
    | ErrorEvent,
    Field(discriminator="type"),
]
server_event: TypeAdapter[ServerEvent] = TypeAdapter(ServerEvent)


# REST


class SessionView(Wire):
    id: int
    title: str
    last_active: datetime
    turns: int


class FactText(Wire):
    text: Annotated[str, Field(min_length=1, max_length=2000)]


class FactView(Wire):
    """An entry of the memory."""

    id: int
    text: str
    source: Literal["chat", "manual"]
    session_id: int | None
    created_at: datetime


class GpuView(Wire):
    used_mib: int
    total_mib: int
    utilisation: int


class Preferences(Wire):
    """Chosen in the interface, unlike the settings in the configuration file."""

    avatar: Literal["male", "female"] = "male"  # the face in the conversation mode


class Status(Wire):
    assistant_name: str
    model: str
    context_tokens: int
    model_gpu_share: float | None  # None: not loaded, or Ollama is not reachable
    gpu: GpuView | None
    speak_answers: bool
    listen_for_name: bool
    preferences: Preferences
