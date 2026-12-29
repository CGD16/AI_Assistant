"""Operates programs like a person: looks at the screen, uses mouse and keyboard, closes them."""

import os
import re
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field

from cgd.domain.errors import Interrupted, ToolError
from cgd.domain.models import Action, Control, Origin, Risk, ToolCall, ToolOutput
from cgd.policy.control import refusal
from cgd.policy.plugins import CONTROL, Plugins
from cgd.policy.secrets import without_secrets
from cgd.tools.action_log import ActionLog
from cgd.tools.arguments import Arguments
from cgd.tools.desktop import App, application_of, find, identify
from cgd.tools.gnome import Steering
from cgd.tools.screen import View, has_changed, is_different, read

LEFT, RIGHT = 0x110, 0x111
VERTICAL = 0
SETTLE_SECONDS = 0.7  # until a program has reacted
CLOSE_SECONDS = 5
OWN = "CGD"
IDLE_SECONDS = 120  # afterwards, the remote control is ended
OWN_CLICK_SECONDS = 2.0  # so long, a click in the window of CGD could be its own

MODIFIERS = {"ctrl": 0xFFE3, "alt": 0xFFE9, "shift": 0xFFE1, "super": 0xFFEB}
KEYS = {
    "enter": 0xFF0D, "tab": 0xFF09, "escape": 0xFF1B, "backspace": 0xFF08, "delete": 0xFFFF,
    "space": 0x20, "left": 0xFF51, "up": 0xFF52, "right": 0xFF53, "down": 0xFF54,
    "home": 0xFF50, "end": 0xFF57, "pageup": 0xFF55, "pagedown": 0xFF56, "insert": 0xFF63,
    "plus": 0x2B, "minus": 0x2D, **{f"f{n}": 0xFFBD + n for n in range(1, 13)},
}  # fmt: skip
OTHER_NAMES = {
    "strg": "ctrl", "control": "ctrl", "umschalt": "shift", "win": "super", "meta": "super",
    "cmd": "super", "eingabe": "enter", "return": "enter", "esc": "escape", "entf": "delete",
    "del": "delete", "rücktaste": "backspace", "leertaste": "space", "pos1": "home",
    "ende": "end", "bildauf": "pageup", "bildab": "pagedown", "page_up": "pageup",
    "page_down": "pagedown", "pgup": "pageup", "pgdn": "pagedown", "links": "left",
    "rechts": "right", "hoch": "up", "runter": "down", "tabulator": "tab", "einfg": "insert",
}  # fmt: skip


class LookAtScreen(Arguments):
    """Look at the user's screen: a picture and every text on it, with number and position.

    Call this before you click. Clicks, keys and typing also show the screen afterwards.
    """


class Click(Arguments):
    """Click with the mouse on something you have seen on the screen.

    Give the number of a text from the list, or, for anything else, its position in the picture
    from 0 to 1000 (x from left to right, y from top to bottom).
    """

    number: Annotated[int | None, Field(ge=1)] = None
    x: Annotated[int | None, Field(ge=0, le=1000)] = None
    y: Annotated[int | None, Field(ge=0, le=1000)] = None
    target: Annotated[
        str, Field(max_length=100, description="With x and y: what is there, e.g. Button Senden")
    ] = ""
    button: Literal["left", "right"] = "left"
    double: bool = False


class Scroll(Arguments):
    """Scroll the page or list in the middle of the screen."""

    direction: Literal["down", "up"]
    steps: Annotated[int, Field(ge=1, le=30)] = 5


class PressKeys(Arguments):
    """Press a key or a shortcut in the active program, such as "ctrl+t", "ctrl+s", "enter".

    Useful: ctrl+t new tab, ctrl+l address bar, ctrl+s save, ctrl+c copy, ctrl+v paste, alt+tab
    switch window.
    """

    keys: Annotated[str, Field(min_length=1, max_length=40)]
    times: Annotated[int, Field(ge=1, le=20)] = 1


class TypeText(Arguments):
    """Type text where the cursor is. Never passwords, codes, card numbers or keys."""

    text: Annotated[str, Field(min_length=1, max_length=2000)]


class EnterPassword(Arguments):
    """Let the user fill in the password field that contains the cursor.

    The user types it into a field of CGD. You never see it. Never ask for it in the conversation.
    """


class SwitchToApp(Arguments):
    """Bring the window of an application to the front."""

    name: Annotated[str, Field(min_length=1, max_length=100)]


class CloseApp(Arguments):
    """Close an application normally, as with its close button. The user is asked first."""

    name: Annotated[str, Field(min_length=1, max_length=100)]


Steps = (
    LookAtScreen | Click | Scroll | PressKeys | TypeText | EnterPassword | SwitchToApp | CloseApp
)
STEPS = (
    LookAtScreen, Click, Scroll, PressKeys, TypeText, EnterPassword, SwitchToApp, CloseApp,
)  # fmt: skip


class ControlTools:
    def __init__(self, steering: Steering, plugins: Plugins, log: ActionLog, pause: float):
        self._steering = steering
        self._plugins = plugins
        self._log = log
        self._pause = pause
        self._view: View | None = None
        self._turn: int | None = None  # that has used mouse or keyboard last
        self._last_use = float("-inf")
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._own_focus = set[object]()
        plugins.on_change(self._plugin_changed)

    def _plugin_changed(self, plugin: str, is_on: bool) -> None:
        state = self._plugins.state(plugin)
        self._log.add(f"Plugin {'ein' if is_on else 'aus'}geschaltet", state.name, "vom Nutzer")
        if plugin == CONTROL and not is_on:
            self._view = None
            self._steering.forget()

    @property
    def could_be_own_click(self) -> bool:
        """Whether a click in CGD's own window might come from CGD instead of the user."""
        return time.monotonic() - self._last_use < OWN_CLICK_SECONDS

    def set_own_focus(self, window: object, has_focus: bool) -> None:
        """The windows of CGD say this themselves, because GNOME does not tell for each program."""
        (self._own_focus.add if has_focus else self._own_focus.discard)(window)

    def close(self) -> None:
        if self._timer:
            self._timer.cancel()
        self._steering.close()

    # Describing what a call will do

    def prepare(self, call: ToolCall, arguments: Steps) -> Action:
        match arguments:
            case CloseApp():
                app = find(arguments.name)
                if not is_running(app):
                    raise ToolError(f"{app.name} läuft gerade nicht.")
                needs_input = not _can_quit(app)
                wanted = Control("close", app.name, needs_input=needs_input)
                title = f"Programm schließen: {app.name}"
                return Action(call, Risk.DESTRUCTIVE, title, control=wanted, plugin=app.plugin)
            case SwitchToApp():
                app = find(arguments.name)
                wanted = Control("switch", app.name)
                title = f"Wechseln zu: {app.name}"
                return Action(call, Risk.REVERSIBLE, title, control=wanted, plugin=app.plugin)
            case _:
                return self._prepare_step(call, arguments)

    def _prepare_step(
        self,
        call: ToolCall,
        arguments: LookAtScreen | Click | Scroll | PressKeys | TypeText | EnterPassword,
    ) -> Action:
        kind, title, text, detail = self._describe(arguments)
        app, window, plugin, is_password = "", "", "", False
        if self._plugins.is_on(CONTROL):  # otherwise, not even the active window is looked at
            app, window, plugin, is_password = self._focus()
            if isinstance(arguments, EnterPassword) and not is_password:
                raise ToolError(
                    "Es ist kein Passwortfeld zu erkennen, in dem der Cursor steht. Bitte den "
                    "Nutzer, das Passwort selbst einzugeben."
                )
        if app:
            title += f" in {app}"
        wanted = Control(kind, app, window, text, is_password)
        risk = Risk.READ if kind == "look" else Risk.REVERSIBLE
        return Action(call, risk, title, detail, control=wanted, plugin=plugin)

    def _describe(self, arguments: Steps) -> tuple[Any, str, str, str]:
        match arguments:
            case Click():
                if not self._plugins.is_on(CONTROL):
                    return "click", "Mausklick", "", ""
                _, _, label = self._place(arguments)
                target = without_secrets(arguments.target)
                name = {"left": "Klick", "right": "Rechtsklick"}[arguments.button]
                name = "Doppelklick" if arguments.double else name
                return "click", f"{name} auf „{label or target}“", f"{label}\n{target}", ""
            case Scroll():
                way = {"down": "unten", "up": "oben"}[arguments.direction]
                return "scroll", f"Nach {way} scrollen", "", ""
            case PressKeys():
                keys = canonical(arguments.keys)
                times = f" ({arguments.times}-mal)" if arguments.times > 1 else ""
                return "keys", f"Tasten drücken: {shown(keys)}{times}", keys, ""
            case TypeText():
                size = f"{len(arguments.text)} Zeichen"
                return "text", f"Text tippen ({size})", arguments.text, arguments.text
            case EnterPassword():
                return "secret", "Passwort eintragen", "", ""
            case _:
                return "look", "Bildschirm ansehen", "", ""

    def _focus(self) -> tuple[str, str, str, bool]:
        """Program, title, plugin, and whether the cursor is in a password field."""
        if self._own_focus:
            return OWN, OWN, "", False
        found = self._steering.focus()
        if not found["app"]:
            return "", "", "", False
        app = identify(found["app"], found["pid"])
        name = app.name if app else found["app"]
        return name, found["title"], app.plugin if app else "apps", found["is_password"]

    def _place(self, arguments: Click) -> tuple[int, int, str]:
        """Position in the picture, and the text that is there."""
        if (view := self._view) is None:
            raise ToolError("Rufe zuerst look_at_screen auf, um zu sehen, wohin du klickst.")
        if arguments.number is not None:
            if arguments.number > len(view.items):
                raise ToolError(f"Es gibt nur {len(view.items)} Texte auf dem Bildschirm.")
            item = view.items[arguments.number - 1]
            return *item.centre, item.text
        if arguments.x is None or arguments.y is None:
            raise ToolError("Gib entweder number an oder x und y.")
        if not arguments.target.strip():
            raise ToolError("Gib mit target an, was sich an dieser Stelle befindet.")
        width, height = view.size
        x, y = arguments.x * (width - 1) // 1000, arguments.y * (height - 1) // 1000
        return x, y, view.label_at(x, y)

    # Carrying out

    def execute(
        self, action: Action, arguments: Steps, cancelled: Callable[[], bool]
    ) -> ToolOutput:
        assert action.control
        needed = [action.plugin] if action.plugin else []
        if action.control.needs_input:
            needed.append(CONTROL)

        def stops() -> bool:
            # The user may also turn a plugin off in the middle.
            return cancelled() or not all(map(self._plugins.is_on, needed))

        outcome = "fehlgeschlagen"
        try:
            with self._lock:
                output = self._carry_out(action, action.control, arguments, stops)
            outcome = "erledigt"
            return output
        except Interrupted:
            outcome = "durch Nutzer unterbrochen"
            raise
        except ToolError:
            outcome = "abgebrochen" if stops() else outcome
            raise
        finally:
            title = without_secrets(action.title)
            self._log.add(title, action.control.app or "unbekannt", outcome)

    def _carry_out(
        self, action: Action, wanted: Control, arguments: Steps, stops: Callable[[], bool]
    ) -> ToolOutput:
        if not wanted.needs_input:
            app = find(wanted.app)
            _quit(app)
            return ToolOutput(_closed(app))
        self._steering.start(stops)
        self._end_later()
        try:
            goes_on = action.turn_id == self._turn and not action.approved
            self._turn = action.turn_id

            def play(events: list[list[Any]], *, goes_on: bool = True) -> None:
                self._last_use = time.monotonic() + len(events)  # for as long as it lasts
                try:
                    self._steering.play(events, stops, quiet=self._pause, goes_on=goes_on)
                finally:
                    self._last_use = time.monotonic()

            match arguments:
                case LookAtScreen():
                    pass
                case SwitchToApp():
                    self._bring_up(find(wanted.app), play, goes_on)
                case CloseApp():
                    app = find(wanted.app)
                    self._bring_up(app, play, goes_on)
                    if self._focus()[0] != app.name:
                        raise ToolError(
                            f"CGD kann nicht sicher erkennen, ob {app.name} im Vordergrund ist, "
                            "und schließt deshalb nichts. Der Nutzer kann das Fenster selbst "
                            "schließen."
                        )
                    play(_pressed("alt+f4"))
                    return ToolOutput(_closed(app))
                case EnterPassword():
                    self._return(wanted, play)
                    if self._focus()[:2] != (wanted.app, wanted.window) or not self._focus()[3]:
                        raise ToolError("Das Passwortfeld ist nicht mehr im Vordergrund.")
                    play(_typed(action.secret))
                    return ToolOutput(
                        "Erledigt: Das Passwort steht jetzt im Feld, eingegeben vom Nutzer. "
                        "Abgeschickt wurde noch nichts."
                    )
                case _:
                    if action.approved:
                        goes_on = self._return(wanted, play)
                    self._same_place(wanted)
                    play(self._events(arguments), goes_on=goes_on)
            if not isinstance(arguments, LookAtScreen):
                _sleep(SETTLE_SECONDS, stops)
            return self._look(f"{action.title}: erledigt.")
        finally:
            self._end_later()

    def _return(self, wanted: Control, play: Callable[..., None]) -> bool:
        """After the user has clicked in the window of CGD, which is in front since then."""
        if self._focus()[0] == wanted.app and not self._own_focus:
            return False
        if app := identify(wanted.app, 0):
            self._bring_up(app, play, False)
            return True
        play([*_pressed("alt+tab"), ["wait", 600]], goes_on=False)
        if self._view and is_different(self._view, self._steering.frame()):
            raise ToolError("Nach der Freigabe ist etwas anderes zu sehen. Sieh erst neu hin.")
        return True

    def _same_place(self, wanted: Control) -> None:
        """What the user has permitted must not end up in another program or in a password field."""
        app, window, _, is_password = self._focus()
        if (app, window, is_password) != (wanted.app, wanted.window, wanted.is_password):
            raise ToolError("Inzwischen ist etwas anderes im Vordergrund. Sieh erst neu hin.")

    def _events(self, arguments: Steps) -> list[list[Any]]:
        match arguments:
            case Click():
                x, y, _ = self._place(arguments)
                assert self._view
                if has_changed(self._view, self._steering.frame(), x, y):
                    self._view = None
                    raise ToolError(
                        "An dieser Stelle ist inzwischen etwas anderes. Rufe look_at_screen auf."
                    )
                width, height = self._view.size
                button = {"left": LEFT, "right": RIGHT}[arguments.button]
                click = [["button", button, 1], ["wait", 40], ["button", button, 0]]
                again = [["wait", 60], *click] if arguments.double else []
                return [["move", x / width, y / height], ["wait", 80], *click, *again]
            case Scroll():
                step = 1 if arguments.direction == "down" else -1
                return [["move", 0.5, 0.5], *([["scroll", VERTICAL, step]] * arguments.steps)]
            case PressKeys():
                keys = _pressed(canonical(arguments.keys))
                return [event for _ in range(arguments.times) for event in (*keys, ["wait", 40])]
            case TypeText():
                return _typed(arguments.text)
            case _:
                return []

    def _bring_up(self, app: App, play: Callable[..., None], goes_on: bool) -> None:
        """Through the search of GNOME, which other programs are not allowed to use directly."""
        if self._focus()[0] == app.name:
            return
        play([*_pressed("super"), ["wait", 500]], goes_on=goes_on)
        play([*_typed(app.name), ["wait", 700], *_pressed("enter"), ["wait", 900]])

    def _look(self, done: str) -> ToolOutput:
        """What the screen shows now, unless something confidential is in front."""
        app, window, plugin, _ = self._focus()
        self._view = None
        if reason := self._hidden(app, window, plugin):
            return ToolOutput(f"{done}\n{reason}", Origin.SCREEN)
        view = read(self._steering.frame())
        if self._focus()[:2] != (app, window):
            return ToolOutput(f"{done}\nDas Fenster wechselt gerade. Sieh neu hin.", Origin.SCREEN)
        self._view = view
        front = f"{app}, Fenster „{without_secrets(window)}“" if app else "nicht erkennbar"
        text = (
            f"{done}\nIm Vordergrund: {front}\n"
            f"Texte auf dem Bildschirm mit Nummer und Position (x, y):\n{view.describe()}"
        )
        return ToolOutput(text, Origin.SCREEN, images=(view.jpeg(),))

    def _hidden(self, app: str, window: str, plugin: str) -> str | None:
        if plugin and not self._plugins.is_on(plugin):
            name = self._plugins.state(plugin).name
            return f"Der Bildschirm wird nicht gezeigt: Das Plugin „{name}“ ist ausgeschaltet."
        return refusal(Control("look", app, window))

    def _end_later(self) -> None:
        if self._timer:
            self._timer.cancel()
        self._timer = threading.Timer(IDLE_SECONDS, self._end)
        self._timer.daemon = True
        self._timer.start()

    def _end(self) -> None:
        with self._lock:
            self._steering.close()
            self._turn = None  # the next one begins anew and waits for the user first

    # What the settings show

    def checks(self) -> list[tuple[str, bool, str]]:
        """What mouse and keyboard control needs: name, whether it is there, and what to do."""
        try:
            found = self._steering.status()
        except ToolError as e:
            hint = f"{e} Installieren: sudo dnf install python3-gobject"
            return [("Verbindung zu GNOME", False, hint)]
        has_portal = found.get("portal", 0) >= 1 and found.get("has_devices", False)
        return [
            (
                "RemoteDesktop-Portal für Maus und Tastatur",
                has_portal,
                "GNOME bietet die Fernsteuerung an. ydotool, udev-Regeln oder Adminrechte sind "
                "nicht nötig."
                if has_portal
                else "Installieren: sudo dnf install xdg-desktop-portal-gnome, dann neu anmelden.",
            ),
            (
                "Bildschirm lesen",
                bool(found.get("has_screen") and found.get("has_frames")) and has_ocr(),
                "Bildschirmaufnahme und Texterkennung sind da."
                if found.get("has_screen") and found.get("has_frames") and has_ocr()
                else "Installieren: sudo dnf install pipewire-gstreamer tesseract "
                "tesseract-langpack-deu",
            ),
            (
                "Freigabe durch dich",
                bool(found.get("has_permission")),
                "Erteilt. GNOME zeigt während der Steuerung oben ein Symbol, mit dem du sie "
                "sofort beendest."
                if found.get("has_permission")
                else "Fehlt noch. Bei der ersten Aktion fragt GNOME: Wähle den Bildschirm und "
                "schalte „Fernsteuerung erlauben“ ein.",
            ),
            (
                "Eingabewächter",
                bool(found.get("sees_user")),
                "Bemerkt, dass du Maus oder Tastatur benutzt, aber nicht, was du tippst."
                if found.get("sees_user")
                else "GNOME meldet keine Aktivität. Ohne den Wächter steuert CGD nichts.",
            ),
            (
                "Fenster und Passwortfelder erkennen",
                bool(found.get("sees_windows")),
                "Die Schnittstelle für Bedienungshilfen ist an."
                if found.get("sees_windows")
                else "Aus: Browser und viele andere Programme verraten CGD nicht, welches Fenster "
                "vorn ist. CGD fragt dann öfter nach und schließt manche Programme nicht. "
                "Einschalten: gsettings set org.gnome.desktop.interface toolkit-accessibility "
                "true, dann die Programme neu starten.",
            ),
        ]


def canonical(keys: str) -> str:
    """The same writing for the same keys: "Strg + T" becomes "ctrl+t"."""
    parts = [part.strip().lower() for part in re.split(r"\s*\+\s*", keys.strip()) if part.strip()]
    parts = [OTHER_NAMES.get(part.replace(" ", ""), part.replace(" ", "")) for part in parts]
    modifiers = [name for name in MODIFIERS if name in parts]
    rest = [part for part in parts if part not in MODIFIERS]
    if len(rest) > 1 or not parts or any(p not in KEYS and len(p) != 1 for p in rest):
        raise ToolError(f"Diese Tasten gibt es nicht: {keys}. Beispiele: ctrl+t, alt+tab, enter")
    return "+".join([*modifiers, *rest])


def shown(keys: str) -> str:
    german = {
        "ctrl": "Strg", "shift": "Umschalt", "enter": "Eingabe", "delete": "Entf",
        "space": "Leertaste", "escape": "Esc", "home": "Pos1", "end": "Ende",
    }  # fmt: skip
    return "+".join(german.get(part, part.capitalize()) for part in keys.split("+"))


def _pressed(keys: str) -> list[list[Any]]:
    codes = [MODIFIERS.get(p) or KEYS.get(p) or _symbol(p) for p in keys.split("+")]
    return [*(["key", c, 1] for c in codes), *(["key", c, 0] for c in reversed(codes))]


def _typed(text: str) -> list[list[Any]]:
    named = {"\n": KEYS["enter"], "\t": KEYS["tab"]}
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    codes = [named.get(c) or _symbol(c) for c in text if c.isprintable() or c in named]
    return [["key", code, state] for code in codes for state in (1, 0)]


def _symbol(character: str) -> int:
    """The number of a character in the key symbols of X11, which Wayland uses as well."""
    code = ord(character)
    return code if code < 0x100 else 0x0100_0000 | code


def _sleep(seconds: float, stops: Callable[[], bool]) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end and not stops():
        time.sleep(0.05)


def has_ocr() -> bool:
    return any(Path(folder, "tesseract").is_file() for folder in os.get_exec_path())


# Closing

GENERIC = frozenset({"", "env", "sh", "bash", "python", "python3", "flatpak", "gjs", "java"})


def is_running(app: App) -> bool:
    if any(application_of(unit) == app.id for unit in _units()):
        return True
    return app.command not in GENERIC and app.command in _processes()


def _units() -> list[str]:
    command = ["systemctl", "--user", "list-units", "--type=scope,service", "--no-legend"]
    lines = _output(*command, "--plain", "--state=active", "app-*", "dbus-*").splitlines()
    return [line.split()[0] for line in lines if line.strip()]


def _processes() -> set[str]:
    names: set[str] = set()
    for folder in Path("/proc").glob("[0-9]*"):
        try:
            if folder.stat().st_uid == os.getuid():
                names.add(Path((folder / "cmdline").read_bytes().split(b"\0")[0].decode()).name)
        except (OSError, UnicodeDecodeError):
            continue  # has just ended
    return names


def _bus(app: App, *call: str) -> str:
    """Speaks to a running program, and never starts one."""
    path = "/" + app.id.replace(".", "/").replace("-", "_")
    command = ["busctl", "--user", "--auto-start=no", "--timeout=3", "call", app.id, path]
    return _output(*command, "org.gtk.Actions", *call)


def _can_quit(app: App) -> bool:
    """Whether the program understands the message with which its own menu ends it."""
    return "." in app.id and '"quit"' in _bus(app, "List")


def _quit(app: App) -> None:
    _bus(app, "Activate", "sava{sv}", "quit", "0", "0")


def _closed(app: App) -> str:
    deadline = time.monotonic() + CLOSE_SECONDS
    while time.monotonic() < deadline:
        time.sleep(0.25)
        if not is_running(app):
            return f"{app.name} wurde geschlossen."
    return (
        f"{app.name} wurde zum Schließen aufgefordert, läuft aber noch. Vielleicht fragt es, ob "
        "etwas gespeichert werden soll, oder hat weitere Fenster. Der Nutzer entscheidet dort "
        "selbst. Sag nicht, dass es geschlossen ist."
    )


def _output(*command: str) -> str:
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return "" if done.returncode else done.stdout
