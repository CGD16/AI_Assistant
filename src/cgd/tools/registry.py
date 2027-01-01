import re
from collections.abc import Callable, Mapping
from dataclasses import replace
from inspect import cleandoc
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from cgd.domain.errors import ToolError
from cgd.domain.grants import Grant
from cgd.domain.models import Action, Control, ToolCall, ToolOutput, ToolSchema
from cgd.domain.web_apps import WebApp, named
from cgd.policy import vault
from cgd.policy.control import refusal
from cgd.policy.files import is_secret
from cgd.policy.secrets import REMOVED, without_keys, without_secrets
from cgd.tools.arguments import Arguments
from cgd.tools.control import STEPS, ControlTools, not_entered
from cgd.tools.desktop import (
    NOT_INSTALLED,
    DesktopTools,
    OpenApp,
    OpenFile,
    OpenUrl,
    is_store,
    missing_web_app,
)
from cgd.tools.files import (
    CopyFile,
    CreateFolder,
    DeletePaths,
    EditFile,
    FileTools,
    ListDirectory,
    MovePath,
    ReadFile,
    SearchFiles,
    WriteFile,
)
from cgd.tools.launching import OpenApps
from cgd.tools.memory import UNDO, Forget, MemoryTools, Remember
from cgd.tools.recall import RecallTools, SearchConversations, SearchDocuments
from cgd.tools.sandbox import RunCode, Sandbox
from cgd.tools.schedule import UNDO as UNDO_SCHEDULE
from cgd.tools.schedule import ListScheduled, Schedule, ScheduleTools, Unschedule
from cgd.tools.system import RunCommand, SystemStatus, SystemTools
from cgd.tools.web import FetchUrl, WebSearch, WebTools

TOOLS: Mapping[str, type[Arguments]] = {
    re.sub(r"(?<=[a-z])(?=[A-Z])", "_", kind.__name__).lower(): kind
    for kind in (
        ListDirectory,
        ReadFile,
        SearchFiles,
        SearchDocuments,
        SearchConversations,
        WriteFile,
        EditFile,
        CreateFolder,
        CopyFile,
        MovePath,
        DeletePaths,
        WebSearch,
        FetchUrl,
        RunCode,
        RunCommand,
        SystemStatus,
        OpenApp,
        OpenApps,
        OpenFile,
        OpenUrl,
        Remember,
        Forget,
        Schedule,
        ListScheduled,
        Unschedule,
        *STEPS,
    )
}


ON_THE_WEB = (
    "Wahrscheinlich ist ein Ordner oder eine Webanwendung gemeint. Suche erst mit search_files "
    "nach dem Namen, falls es ein Ordner sein kann. Sonst finde mit web_search die offizielle "
    "Seite, nimm den naheliegendsten Treffer und öffne ihn mit open_url, mit dem Namen als "
    "service. Sag dem Nutzer kurz, was du geöffnet hast. Das Software-Center bleibt zu."
)


class ToolRegistry:
    """Implements the `Toolbox` port by passing each call to the tools it belongs to."""

    def __init__(
        self,
        files: FileTools,
        web: WebTools,
        sandbox: Sandbox,
        desktop: DesktopTools,
        memory: MemoryTools,
        system: SystemTools,
        control: ControlTools,
        recall: RecallTools,
        schedule: ScheduleTools,
    ):
        self._files = files
        self._web = web
        self._sandbox = sandbox
        self._desktop = desktop
        self._memory = memory
        self._system = system
        self._control = control
        self._recall = recall
        self._schedule = schedule
        # The order is fixed: the tool list is part of the cached beginning of every prompt.
        self._schemas = tuple(
            ToolSchema(name, cleandoc(kind.__doc__ or ""), _parameters(kind))
            for name, kind in TOOLS.items()
        )

    @property
    def schemas(self) -> tuple[ToolSchema, ...]:
        return self._schemas

    def prepare(self, call: ToolCall, grant: Grant | None = None) -> Action:
        action = self._prepare(call, grant)
        action = replace(action, grant=grant, is_store=is_store(action))
        if grant is None or grant.project is None:
            return action
        scope = self._files.scope.opened(grant)
        if any(map(scope.is_masked, (*action.reads, *action.writes))):
            texts = ("content", "old_text", "new_text")
            safe = {k: vault.mask(v) if k in texts else v for k, v in call.arguments.items()}
            action = replace(action, is_masked=True, shown=ToolCall(call.name, safe))
            if action.detail:
                action = replace(action, detail=vault.mask(action.detail))
        # A normal file may contain such a value as well.
        return replace(action, detail=vault.conceal(action.detail, self._secrets(grant)))

    def project(self, text: str) -> Path:
        with _os_errors():
            return self._files.scope.project(text)

    def _secrets(self, grant: Grant | None) -> dict[str, str]:
        return self._files.opened(grant).secrets() if grant and grant.project else {}

    def _prepare(self, call: ToolCall, grant: Grant | None) -> Action:
        arguments = self._arguments(call)
        if isinstance(arguments, WebSearch | FetchUrl):
            return self._web.prepare(call, arguments)
        if isinstance(arguments, Remember | Forget):
            return self._memory.prepare(call, arguments)
        if isinstance(arguments, Schedule | ListScheduled | Unschedule):
            return self._schedule.prepare(call, arguments)
        if isinstance(arguments, SearchConversations | SearchDocuments):
            return self._recall.prepare(call, arguments)
        if isinstance(arguments, STEPS):
            return self._control.prepare(call, arguments)
        if isinstance(arguments, OpenApps):
            return self._control.prepare_launch(call, arguments)
        if isinstance(arguments, WriteFile | EditFile) and REMOVED in str(call.arguments):
            raise ToolError(
                f"Der Text enthält „{REMOVED}“. Das würde echte Zugangsdaten in der Datei "
                "überschreiben. Ändere nur andere Stellen, mit edit_file."
            )
        with _os_errors():
            match arguments:
                case RunCode():
                    return self._sandbox.prepare(call, arguments)
                case RunCommand() | SystemStatus():
                    return self._system.opened(grant).prepare(call, arguments)
                case OpenApp():
                    return self._prepare_opening(call, arguments, grant)
                case OpenFile() | OpenUrl():
                    return self._desktop.opened(grant).prepare(call, arguments)
                case _:
                    return self._files.opened(grant).prepare(call, arguments)

    def _prepare_opening(self, call: ToolCall, arguments: OpenApp, grant: Grant | None) -> Action:
        """What is installed comes first, then the web, and never the software center."""
        desktop = self._desktop.opened(grant)
        if service := missing_web_app(arguments.name):
            return desktop.prepare_web_app(call, service)
        try:
            if self._control.can_open(arguments):
                return self._control.prepare(call, arguments)
            return desktop.prepare(call, arguments)
        except ToolError as e:
            name = arguments.name
            # Vaults and banks are not looked for on the internet.
            if e.code != NOT_INSTALLED or refusal(Control("switch", name, name)):
                raise
            raise ToolError(f"{e}. {ON_THE_WEB}", e.code) from e

    def execute(
        self, action: Action, save_undo: Callable[[str], None], cancelled: Callable[[], bool]
    ) -> ToolOutput:
        # Also from before: a program may replace a key and print the old one.
        before = self._secrets(action.grant)
        try:
            output = self._execute(action, save_undo, cancelled)
        except ToolError as e:
            if not before:
                raise
            raise type(e)(vault.conceal(str(e), before), e.code, e.cause) from e
        if action.grant and action.grant.project:
            text = vault.conceal(output.text, before | self._secrets(action.grant))
            output = replace(output, text=text, concealed=vault.names(text))
        # Files and programs may contain keys, which the model must neither see nor pass on.
        if not _shows_secrets(action):
            return replace(output, text=without_keys(output.text))
        is_sensitive = output.is_sensitive or _is_sensitive(action, output.text)
        return replace(output, is_sensitive=is_sensitive)

    def _execute(
        self, action: Action, save_undo: Callable[[str], None], cancelled: Callable[[], bool]
    ) -> ToolOutput:
        arguments = self._arguments(action.call)
        if isinstance(arguments, STEPS) or (isinstance(arguments, OpenApp) and action.control):
            return self._control.execute(action, arguments, cancelled)
        if isinstance(arguments, OpenApps):
            return self._control.launch(action, arguments, self._desktop.open_page, cancelled)
        if isinstance(arguments, WebSearch | FetchUrl):
            return self._web.execute(action, arguments)
        if isinstance(arguments, Remember | Forget):
            return self._memory.execute(action, arguments, save_undo)
        if isinstance(arguments, Schedule | ListScheduled | Unschedule):
            return self._schedule.execute(arguments, save_undo)
        if isinstance(arguments, SearchConversations | SearchDocuments):
            return self._recall.execute(action, arguments)
        with _os_errors():
            match arguments:
                case RunCode():
                    return self._sandbox.execute(action, arguments, save_undo, cancelled)
                case RunCommand() | SystemStatus():
                    return self._system.opened(action.grant).execute(action, cancelled)
                case OpenApp() | OpenUrl() if action.url and (service := _web_app(arguments)):
                    return self._control.show_web_app(
                        action, service, self._desktop.open_page, cancelled
                    )
                case OpenUrl():
                    return ToolOutput(
                        self._control.show_page(
                            action, lambda: self._desktop.execute(action, arguments), cancelled
                        )
                    )
                case OpenApp():
                    text = self._desktop.execute(action, arguments)
                    name = action.title.partition(": ")[2]
                    return ToolOutput(f"{text} {not_entered(name)}")
                case OpenFile():
                    return ToolOutput(self._desktop.execute(action, arguments))
                case _:
                    return self._files.opened(action.grant).execute(action, arguments, save_undo)

    def undo(self, data: str, grant: Grant | None = None) -> str:
        if data.startswith(UNDO):
            return self._memory.undo(data)
        if data.startswith(UNDO_SCHEDULE):
            return self._schedule.undo(data)
        with _os_errors():
            return self._files.opened(grant).undo(data)

    def forget(self, data: str) -> None:
        if data.startswith((UNDO, UNDO_SCHEDULE)):
            return  # nothing was kept, and what was changed outlives the conversation
        with _os_errors():
            self._files.forget(data)

    def _arguments(self, call: ToolCall) -> Arguments:
        kind = TOOLS.get(call.name)
        if kind is None:
            raise ToolError(f"Es gibt kein Werkzeug {call.name}. Verfügbar: {', '.join(TOOLS)}")
        try:
            return kind.model_validate(dict(call.arguments))
        except ValidationError as e:
            problems = "; ".join(
                f"{'.'.join(map(str, p['loc'])) or 'Eingabe'}: {p['msg']}" for p in e.errors()
            )
            raise ToolError(f"Ungültige Angaben: {problems}", "INVALID_ARGUMENTS") from e


def _web_app(arguments: OpenApp | OpenUrl) -> WebApp | None:
    return arguments.web_app() if isinstance(arguments, OpenUrl) else named(arguments.name)


def _shows_secrets(action: Action) -> bool:
    """Whether the user has opened what this result may contain. Never for programs that run."""
    if (grant := action.grant) is None:
        return False
    if action.control:
        return grant.on_screen is not None
    if action.call.name not in ("read_file", "search_files", "write_file", "edit_file"):
        return False
    return grant.logins and all(grant.covers(p.name) for p in (*action.reads, *action.writes))


def _is_sensitive(action: Action, text: str) -> bool:
    if any(map(is_secret, action.reads)) or without_secrets(text) != text:
        return True
    hits = text.splitlines() if action.call.name == "search_files" else []
    return any(is_secret(Path(hit.partition(":")[0])) for hit in hits)


class _os_errors:  # noqa: N801
    def __enter__(self) -> None: ...

    def __exit__(self, _: object, error: BaseException | None, __: object) -> None:
        if isinstance(error, OSError):
            raise ToolError(f"Dateifehler: {error.strerror or error}") from error


def _parameters(kind: type[Arguments]) -> dict[str, Any]:
    schema = kind.model_json_schema()
    properties = {
        name: {k: v for k, v in value.items() if k != "title"}
        for name, value in schema.get("properties", {}).items()
    }
    return {
        "type": "object",
        "properties": properties,
        "required": schema.get("required", []),
    }
