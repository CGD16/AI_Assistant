import re
from collections.abc import Callable, Mapping
from typing import Any

from pydantic import ValidationError

from cgd.domain.errors import ToolError
from cgd.domain.models import Action, Origin, ToolCall, ToolOutput, ToolSchema
from cgd.tools.arguments import Arguments
from cgd.tools.files import (
    CopyFile,
    FileTools,
    ListDirectory,
    MovePath,
    ReadFile,
    SearchFiles,
    WriteFile,
)
from cgd.tools.web import FetchUrl, WebSearch, WebTools

TOOLS: Mapping[str, type[Arguments]] = {
    re.sub(r"(?<=[a-z])(?=[A-Z])", "_", kind.__name__).lower(): kind
    for kind in (
        ListDirectory,
        ReadFile,
        SearchFiles,
        WriteFile,
        CopyFile,
        MovePath,
        WebSearch,
        FetchUrl,
    )  # fmt: skip
}


class ToolRegistry:
    """Implements the `Toolbox` port with the file and web tools."""

    def __init__(self, files: FileTools, web: WebTools):
        self._files = files
        self._web = web
        # The order is fixed: the tool list is part of the cached beginning of every prompt.
        self._schemas = tuple(
            ToolSchema(name, kind.__doc__ or "", _parameters(kind)) for name, kind in TOOLS.items()
        )

    @property
    def schemas(self) -> tuple[ToolSchema, ...]:
        return self._schemas

    def prepare(self, call: ToolCall) -> Action:
        arguments = self._arguments(call)
        if isinstance(arguments, WebSearch | FetchUrl):
            return self._web.prepare(call, arguments)
        with _os_errors():
            return self._files.prepare(call, arguments)

    def execute(self, action: Action, save_undo: Callable[[str], None]) -> ToolOutput:
        arguments = self._arguments(action.call)
        if isinstance(arguments, WebSearch | FetchUrl):
            return self._web.execute(action, arguments)
        with _os_errors():
            text = self._files.execute(action, arguments, save_undo)
        return ToolOutput(text, Origin.NONE if action.writes else Origin.PRIVATE)

    def undo(self, data: str) -> str:
        with _os_errors():
            return self._files.undo(data)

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
        for name, value in schema["properties"].items()
    }
    return {
        "type": "object",
        "properties": properties,
        "required": schema.get("required", []),
    }
