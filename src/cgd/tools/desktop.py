"""Starts installed desktop applications. They run outside the sandbox, like a click on the icon."""

import os
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from pydantic import Field

from cgd.domain.errors import ToolError
from cgd.domain.models import Action, Risk, ToolCall
from cgd.policy.files import FileScope, display, resolve
from cgd.tools.arguments import Arguments

GIO = "/usr/bin/gio"
START_SECONDS = 10
# Opening these could run them instead of showing them.
PROGRAMS = frozenset(
    {
        ".desktop", ".sh", ".bash", ".py", ".pl", ".rb", ".js", ".jar", ".exe", ".msi", ".bat",
        ".run", ".bin", ".appimage", ".rpm", ".deb", ".flatpakref", ".flatpakrepo", ".flatpak",
        ".html", ".htm", ".xhtml", ".svg", ".url", ".webloc",
    }
)  # fmt: skip


class OpenApp(Arguments):
    """Start an installed desktop application by its name, for example Firefox.

    This includes system applications such as settings, calculator, calendar or terminal.
    """

    name: Annotated[str, Field(min_length=1, max_length=100)]


class OpenFile(Arguments):
    """Open a file or folder on the user's screen, in the default application or file manager."""

    path: Annotated[str, Field(min_length=1, max_length=4096)]


@dataclass(frozen=True, slots=True)
class _App:
    file: Path
    name: str
    names: frozenset[str]


class DesktopTools:
    def __init__(self, scope: FileScope):
        self._scope = scope

    def prepare(self, call: ToolCall, arguments: OpenApp | OpenFile) -> Action:
        if isinstance(arguments, OpenApp):
            app = _find(arguments.name)
            return Action(call, Risk.REVERSIBLE, f"Programm starten: {app.name}", app=app.file)
        path = resolve(self._scope.write_dir / Path(arguments.path).expanduser())
        # Says nothing about files that will be refused anyway.
        if self._scope.refusal(path) is None:
            if not path.exists():
                raise ToolError(f"{display(path)} gibt es nicht.")
            is_program = path.is_file() and os.access(path, os.X_OK)
            if path.suffix.lower() in PROGRAMS or is_program:
                raise ToolError(f"{display(path)} kann Code ausführen und wird nicht geöffnet.")
        title = f"Öffnen: {display(path)}"
        return Action(call, Risk.REVERSIBLE, title, reads=(path,), app=Path("open"))

    def execute(self, action: Action, arguments: OpenApp | OpenFile) -> str:
        if isinstance(arguments, OpenApp):
            _gio("launch", str(action.app))
            return f"{action.title.partition(': ')[2]} wurde gestartet."
        path = action.reads[0]
        if resolve(path) != path:
            raise ToolError(f"{display(path)} hat sich seit der Prüfung geändert.")
        _gio("open", str(path))
        return f"{display(path)} wurde im Standardprogramm geöffnet."


def _gio(*arguments: str) -> None:
    try:
        # A session of its own, so that stopping CGD does not close the application.
        process = subprocess.Popen(
            [GIO, *arguments],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            cwd=Path.home(),
        )
        code = process.wait(START_SECONDS)
    except FileNotFoundError as e:
        raise ToolError(f"{GIO} fehlt, deshalb lassen sich keine Programme starten.") from e
    except subprocess.TimeoutExpired:
        return  # still starting
    if code:
        raise ToolError("Das Programm ließ sich nicht starten.")


def _find(wanted: str) -> _App:
    apps = list(_installed())
    text = wanted.strip().casefold()
    hits = [a for a in apps if text in a.names] or [
        a for a in apps if any(text in name for name in a.names)
    ]
    if len({a.name for a in hits}) == 1:
        return hits[0]
    names = ", ".join(sorted({a.name for a in hits or apps}, key=str.casefold)[:80])
    if hits:
        raise ToolError(f"„{wanted}“ ist nicht eindeutig: {names}")
    raise ToolError(f"„{wanted}“ ist nicht installiert. Installiert sind: {names}")


def _installed() -> Iterator[_App]:
    home = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share"
    system = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    seen: set[str] = set()
    for base in (str(home), *system.split(":")):
        folder = Path(base) / "applications"
        for file in sorted(folder.rglob("*.desktop")):
            key = str(file.relative_to(folder))
            if key in seen:
                continue  # an earlier directory overrides later ones
            seen.add(key)
            entry = _entry(file)
            if entry.get("Type") != "Application" or "Exec" not in entry:
                continue
            if "true" in (entry.get("NoDisplay"), entry.get("Hidden"), entry.get("Terminal")):
                continue
            keys = ("Name[de]", "Name", "GenericName[de]", "GenericName")
            names = [entry[k] for k in keys if entry.get(k)]
            if names:
                own = {n.casefold() for n in names} | {file.stem.rpartition(".")[2].casefold()}
                yield _App(file, names[0], frozenset(own))


def _entry(file: Path) -> dict[str, str]:
    try:
        text = file.read_text("utf-8", errors="replace")
    except OSError:
        return {}
    main = text.partition("[Desktop Entry]")[2].partition("\n[")[0]
    pairs = (line.partition("=") for line in main.splitlines() if not line.startswith("#"))
    return {key.strip(): value.strip() for key, equals, value in pairs if equals}
