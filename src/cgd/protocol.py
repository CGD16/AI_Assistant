"""Messages between the service and its clients, sent as JSON over a WebSocket.

After (re)connecting, a client attaches to a session and receives a snapshot that includes
the text of a running answer. The events that follow continue exactly from there.
"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, TypeAdapter, field_serializer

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
    agent: bool = False  # plan this request in any case


class CancelTask(Wire):
    type: Literal["task.cancel"] = "task.cancel"
    task_id: int


class DecideApproval(Wire):
    """The id stands for exactly the action that was shown; it cannot change afterwards."""

    type: Literal["approval.decide"] = "approval.decide"
    step_id: int
    # task and session: see StepView.grantable and for_session
    # enable: turns on the plugin that is named in the step
    decision: Literal["once", "task", "session", "deny", "enable"]
    approval: Annotated[str, Field(max_length=40)] = ""  # from the step, if the client knows it
    # For this one action. It goes to the program, and is neither saved nor shown to the model.
    secret: Annotated[SecretStr, Field(max_length=500)] = SecretStr("")

    @field_serializer("secret", when_used="json")
    def _send(self, secret: SecretStr) -> str:
        return secret.get_secret_value()


class AnswerAloud(Wire):
    """What the user said while an approval request was shown. The service judges whether it is
    a clear answer."""

    type: Literal["approval.say"] = "approval.say"
    step_id: int
    approval: Annotated[str, Field(min_length=1, max_length=40)]  # the request that was shown
    text: Annotated[str, Field(min_length=1, max_length=2000)]


class UndoStep(Wire):
    type: Literal["step.undo"] = "step.undo"
    step_id: int


class RevokeGrant(Wire):
    """Close sensitive data again. Opening them takes a statement of the user in a message."""

    type: Literal["grant.revoke"] = "grant.revoke"


class OpenProject(Wire):
    """The user lets the assistant work in a folder without being asked, for this session."""

    type: Literal["project.open"] = "project.open"
    folder: Annotated[str, Field(min_length=1, max_length=1000)]
    minutes: Annotated[float, Field(ge=0, le=480)] = 60  # 0: until the session ends


class WindowFocus(Wire):
    """Whether the user's keyboard is in this window. The assistant must never operate it."""

    type: Literal["window.focus"] = "window.focus"
    has_focus: bool


ClientEvent = Annotated[
    Attach
    | InputText
    | CancelTask
    | DecideApproval
    | AnswerAloud
    | UndoStep
    | WindowFocus
    | RevokeGrant
    | OpenProject,
    Field(discriminator="type"),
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
    for_session: bool = False  # and until the conversation is left
    plugin: str = ""  # name of the plugin that has to be turned on
    needs_secret: bool = False  # the user has to enter a password
    approval: str = ""  # stands for this one request
    # Whether it can be permitted by voice. critical: only if the user has turned that on
    voice: Literal["yes", "critical", "never"] = "never"
    is_blind: bool = False  # recognising the windows would help


class TurnView(Wire):
    id: int
    question: str
    steps: list[StepView]
    answer: str
    state: TaskState


class ActiveTask(Wire):
    task_id: int
    question: str
    steps: list[StepView] = []
    text: str = ""  # since the last step
    thinking: Literal["no", "running", "limit", "planning", "checking", "working"] = "no"
    detail: str = ""  # which part of a larger task


class GrantView(Wire):
    """The user has opened sensitive data for this session."""

    label: str
    until: datetime | None  # None: until the session ends
    project: str = ""  # folder in which it works without being asked


class Snapshot(Wire):
    type: Literal["session.snapshot"] = "session.snapshot"
    session_id: int | None
    turns: list[TurnView]  # finished turns only
    active: ActiveTask | None
    grant: GrantView | None = None


class GrantChanged(Wire):
    type: Literal["grant.changed"] = "grant.changed"
    grant: GrantView | None


class ProjectWanted(Wire):
    """The user has asked for it in a message. Only a click in the dialog opens it."""

    type: Literal["project.wanted"] = "project.wanted"
    folder: str


class TaskStarted(Wire):
    type: Literal["task.started"] = "task.started"
    task: ActiveTask


class Thinking(Wire):
    type: Literal["task.thinking"] = "task.thinking"
    task_id: int
    thinking: Literal["running", "limit", "planning", "checking", "working"]
    detail: str = ""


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


class ScheduleChanged(Wire):
    """A reminder is due, or something about the scheduled entries has changed."""

    type: Literal["schedule.changed"] = "schedule.changed"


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
    | GrantChanged
    | ProjectWanted
    | ScheduleChanged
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
    title_is_custom: bool = False  # given by the user, otherwise the first question
    is_pinned: bool = False
    pinned_at: datetime | None = None
    section_id: int | None = None
    project_id: int | None = None
    is_unread: bool = False
    is_archived: bool = False


class SessionChange(Wire):
    """What is missing stays as it is. An empty title brings back the first question."""

    title: Annotated[str, Field(max_length=200)] = ""
    is_pinned: bool = False
    is_unread: bool = False
    is_archived: bool = False
    section_id: int | None = None
    project_id: int | None = None


class GroupView(Wire):
    """A section or a project, which conversations are sorted into."""

    id: int
    kind: Literal["section", "project"]
    name: str


class GroupName(Wire):
    name: Annotated[str, Field(min_length=1, max_length=60)]


class NewGroup(GroupName):
    kind: Literal["section", "project"]


class Trashed(Wire):
    files: list[str]  # copies of added files that the user may delete as well


class TrashChoice(Wire):
    with_files: bool


class FoundChat(SessionView):
    """A conversation that the user has searched for."""

    kind: Literal["words", "meaning", "both"]
    turn_id: int  # where it was found; 0: only in title or date
    pieces: list[str]  # of a snippet; every second one is what was looked for


class FoundChats(Wire):
    chats: list[FoundChat]
    note: str = ""


class FactText(Wire):
    text: Annotated[str, Field(min_length=1, max_length=2000)]


class FactView(Wire):
    """An entry of the memory."""

    id: int
    text: str
    source: Literal["chat", "manual"]
    session_id: int | None
    created_at: datetime


class ScheduledView(Wire):
    """A reminder or a scheduled task."""

    id: int
    kind: Literal["reminder", "task"]
    text: str
    when: str  # the rule in words
    next_at: datetime | None
    is_paused: bool
    told_at: datetime | None  # was due then, and waits for the user to confirm it
    is_missed: bool
    session_id: int | None  # with the results


class AutostartView(Wire):
    """Whether the service starts after login, and runs without a window."""

    is_possible: bool
    is_on: bool
    can_restart: bool  # the page is connected to the service in the background


class PauseSwitch(Wire):
    is_paused: bool


class GpuView(Wire):
    used_mib: int
    total_mib: int
    utilisation: int


class Preferences(Wire):
    """Chosen in the interface, unlike the settings in the configuration file."""

    avatar: Literal["male", "female"] = "male"  # the face in the conversation mode
    voice_critical: bool = False  # critical actions may be permitted by voice as well
    sidebar: bool = True  # shown in wide windows


class PluginView(Wire):
    id: str
    name: str
    hint: str
    is_on: bool
    rights: tuple[str, ...]  # that apply now


class PluginSwitch(Wire):
    is_on: bool


class ActionView(Wire):
    """What the assistant did on the desktop. Never contains what was typed."""

    time: datetime
    action: str
    app: str
    outcome: str
    source: Literal["", "click", "voice"] = ""  # how the user has decided
    cause: str = ""  # why it failed or was interrupted, for finding false alarms


class TraceEntry(Wire):
    kind: str
    text: str


class TraceView(Wire):
    """Plan and checks of an answer, for finding mistakes. Never saved."""

    session_id: int
    at: datetime
    question: str
    entries: list[TraceEntry]


class PluginsView(Wire):
    plugins: list[PluginView]
    actions: list[ActionView]  # the newest first


class CheckView(Wire):
    """A requirement of the mouse and keyboard control."""

    name: str
    is_met: bool
    hint: str
    fix: Literal["", "windows", "extension"] = ""  # with a click: POST /api/control/{fix}


class Status(Wire):
    assistant_name: str
    model: str
    context_tokens: int
    model_gpu_share: float | None  # None: not loaded, or Ollama is not reachable
    gpu: GpuView | None
    speak_answers: bool
    listen_for_name: bool
    preferences: Preferences
