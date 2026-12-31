"""Starts installed desktop applications. They run outside the sandbox, like a click on the icon."""

import os
import re
import shutil
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field

from cgd.domain.errors import ToolError
from cgd.domain.grants import Grant
from cgd.domain.models import Action, Risk, ToolCall
from cgd.domain.web_apps import WebApp, named, web_app
from cgd.policy.files import FileScope, display, resolve
from cgd.tools.arguments import Arguments

GIO = "/usr/bin/gio"
START_SECONDS = 10
NOT_INSTALLED = "NOT_INSTALLED"
# Opened in an editor, because the default application might run them.
SOURCE = frozenset(
    {
        ".py", ".sh", ".bash", ".pl", ".rb", ".js", ".mjs", ".ts", ".jsx", ".tsx", ".css", ".c",
        ".h", ".cpp", ".hpp", ".cs", ".java", ".kt", ".go", ".rs", ".php", ".lua", ".r", ".sql",
        ".swift", ".json", ".yaml", ".yml", ".toml", ".xml", ".ini", ".bat", ".ps1", ".ipynb",
    }
)  # fmt: skip
PAGES = frozenset({".html", ".htm", ".xhtml", ".svg"})  # may contain scripts
# Neither can be shown in an editor, nor may they be started.
PROGRAMS = frozenset(
    {
        ".desktop", ".jar", ".exe", ".msi", ".run", ".bin", ".appimage", ".rpm", ".deb",
        ".flatpakref", ".flatpakrepo", ".flatpak", ".url", ".webloc",
    }
)  # fmt: skip
# The first one that is installed is used for source code.
EDITORS = (
    "code", "codium", "com.vscodium.codium", "org.kde.kate", "org.gnome.TextEditor",
    "org.gnome.gedit", "org.kde.kwrite", "org.xfce.mousepad",
)  # fmt: skip
# What people say instead of the name of an application, and its category.
KINDS = {
    "browser": "WebBrowser", "webbrowser": "WebBrowser", "internetbrowser": "WebBrowser",
    "internet": "WebBrowser", "editor": "TextEditor", "code-editor": "TextEditor",
    "dateimanager": "FileManager", "datei-explorer": "FileManager", "explorer": "FileManager",
    "dateiexplorer": "FileManager", "file manager": "FileManager", "terminal": "TerminalEmulator",
    "konsole": "TerminalEmulator",
    "software-center": "PackageManager", "softwarecenter": "PackageManager",
    "app store": "PackageManager", "app-store": "PackageManager", "store": "PackageManager",
}  # fmt: skip

# Which plugin an application belongs to, by its category. The first one that fits counts.
PLUGINS = (
    ("TerminalEmulator", "terminal"), ("WebBrowser", "browser"), ("Email", "mail"),
    ("Calendar", "calendar"), ("FileManager", "files"), ("TextEditor", "editor"), ("IDE", "editor"),
)  # fmt: skip


# These start other programs, so they say nothing about which one it is.
GENERIC = frozenset({"", "env", "sh", "bash", "python", "python3", "flatpak", "gjs", "java"})
SHARED = tuple(map(Path, ("/bin", "/usr/bin", "/usr/local/bin", "/usr/sbin", "/usr/libexec")))
STORES = re.compile(r"\b(?:gnome-software|plasma-discover)\b|\bappstream:|org\.gnome\.Software")


class OpenApp(Arguments):
    """Open an installed desktop application by its name, for example Firefox.

    If it is already open, its window is used again, with a new tab or document for the new task if
    the program has those and the present one is in use.
    This includes system applications such as settings, calculator, calendar or terminal. Also
    accepts "Browser", "Editor" and "Dateimanager" for the usual application of that kind.
    What is not installed opens as a web application in the browser if it is a known one, such as
    Notion, Gmail or Spotify.
    """

    name: Annotated[str, Field(min_length=1, max_length=100)]
    new: Annotated[
        Literal["auto", "current", "tab", "window"],
        Field(
            description="auto: right for a new task. current: go on in the tab that is open, only "
            "if it belongs to this task. tab: one more empty tab. window: only if the user asks "
            "for a new window, wants to see two things side by side, or has to keep them apart"
        ),
    ] = "auto"


class OpenFile(Arguments):
    """Show a file or folder on the user's screen, in a suitable application.

    Source code opens in the code editor, web pages in the browser, everything else in its
    default application.
    """

    path: Annotated[str, Field(min_length=1, max_length=4096)]
    app: Annotated[
        str, Field(max_length=100, description="Only if the user wants a certain application")
    ] = ""


class OpenUrl(Arguments):
    """Show a web page to the user in their browser. To read a page yourself, use fetch_url."""

    url: Annotated[str, Field(min_length=1, max_length=2000)]
    service: Annotated[
        str,
        Field(
            max_length=100,
            description="Name of the web application, if the page is one. Then it is also checked "
            "whether it is open already, and whether it has loaded",
        ),
    ] = ""

    def web_app(self) -> WebApp | None:
        return web_app(self.service.strip(), self.url) if self.service.strip() else None


@dataclass(frozen=True, slots=True)
class App:
    file: Path
    name: str
    names: frozenset[str]
    kinds: frozenset[str]
    command: str  # name of the program file
    titles: frozenset[str] = frozenset()  # without what it only says about its kind
    program: str = ""  # as the entry starts it, maybe with the whole path
    is_hidden: bool = False  # not in the menu
    is_single: bool = False  # starting it again shows the window that is open

    @property
    def id(self) -> str:
        return self.file.stem

    @property
    def plugin(self) -> str:
        return next((plugin for kind, plugin in PLUGINS if kind in self.kinds), "apps")

    @property
    def folder(self) -> Path | None:
        """Where its files are, unless many programs share that folder."""
        found = shutil.which(self.program) if self.program else None
        folder = Path(found).resolve().parent if found else None
        return None if folder in SHARED or self.command in GENERIC else folder


class DesktopTools:
    def __init__(self, scope: FileScope):
        self._scope = scope

    def opened(self, grant: Grant | None) -> "DesktopTools":
        return DesktopTools(self._scope.opened(grant))

    def prepare(self, call: ToolCall, arguments: OpenApp | OpenFile | OpenUrl) -> Action:
        if isinstance(arguments, OpenUrl):
            url = arguments.url if "://" in arguments.url else f"https://{arguments.url}"
            return Action(
                call, Risk.REVERSIBLE, f"Im Browser öffnen: {url}", url=url, app=Path("open")
            )
        if isinstance(arguments, OpenApp):
            app = find(arguments.name)
            title = f"Programm starten: {app.name}"
            return Action(call, Risk.REVERSIBLE, title, app=app.file, plugin=app.plugin)
        path = self._scope.locate(arguments.path)
        title = f"Öffnen: {display(path)}"
        # Says nothing about files that will be refused anyway.
        if self._scope.refusal(path):
            return Action(call, Risk.REVERSIBLE, title, reads=(path,), app=Path("open"))
        if not path.exists():
            raise ToolError(f"{display(path)} gibt es nicht.")
        app = _application(path, arguments.app)
        title += f" mit {app.name}" if app else ""
        return Action(
            call, Risk.REVERSIBLE, title, reads=(path,), app=app.file if app else Path("open"),
            is_active=path.suffix.lower() in PAGES and not (app and "TextEditor" in app.kinds),
            plugin=app.plugin if app else "files" if path.is_dir() else "apps",
        )  # fmt: skip

    def prepare_web_app(self, call: ToolCall, service: WebApp) -> Action:
        """Instead of an application that is not installed."""
        title = f"Web-App öffnen: {service.name} ({service.url.partition('://')[2]})"
        return Action(call, Risk.REVERSIBLE, title, url=service.url, app=Path("open"))

    def open_page(self, url: str, browser: App | None = None) -> str:
        """In the given browser, or in the usual one. An open one takes it as a new tab."""
        if browser:
            _gio("launch", str(browser.file), url)
        else:
            _gio("open", url)
        return f"{url} wurde im Browser geöffnet."

    def execute(self, action: Action, arguments: OpenApp | OpenFile | OpenUrl) -> str:
        if isinstance(arguments, OpenUrl):
            return self.open_page(action.url)
        if isinstance(arguments, OpenApp):
            _gio("launch", str(action.app))
            return f"{action.title.partition(': ')[2]} wurde gestartet."
        path = action.reads[0]
        if resolve(path) != path:
            raise ToolError(f"{display(path)} hat sich seit der Prüfung geändert.")
        if action.app == Path("open"):
            _gio("open", str(path))
            return f"{display(path)} wurde im Standardprogramm geöffnet."
        _gio("launch", str(action.app), str(path))
        return f"{display(path)} wurde mit {action.title.rpartition(' mit ')[2]} geöffnet."


def _application(path: Path, wanted: str) -> App | None:
    """The application to open a file with; None for the default one of the desktop."""
    suffix = path.suffix.lower()
    is_program = path.is_file() and os.access(path, os.X_OK) and suffix not in SOURCE | PAGES
    if suffix in PROGRAMS or is_program:
        raise ToolError(f"{display(path)} kann Code ausführen und wird nicht geöffnet.")
    app = find(wanted) if wanted else None
    if path.is_dir() or suffix not in SOURCE | PAGES:
        return app
    allowed = {"TextEditor", "WebBrowser"} if suffix in PAGES else {"TextEditor"}
    if app and not app.kinds & allowed:
        raise ToolError(f"{app.name} könnte {display(path)} ausführen statt anzeigen.")
    return app or _usual("WebBrowser" if suffix in PAGES else "TextEditor")


def _usual(kind: str) -> App:
    if kind == "WebBrowser":
        default = _default_browser()
        # The user's own choice counts, even if it does not appear in the menu.
        if app := next((a for a in installed(default) if a.file.stem == default), None):
            return _in_menu(app)
    apps = [a for a in installed() if kind in a.kinds]
    if not apps:
        raise ToolError("Dafür ist kein passendes Programm installiert.")
    return next((a for name in EDITORS for a in apps if a.file.stem == name), apps[0])


def usual_browser() -> App | None:
    """The one in which web pages open."""
    try:
        return _usual("WebBrowser")
    except ToolError:
        return None


def _in_menu(app: App) -> App:
    """Browsers add a hidden entry for themselves. It is the same program under another name."""
    if not app.is_hidden or not (folder := app.folder):
        return app
    return next((a for a in installed() if a.folder == folder), app)


def is_store(action: Action) -> bool:
    """Whether an action would show a software center. Closing one is always possible."""
    if wanted := action.control:
        aims = any(action.call.arguments.get(key) for key in ("app", "name", "window"))
        if wanted.kind in ("close", "list", "arrange") or (wanted.kind == "look" and not aims):
            return False
        return any(wanted.app == a.name for a in installed() if "PackageManager" in a.kinds)
    if action.app is None and not action.command:
        return False
    if STORES.search(f"{action.command} {action.url}"):
        return True
    return any(action.app == a.file for a in installed() if "PackageManager" in a.kinds)


def _default_browser() -> str:
    command = ["xdg-settings", "get", "default-web-browser"]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.strip().removesuffix(".desktop")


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


def start(app: App) -> None:
    _gio("launch", str(app.file))


def missing_web_app(wanted: str) -> WebApp | None:
    """The web application that is meant, if no installed one has this name."""
    if (service := named(wanted)) is None:
        return None
    try:
        find(wanted)
    except ToolError as e:
        return service if e.code == NOT_INSTALLED else None
    return None


def find(wanted: str) -> App:
    apps = list(installed())
    service = named(wanted)
    text = wanted.strip().casefold()
    if text in KINDS and any(KINDS[text] in a.kinds for a in apps):
        return _usual(KINDS[text])
    hits = (
        [a for a in apps if text in a.titles]
        or [a for a in apps if text in a.names]
        or [a for a in apps if service and not service.names.isdisjoint(a.titles)]
        or [a for a in apps if any(_has_word(name, text) for name in a.names)]
        # "Teams" in the middle of a word means nothing if there is a web application.
        or [a for a in apps if not service and any(text in name for name in a.names)]
    )
    if len({a.name for a in hits}) == 1:
        return hits[0]
    names = ", ".join(sorted({a.name for a in hits or apps}, key=str.casefold)[:80])
    if hits:
        raise ToolError(f"„{wanted}“ ist nicht eindeutig: {names}")
    if service:
        raise ToolError(
            f"{service.name} ist nicht als Programm installiert, sondern eine Webanwendung. "
            "open_app holt sie im Browser nach vorn oder öffnet sie dort.",
            NOT_INSTALLED,
        )
    raise ToolError(f"„{wanted}“ ist nicht installiert. Installiert sind: {names}", NOT_INSTALLED)


def _has_word(name: str, text: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(text)}(?!\w)", name) is not None


def installed(hidden: str = "") -> Iterator[App]:
    """Everything in the menu, and also the application with the file name `hidden`."""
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
            if entry.get("Type") != "Application" or not entry.get("Exec"):
                continue
            is_hidden = entry.get("NoDisplay") == "true"
            if "true" in (entry.get("Hidden"), entry.get("Terminal")):
                continue
            if is_hidden and file.stem != hidden:
                continue
            keys = ("Name[de]", "Name", "GenericName[de]", "GenericName")
            names = [entry[k] for k in keys if entry.get(k)]
            if names:
                own = {n.casefold() for n in names} | {file.stem.rpartition(".")[2].casefold()}
                kinds = frozenset(entry.get("Categories", "").split(";"))
                program = entry["Exec"].split()[0].strip('"')
                titles = frozenset(entry[k].casefold() for k in keys[:2] if entry.get(k))
                single = (entry.get("SingleMainWindow"), entry.get("X-GNOME-SingleWindow"))
                yield App(
                    file, names[0], frozenset(own), kinds, Path(program).name, titles, program,
                    is_hidden, "true" in single,
                )  # fmt: skip


def identify(name: str, process: int) -> App | None:
    """The application that a window belongs to."""
    wanted = _started_as(process)
    if app := next((a for a in installed(wanted) if wanted and a.id == wanted), None):
        return _in_menu(app)
    text = name.casefold()
    if not text:
        return None
    return next((a for a in installed() if text in {*a.names, a.id.casefold(), a.command}), None)


def _started_as(process: int) -> str:
    """GNOME puts every application it starts into a group that carries its name."""
    if not process:
        return ""
    try:
        group = Path(f"/proc/{process}/cgroup").read_text()
    except OSError:
        return ""
    return application_of(group.strip().rpartition("/")[2])


def application_of(unit: str) -> str:
    """From "app-gnome-org.gnome.Calculator-1234.scope" to "org.gnome.Calculator"."""
    pattern = r"(?:app-(?:(?:gnome|flatpak)-)?|dbus-:[\d.]+-)(.+?)[-@][\w\\]+\.(?:scope|service)"
    match = re.fullmatch(pattern, unit)
    if match is None:
        return ""
    return re.sub(r"\\x([0-9a-f]{2})", lambda m: chr(int(m[1], 16)), match[1])


def _entry(file: Path) -> dict[str, str]:
    try:
        text = file.read_text("utf-8", errors="replace")
    except OSError:
        return {}
    main = text.partition("[Desktop Entry]")[2].partition("\n[")[0]
    pairs = (line.partition("=") for line in main.splitlines() if not line.startswith("#"))
    return {key.strip(): value.strip() for key, equals, value in pairs if equals}
