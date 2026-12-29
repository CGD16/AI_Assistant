"""Operates programs like a person: looks at the screen, uses mouse and keyboard, closes them."""

import os
import re
import subprocess
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field

from cgd.domain.errors import Interrupted, ToolError
from cgd.domain.grants import Grant
from cgd.domain.models import Action, Control, Origin, Risk, ToolCall, ToolOutput
from cgd.policy.control import is_own, refusal
from cgd.policy.plugins import CONTROL, Plugins
from cgd.policy.secrets import without_secrets
from cgd.tools.action_log import ActionLog
from cgd.tools.arguments import Arguments
from cgd.tools.desktop import App, application_of, find, identify, start
from cgd.tools.gnome import Steering
from cgd.tools.screen import View, differs, has_changed, read

LEFT, RIGHT = 0x110, 0x111
VERTICAL = 0
SETTLE_SECONDS = 0.7  # until a program has reacted
CLOSE_SECONDS = 5
OWN = "CGD"
START_SECONDS = 8  # until the window of a program that was started is active
SWITCH_SECONDS = 2.5
TYPED_AT_MOST = 80  # characters; longer texts are pasted if possible
EURO = 0x20AC
LOCAL_KINDS = frozenset({"Calculator", "Spreadsheet", "WordProcessor", "Presentation"})
LOCAL_APPS = frozenset({"org.gnome.TextEditor"})  # other editors can contain a terminal
FUTILE_AT_MOST = 3  # inputs in a row that change nothing on the screen
WINDOWS = "Fenster und Passwortfelder erkennen"
NOT_TELLING = (
    "Abhilfe: unter „Einstellungen → Plugins“ bei „Fenster und Passwortfelder erkennen“ auf "
    "„Einschalten“ klicken und das Programm neu starten."
)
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


APP = Field(
    max_length=100,
    description="The application to do this in. It is started or brought to the front first",
)


class PressKeys(Arguments):
    """Press a key or a shortcut in an application, such as "ctrl+t", "ctrl+s", "tab", "escape".

    Useful: ctrl+n new document, ctrl+t new tab, ctrl+l address bar, ctrl+s save, ctrl+c copy,
    ctrl+v paste.
    """

    keys: Annotated[str, Field(min_length=1, max_length=40)]
    app: Annotated[str, APP] = ""
    times: Annotated[int, Field(ge=1, le=20)] = 1


class TypeText(Arguments):
    """Enter text, numbers or a formula into an application, all at once.

    Starts the application or brings it to the front, enters the text where the cursor is, and
    shows the result. Also for calculators ("3+5" with then_press "enter"), tables (a tab between
    cells, a new line between rows), editors and address bars. Never for passwords, codes, card
    numbers or keys.
    """

    text: Annotated[str, Field(min_length=1, max_length=20_000)]
    app: Annotated[str, APP] = ""
    then_press: Annotated[
        Literal["", "enter", "tab"], Field(description="Key to press after the text")
    ] = ""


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
        self._turn: int | None = None  # in which mouse or keyboard were really used last
        self._current_turn: int | None = None
        self._goes_on = False  # with something begun before; see `Steering.play`
        self._stops: Callable[[], bool] = lambda: False
        self._grant: Grant | None = None  # for the action that is being carried out
        self._chosen: App | None = None  # brought to the front, but does not tell its name
        self._ignored: list[str] = []  # activity that was not taken for the user
        self._futile = 0  # inputs in a row without any visible effect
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

    def user_answered(self) -> None:
        """The user has clicked in the window of CGD, which is no interruption."""
        self._turn = None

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
        named = getattr(arguments, "app", "")
        target = find(named) if named else None
        if self._plugins.is_on(CONTROL):  # otherwise, not even the active window is looked at
            app, window, plugin, is_password = self._focus()
            if isinstance(arguments, EnterPassword) and not is_password:
                raise ToolError(
                    "Es ist kein Passwortfeld zu erkennen, in dem der Cursor steht. Bitte den "
                    "Nutzer, das Passwort selbst einzugeben."
                )
            if target and app != target.name:
                # It does not matter what is in front now, except if the target does not tell.
                is_unsure = not app and self._chosen == target
                app, window, is_password = "" if is_unsure else target.name, "", False
        if target:
            app = app if self._plugins.is_on(CONTROL) else target.name
            plugin = target.plugin
        if name := app or (target.name if target else ""):
            title += f" in {name}"
        wanted = Control(
            kind,
            app,
            window,
            text,
            is_password,
            enters=isinstance(arguments, TypeText) and arguments.then_press == "enter",
            stays_local=bool(app) and _stays_local(target or identify(app, 0)),
            assumed=self._chosen.name if self._chosen and not app else "",
        )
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
                then = f", dann {shown(arguments.then_press)}" if arguments.then_press else ""
                title = f"Text eingeben ({len(arguments.text)} Zeichen{then})"
                return "text", title, arguments.text, arguments.text
            case EnterPassword():
                return "secret", "Passwort eintragen", "", ""
            case _:
                return "look", "Bildschirm ansehen", "", ""

    def _focus(self) -> tuple[str, str, str, bool]:
        """Program, title, plugin, and whether the cursor is in a password field."""
        if self._own_focus:
            return OWN, OWN, "", False  # what was chosen comes back after an approval
        found = self._steering.focus()
        if not found["app"]:
            return "", "", self._chosen.plugin if self._chosen else "", False
        app = identify(found["app"], found["pid"])
        name = app.name if app else found["app"]
        if not is_own(name, found["title"]):
            self._chosen = None  # in front of CGD, the user only answers a question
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
        width, height = view.size
        x, y = arguments.x * (width - 1) // 1000, arguments.y * (height - 1) // 1000
        label = view.label_at(x, y)
        if not (label or arguments.target.strip()):
            raise ToolError("Gib mit target an, was sich an dieser Stelle befindet.")
        return x, y, label

    # Carrying out

    def execute(
        self, action: Action, arguments: Steps, cancelled: Callable[[], bool]
    ) -> ToolOutput:
        assert action.control
        if action.turn_id != self._current_turn:
            self._futile = 0
        self._current_turn = action.turn_id
        needed = [action.plugin] if action.plugin else []
        if action.control.needs_input:
            needed.append(CONTROL)

        def stops() -> bool:
            # The user may also turn a plugin off in the middle.
            return cancelled() or not all(map(self._plugins.is_on, needed))

        outcome, cause = "fehlgeschlagen", ""
        self._ignored = []
        try:
            with self._lock:
                output = self._carry_out(action, action.control, arguments, stops)
            outcome = "erledigt"
            return output
        except Interrupted as e:
            outcome, cause = "durch Nutzer unterbrochen", f"{e.code} {e.cause}".strip()
            raise
        except ToolError as e:
            outcome, cause = "abgebrochen" if stops() else outcome, e.code
            raise
        finally:
            title = without_secrets(action.title)
            if action.is_sensitive:
                title = re.sub(r"„[^“]*“", "„…“", title)
            app = action.control.app or action.control.assumed or "unbekannt"
            for ignored in self._ignored:
                self._log.add("Aktivität ohne Eingriff", app, "ignoriert", cause=ignored)
            self._log.add(title, app, outcome, cause=cause)

    def _carry_out(
        self, action: Action, wanted: Control, arguments: Steps, stops: Callable[[], bool]
    ) -> ToolOutput:
        if not wanted.needs_input:
            app = find(wanted.app)
            _quit(app)
            return ToolOutput(_closed(app))
        self._stops = stops
        self._grant = action.grant.on_screen if action.grant else None
        # Whatever the user did before the first own input is no interruption. What they did
        # afterwards is, unless they have just clicked to permit this.
        self._goes_on = action.turn_id == self._turn and not action.approved
        needs_clipboard = isinstance(arguments, TypeText) and not _is_typeable(arguments.text)
        with _step("Zugriff auf Maus, Tastatur und Bildschirm"):
            can_paste = self._steering.start(stops, needs_clipboard=needs_clipboard)
        if needs_clipboard and not can_paste:
            raise ToolError(
                "Der Text enthält Zeichen, die sich nur über die Zwischenablage eingeben lassen. "
                "Eingegeben wurde nichts. Der Nutzer muss in der Freigabe von GNOME „Zugriff auf "
                "die Zwischenablage erlauben“ einschalten. Dazu die Maus- & Tastatursteuerung "
                "unter „Einstellungen → Plugins“ aus- und wieder einschalten: Dann fragt GNOME neu."
            )
        self._end_later()
        try:
            return self._operate(action, wanted, arguments, can_paste)
        except Interrupted:
            self._turn = None
            raise
        finally:
            self._end_later()

    def _operate(
        self, action: Action, wanted: Control, arguments: Steps, can_paste: bool
    ) -> ToolOutput:
        """In the front, input, check. An error says which of these steps has failed."""
        named = getattr(arguments, "app", "") or (
            wanted.app if isinstance(arguments, SwitchToApp | CloseApp) else ""
        )
        app = find(named) if named else None
        if app:
            self._bring_up(app)
        elif action.approved:
            self._return(wanted)  # the click was in the window of CGD
        match arguments:
            case LookAtScreen():
                return self._look(f"{action.title}: erledigt.")
            case SwitchToApp():
                return self._look(f"{wanted.app} ist im Vordergrund. Eingegeben wurde noch nichts.")
            case CloseApp():
                assert app
                if self._focus()[0] != app.name:
                    raise ToolError(
                        f"CGD kann nicht sicher erkennen, ob {app.name} im Vordergrund ist, "
                        f"und schließt deshalb nichts. {NOT_TELLING}",
                        "FOCUS_UNKNOWN",
                    )
                with _step("Schließen"):
                    self._play(_pressed("alt+f4"))
                return ToolOutput(_closed(app))
            case EnterPassword():
                if not _is_typeable(action.secret):
                    raise ToolError(
                        "Das Passwort enthält Zeichen, die CGD nicht zuverlässig tippen kann. "
                        "Eingegeben wurde nichts. Der Nutzer muss es selbst in das Feld eingeben."
                    )
                if self._focus()[:2] != (wanted.app, wanted.window) or not self._focus()[3]:
                    raise ToolError("Das Passwortfeld ist nicht mehr im Vordergrund.")
                self._play(_typed(action.secret))
                return ToolOutput(
                    "Erledigt: Das Passwort steht jetzt im Feld, eingegeben vom Nutzer. "
                    "Abgeschickt wurde noch nichts."
                )
            case _:
                pass
        if self._futile >= FUTILE_AT_MOST:
            raise ToolError(
                f"Die letzten {self._futile} Eingaben haben auf dem Bildschirm nichts geändert. "
                "CGD versucht es deshalb nicht weiter. Sag dem Nutzer, was geklappt hat, welcher "
                "Schritt ohne Wirkung blieb und was er selbst tun kann."
            )
        with _step("Prüfen, wohin die Eingabe geht"):
            self._same_place(wanted, app)
        before = self._steering.frame()
        if isinstance(arguments, Click):
            x, y, _ = self._place(arguments)
            if self._view and has_changed(self._view, before, x, y):
                return self._look(
                    "Noch nicht geklickt: An dieser Stelle ist inzwischen etwas anderes. So sieht "
                    "es jetzt aus."
                )
        with _step(f"Eingabe in {app.name}" if app else "Eingabe"):
            self._play(self._events(arguments, app, can_paste))
        _sleep(SETTLE_SECONDS, self._stops)
        output = self._look("")
        text = arguments.text if isinstance(arguments, TypeText) else ""
        effect = self._effect(before, text, is_shortcut=isinstance(arguments, PressKeys))
        return replace(output, text=f"{action.title}: {effect}{output.text}")

    def _effect(self, before: bytes, text: str, *, is_shortcut: bool) -> str:
        """What can be said about the success of an input."""
        if self._view is None:
            return "ausgeführt."
        has_changed_nothing = not differs(before, self._view)
        self._futile = self._futile + 1 if has_changed_nothing else 0
        if text and self._view.contains(text):
            return "erledigt. Der Text ist auf dem Bildschirm zu sehen."
        if has_changed_nothing and is_shortcut:
            return (
                "ausgeführt. Auf dem Bildschirm hat sich nichts geändert. Bei manchen Tasten, etwa "
                "zum Kopieren oder Speichern, ist das normal. Wiederhole es nicht, sondern sag dem "
                "Nutzer, dass keine Wirkung zu sehen war."
            )
        if has_changed_nothing:
            return (
                "ausgeführt, aber auf dem Bildschirm hat sich nichts geändert. Wahrscheinlich kam "
                "die Eingabe nicht an. Klicke zuerst in das Feld und versuche es noch einmal."
            )
        return "ausgeführt. Prüfe am Bild, ob das Ergebnis stimmt."

    def _play(self, events: list[list[Any]]) -> None:
        self._last_use = time.monotonic() + len(events)  # for as long as it lasts
        try:
            goes_on, self._goes_on = self._goes_on, True
            self._ignored += self._steering.play(
                events, self._stops, quiet=self._pause, goes_on=goes_on
            )
            self._turn = self._current_turn
        finally:
            self._last_use = time.monotonic()

    def _return(self, wanted: Control) -> None:
        """After the user has clicked in the window of CGD, which is in front since then."""
        if not self._own_focus and self._focus()[0] == wanted.app:
            return
        app = identify(wanted.app, 0) if wanted.app != OWN else None
        if app := app or self._chosen:
            self._bring_up(app)
        elif wanted.app != OWN:
            with _step("Zurück zum vorherigen Fenster"):
                self._play([*_pressed("alt+tab"), ["wait", 600]])

    def _same_place(self, wanted: Control, app: App | None) -> None:
        """What the user has permitted must not end up in another program or in a password field."""
        name, window, _, is_password = self._focus()
        if app and wanted.app and not name:
            raise ToolError(
                f"{app.name} ist offen, verrät aber nicht, ob es im Vordergrund ist und ob der "
                f"Cursor in einem Passwortfeld steht. Eingegeben wurde noch nichts. {NOT_TELLING}",
                "FOCUS_UNKNOWN",
            )
        if name != wanted.app or is_password != wanted.is_password:
            raise ToolError(
                f"Inzwischen ist {name or 'ein anderes Fenster'} im Vordergrund. Eingegeben wurde "
                "nichts. Sieh erst neu hin."
            )
        if not app and window != wanted.window:
            raise ToolError("Das Fenster hat gewechselt. Sieh erst neu hin.")
        if reason := refusal(replace(wanted, window=window), self._grant):
            raise ToolError(reason)

    def _events(self, arguments: Steps, app: App | None, can_paste: bool) -> list[list[Any]]:
        match arguments:
            case Click():
                x, y, _ = self._place(arguments)
                assert self._view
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
                is_terminal = self._focus()[2] == "terminal"
                then = [["wait", 150], *_pressed(arguments.then_press)]
                text = arguments.text.replace("\r\n", "\n").replace("\r", "\n")
                is_simple = _is_typeable(text) and "\n" not in text and len(text) <= TYPED_AT_MOST
                if can_paste and not is_simple:
                    shortcut = "ctrl+shift+v" if is_terminal else "ctrl+v"
                    events = [["paste", text, _codes(shortcut)]]
                else:
                    # In many programs, Enter alone would send a message instead of a new line.
                    events = _typed(text, "enter" if is_terminal else "shift+enter")
                if _starts_anew(text, app):
                    events = [*_pressed("escape"), ["wait", 100], *events]
                return [*events, *(then if arguments.then_press else [])]
            case _:
                return []

    def _bring_up(self, app: App) -> None:
        """Start a program or bring it to the front, and wait until its window is active.

        Other programs may not switch windows directly, so this uses the search of GNOME.
        """
        if not self._own_focus:
            name = self._focus()[0]
            if name == app.name:
                return
            if not name and self._chosen == app and self._steering.is_untouched():
                return  # CGD has put it there itself, and nobody has done anything since
        is_new = not is_running(app)
        if is_new:
            start(app)
            if self._comes_up(app, START_SECONDS):
                return
        with _step(f"{app.name} in den Vordergrund holen"):
            search = [["overview", True], ["wait", 300], *_typed(app.name), ["wait", 900]]
            self._play([*search, *_pressed("enter"), ["overview", False], ["wait", 300]])
            if self._comes_up(app, SWITCH_SECONDS):
                return
            name = self._focus()[0]
            if name:
                state = "gestartet" if is_new else "geöffnet"
                raise ToolError(
                    f"{app.name} ist {state}, aber im Vordergrund ist noch {name}. Eingegeben "
                    f"wurde nichts. Der Nutzer kann kurz in das Fenster von {app.name} klicken."
                )
        self._chosen = app

    def _comes_up(self, app: App, seconds: float) -> bool:
        """Wait for the window. Ends early if GNOME cannot tell which one is active."""
        begin = time.monotonic()
        while (waited := time.monotonic() - begin) < seconds and not self._stops():
            name = self._focus()[0]
            if name == app.name:
                return not self._own_focus
            if not name and waited > seconds / 2:
                break
            time.sleep(0.1)
        return False

    def opened(self, name: str) -> str:
        """What the model has to know after a program was started."""
        note = f"Eingegeben wurde noch nichts. Das geht mit type_text oder press_keys, app={name}."
        if not self._plugins.is_on(CONTROL):
            return note
        self._stops = lambda: False
        app = find(name)
        is_active = self._comes_up(app, START_SECONDS)
        return f"{'Sein Fenster ist im Vordergrund. ' if is_active else ''}{note}"

    def _look(self, done: str) -> ToolOutput:
        """What the screen shows now, unless something confidential is in front."""
        app, window, plugin, _ = self._focus()
        self._view = None
        if reason := self._hidden(app, window, plugin):
            return ToolOutput(f"{done}\n{reason}", Origin.SCREEN)
        view = read(self._steering.frame(), self._grant)
        if self._focus()[:2] != (app, window):
            return ToolOutput(f"{done}\nDas Fenster wechselt gerade. Sieh neu hin.", Origin.SCREEN)
        self._view = view
        front = f"{app}, Fenster „{without_secrets(window)}“" if app else "nicht erkennbar"
        text = (
            f"{done}\nIm Vordergrund: {front}\n"
            f"Texte auf dem Bildschirm mit Nummer und Position (x, y):\n{view.describe()}"
        )
        is_sensitive = view.is_sensitive or refusal(Control("look", app, window)) is not None
        return ToolOutput(text, Origin.SCREEN, images=(view.jpeg(),), is_sensitive=is_sensitive)

    def _hidden(self, app: str, window: str, plugin: str) -> str | None:
        if plugin and not self._plugins.is_on(plugin):
            name = self._plugins.state(plugin).name
            return f"Der Bildschirm wird nicht gezeigt: Das Plugin „{name}“ ist ausgeschaltet."
        return refusal(Control("look", app, window), self._grant)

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
                "schalte „Fernzugriff zulassen“ ein, am besten auch „Zugriff auf die "
                "Zwischenablage erlauben“.",
            ),
            (
                "Eingabewächter",
                bool(found.get("sees_user")),
                "Bemerkt, dass du Maus oder Tastatur benutzt, aber nicht, was du tippst."
                if found.get("sees_user")
                else "GNOME meldet keine Aktivität. Ohne den Wächter steuert CGD nichts.",
            ),
            (
                WINDOWS,
                bool(found.get("sees_windows")),
                "Die Schnittstelle für Bedienungshilfen ist an."
                if found.get("sees_windows")
                else "Aus: Browser und viele andere Programme verraten CGD nicht, welches Fenster "
                "vorn ist. CGD erkennt dann keine Passwortfelder und schließt manche Programme "
                "nicht. "
                "Nach dem Einschalten musst du die Programme neu starten.",
            ),
        ]


def show_windows() -> None:
    """Turn on the interface through which programs tell about their windows."""
    interface = "org.gnome.desktop.interface"
    command = ["gsettings", "set", interface, "toolkit-accessibility", "true"]
    try:
        done = subprocess.run(command, capture_output=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ToolError("Die Einstellung von GNOME ließ sich nicht ändern.") from e
    if done.returncode:
        raise ToolError("Die Einstellung von GNOME ließ sich nicht ändern.")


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


def _codes(keys: str) -> list[int]:
    return [MODIFIERS.get(p) or KEYS.get(p) or _symbol(p) for p in keys.split("+")]


def _pressed(keys: str) -> list[list[Any]]:
    if not keys:
        return []
    codes = _codes(keys)
    return [*(["key", c, 1] for c in codes), *(["key", c, 0] for c in reversed(codes))]


def _typed(text: str, new_line: str = "enter") -> list[list[Any]]:
    events: list[list[Any]] = []
    for character in text.replace("\r\n", "\n").replace("\r", "\n"):
        if character == "\n":
            events += _pressed(new_line)
        elif character == "\t" or character.isprintable():
            code = KEYS["tab"] if character == "\t" else _symbol(character)
            events += [["key", code, 1], ["key", code, 0]]
    return events


def _symbol(character: str) -> int:
    """The number of a character in the key symbols of X11, which Wayland uses as well."""
    code = ord(character)
    return EURO if character == "€" else code if code < 0x100 else 0x0100_0000 | code


def _is_typeable(text: str) -> bool:
    """Whether a German or English keyboard has a key for each character.

    GNOME drops all others without any error. That includes accents such as ^, which wait there
    for the next letter.
    """
    return all(c in "\n\t\räöüÄÖÜß§°€" or (c.isascii() and c not in "^`~") for c in text)


def _stays_local(app: App | None) -> bool:
    """Whether Enter only calculates or starts a new line there, but sends and runs nothing."""
    return app is not None and (bool(app.kinds & LOCAL_KINDS) or app.id in LOCAL_APPS)


def _starts_anew(text: str, app: App | None) -> bool:
    """Whether a calculation would otherwise be appended to what the calculator still shows."""
    return app is not None and "Calculator" in app.kinds and text.lstrip()[:1] not in "+-*/×÷^%="


@contextmanager
def _step(name: str) -> Generator[None]:
    """Name the step that has failed, so that the user knows what is missing."""
    try:
        yield
    except ToolError as e:
        raise type(e)(f"Gescheitert beim Schritt „{name}“: {e}", e.code, e.cause) from e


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
