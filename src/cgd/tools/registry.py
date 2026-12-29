import re
from collections.abc import Callable, Mapping
from dataclasses import replace
from inspect import cleandoc
from typing import Any

from pydantic import ValidationError

from cgd.domain.errors import ToolError
from cgd.domain.models import Action, ToolCall, ToolOutput, ToolSchema
from cgd.policy.secrets import REMOVED, without_keys
from cgd.tools.arguments import Arguments
from cgd.tools.control import STEPS, ControlTools
from cgd.tools.desktop import DesktopTools, OpenApp, OpenFile, OpenUrl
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
from cgd.tools.memory import UNDO, Forget, MemoryTools, Remember
from cgd.tools.sandbox import RunCode, Sandbox
from cgd.tools.system import RunCommand, SystemStatus, SystemTools
from cgd.tools.web import FetchUrl, WebSearch, WebTools

TOOLS: Mapping[str, type[Arguments]] = {
    re.sub(r"(?<=[a-z])(?=[A-Z])", "_", kind.__name__).lower(): kind
    for kind in (
        ListDirectory,
        ReadFile,
        SearchFiles,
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
        OpenFile,
        OpenUrl,
        Remember,
        Forget,
        *STEPS,
    )
}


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
    ):
        self._files = files
        self._web = web
        self._sandbox = sandbox
        self._desktop = desktop
        self._memory = memory
        self._system = system
        self._control = control
        # The order is fixed: the tool list is part of the cached beginning of every prompt.
        self._schemas = tuple(
            ToolSchema(name, cleandoc(kind.__doc__ or ""), _parameters(kind))
            for name, kind in TOOLS.items()
        )

    @property
    def schemas(self) -> tuple[ToolSchema, ...]:
        return self._schemas

    def prepare(self, call: ToolCall) -> Action:
        arguments = self._arguments(call)
        if isinstance(arguments, WebSearch | FetchUrl):
            return self._web.prepare(call, arguments)
        if isinstance(arguments, Remember | Forget):
            return self._memory.prepare(call, arguments)
        if isinstance(arguments, STEPS):
            return self._control.prepare(call, arguments)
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
                    return self._system.prepare(call, arguments)
                case OpenApp() | OpenFile() | OpenUrl():
                    return self._desktop.prepare(call, arguments)
                case _:
                    return self._files.prepare(call, arguments)

    def execute(
        self, action: Action, save_undo: Callable[[str], None], cancelled: Callable[[], bool]
    ) -> ToolOutput:
        output = self._execute(action, save_undo, cancelled)
        if action.call.name == "open_app":
            name = action.title.partition(": ")[2]
            output = replace(output, text=f"{output.text} {self._control.opened(name)}")
        # Files and programs may contain keys, which the model must neither see nor pass on.
        return replace(output, text=without_keys(output.text))

    def _execute(
        self, action: Action, save_undo: Callable[[str], None], cancelled: Callable[[], bool]
    ) -> ToolOutput:
        arguments = self._arguments(action.call)
        if isinstance(arguments, STEPS):
            return self._control.execute(action, arguments, cancelled)
        if isinstance(arguments, WebSearch | FetchUrl):
            return self._web.execute(action, arguments)
        if isinstance(arguments, Remember | Forget):
            return self._memory.execute(action, arguments, save_undo)
        with _os_errors():
            match arguments:
                case RunCode():
                    return self._sandbox.execute(action, arguments, save_undo, cancelled)
                case RunCommand() | SystemStatus():
                    return self._system.execute(action, cancelled)
                case OpenApp() | OpenFile() | OpenUrl():
                    return ToolOutput(self._desktop.execute(action, arguments))
                case _:
                    return self._files.execute(action, arguments, save_undo)

    def undo(self, data: str) -> str:
        if data.startswith(UNDO):
            return self._memory.undo(data)
        with _os_errors():
            return self._files.undo(data)

    def forget(self, data: str) -> None:
        if data.startswith(UNDO):
            return  # nothing was kept, and what is remembered outlives the conversation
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
            raise ToolError(f"Ungültige Angaben: {problems}") from e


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
