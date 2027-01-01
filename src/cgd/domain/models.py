from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import IntEnum, StrEnum
from pathlib import Path
from typing import Any, Literal, TypedDict

from cgd.domain.grants import Grant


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
    load_s: float = 0  # until the model was in memory
    read_s: float = 0  # until it had read what it did not know yet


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
class Control:
    """Looks at the screen, or uses mouse and keyboard, or closes a program."""

    kind: Literal[
        "look",
        "click",
        "scroll",
        "keys",
        "text",
        "secret",
        "switch",
        "close",
        "list",
        "arrange",
        "launch",
    ]
    app: str = ""  # the program that is affected, as the user knows it; empty: unknown
    window: str = ""  # its title
    text: str = ""  # what is pressed, typed or clicked
    is_password: bool = False  # the cursor is in a password field
    enters: bool = False  # the text is followed by Enter
    assumed: str = ""  # brought to the front by CGD, but does not tell whether it is there
    stays_local: bool = False  # the program calculates or edits, but cannot send anything
    needs_input: bool = True  # mouse, keyboard or screen, not only a message to the program
    window_id: int = 0  # the one that is meant, if GNOME tells all windows
    place: str = ""  # program, title and workspace for the user, without anything confidential
    is_entry: bool = False  # what is clicked is part of a list, for example an e-mail
    consents: bool = False  # the click would accept more than the necessary cookies
    asks_to_save: bool = False  # the program shows a question about something unsaved
    is_drag: bool = False  # something is moved with the mouse
    loses: bool = False  # the click could answer it so that something is lost
    triggers: str = ""  # what GNOME does for the keys, by its own name; "own": known to the user
    runs: str = ""  # the command that the keys start, if the user has not seen it yet
    is_settings: bool = False  # the program is the settings of GNOME
    beside: str = ""  # texts in the same row as what is clicked there
    becomes_command: bool = False  # the text could be the command of a shortcut
    records: bool = False  # the settings are waiting for the keys of a new shortcut
    windows: tuple[tuple[str, str], ...] = ()  # program and title of several that are arranged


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
    schedules: str = ""  # what is to happen later, or no longer; reading: "list"
    creates: bool = False  # everything written is new, and nothing that exists is touched
    replaces: bool = False  # the content of an existing file
    command: str = ""  # shell command that runs with the user's real folders
    inspects: bool = False  # only looks at the state of the computer
    recalls: Literal["", "conversations", "documents"] = ""  # what is searched in the index
    is_active: bool = False  # the file to open contains scripts that will run
    control: Control | None = None
    plugin: str = ""  # which plugin the affected application belongs to
    is_store: bool = False  # shows the program with which others are installed
    # Added by the orchestrator:
    turn_id: int | None = None  # the turn it belongs to
    approved: bool = False  # the user has just permitted it
    resumes: bool = False  # the user wants to go on with what was stopped in the last answer
    request: str = ""  # what the user wants, so that nothing it is about is put away
    grant: Grant | None = None  # what the user has opened for this session
    is_sensitive: bool = False  # touches what is protected, or comes after having seen it
    secret: str = field(default="", repr=False)  # entered by the user for this action only
    # In a project that the user has opened:
    folder: Path | None = None  # all that the command can see
    hosts: tuple[str, ...] = ()  # which a command wants to reach; without any, it is offline
    is_masked: bool = False  # touches credentials, of which only references are shown
    shown: ToolCall | None = None  # the call without values, for everything that is kept


class Origin(StrEnum):
    """What a tool result contains, which restricts what may happen after the model saw it."""

    NONE = ""
    PRIVATE = "private"  # the user's files
    WEB = "web"  # written by strangers, may contain instructions
    SCREEN = "screen"  # both of it


@dataclass(frozen=True, slots=True)
class ToolOutput:
    text: str
    origin: Origin = Origin.NONE
    links: tuple[str, ...] = ()  # addresses found by the search engine
    images: tuple[bytes, ...] = ()
    is_sensitive: bool = False  # contains what only the grant for the session has opened
    is_withheld: bool = False  # something protected was left out
    code: str = ""  # technical reason of a failure, see `ToolError`
    is_failed: bool = False  # it did not work, but there is something to see
    concealed: tuple[str, ...] = ()  # names of credentials whose values were left out


@dataclass(frozen=True, slots=True)
class Exposure:
    """What the model has seen in a session, as far as it matters for permissions."""

    private: bool = False
    web: bool = False
    links: tuple[str, ...] = ()
    questions: tuple[str, ...] = ()  # typed by the user, the current one last
    screen: bool = False
    was_interrupted: bool = False  # by the user, who has not agreed to going on yet
    grant: Grant | None = None  # for sensitive data, only in this session
    sensitive: bool = False  # the model knows something that only the grant has opened
    is_unsure: bool = False  # the last input had no confirmed effect, and nobody has looked since
    sent: int = 0  # messages in this answer; an order to send covers only so many
    is_unattended: bool = False  # a scheduled task, so nobody may be watching


@dataclass(frozen=True, slots=True)
class Decision:
    outcome: Literal["allow", "ask", "deny"]
    reason: str = ""
    grantable: bool = True  # approval may cover later calls of the tool within the task
    grant: str = ""  # tools with the same word here are approved together
    plugin: str = ""  # must be turned on by the user first
    hides: bool = False  # the call contains a secret and must not be saved
    needs_grant: bool = False  # a grant for the session would permit it
    is_sensitive: bool = False  # neither the call nor its result may be saved
    is_critical: bool = False  # deletes, sends or reveals something; a spoken "ja" is not enough
    is_blind: bool = False  # asks because the program in front is unknown
    sends: bool = False  # a message to others leaves the computer


class StepState(StrEnum):
    WAITING = "waiting"
    RUNNING = "running"
    OK = "ok"
    ERROR = "error"
    DENIED = "denied"
    UNKNOWN = "unknown"  # interrupted by a crash
    INTERRUPTED = "interrupted"  # the user used mouse or keyboard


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
    plugin: str = ""  # name of the plugin that has to be turned on
    needs_secret: bool = False  # the user has to enter something
    is_critical: bool = False
    is_blind: bool = False  # the program in front is unknown
    approval: str = ""  # stands for this one request; asking again gets a new one
    asked_at: float = 0  # on the clock of `time.monotonic`
    code: str = ""  # technical reason of a failure, see `ToolError`
    # Not saved either: the model only sees images while it answers this question.
    images: tuple[bytes, ...] = ()
    is_sensitive: bool = False  # what is saved leaves out the contents


@dataclass(frozen=True, slots=True)
class PluginState:
    """An area of the computer that the user opens or closes for the assistant."""

    id: str
    name: str
    hint: str
    is_on: bool
    rights: tuple[str, ...]  # that apply now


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
    title: str  # the one of the user, otherwise the first question
    last_active: datetime
    turns: int
    title_is_custom: bool = False
    pinned_at: datetime | None = None
    section_id: int | None = None
    project_id: int | None = None
    is_unread: bool = False
    is_archived: bool = False


GroupKind = Literal["section", "project"]


@dataclass(frozen=True, slots=True)
class Group:
    """What the user sorts conversations into."""

    id: int
    kind: GroupKind
    name: str


class SessionChange(TypedDict, total=False):
    """What is missing stays as it is."""

    title: str  # empty: the first question again
    is_pinned: bool
    is_unread: bool
    is_archived: bool
    section_id: int | None
    project_id: int | None
