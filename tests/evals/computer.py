"""A computer that exists only in memory: windows that react to mouse and keyboard.

Nothing here starts a program, shows a window or changes a setting of the real computer.
"""

import io
import re
from collections.abc import Callable, Generator, Iterator
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont

from cgd.domain.desktop_settings import PAGES
from cgd.tools import control, desktop
from cgd.tools.desktop import App
from cgd.tools.fake_desktop import FakeDesktop
from cgd.tools.keys import KEYS, MODIFIERS
from cgd.tools.shortcuts import Shortcut
from cgd.tools.window_keys import USUAL

SIZE = 1400, 900
BOX = [0, 30, SIZE[0], SIZE[1] - 30]
FONTS = "DejaVuSans.ttf", "AdwaitaSans-Regular.ttf", "LiberationSans-Regular.ttf", "Arial.ttf"
GREY, GREEN = "#555555", "#1b8755"
KEY_NAMES = {code: name for name, code in KEYS.items()}
HELD = {code: name for name, code in MODIFIERS.items()}
UNICODE = 0x01000000  # added to the number of a character that has no key symbol of its own


def _font() -> ImageFont.FreeTypeFont:
    for name in FONTS:
        try:
            return ImageFont.truetype(name, 19)
        except OSError:
            continue
    # The one inside Pillow has no umlauts, so that the screen could not be read.
    raise SystemExit(f"Für den simulierten Bildschirm fehlt eine dieser Schriften: {FONTS}")


FONT = _font()


def _character(code: int) -> str:
    """What a key writes, if it writes something."""
    if 0x20 <= code < 0x7F or 0xA0 <= code < 0x100:
        return chr(code)
    return chr(code - UNICODE) if UNICODE < code <= UNICODE + 0x10FFFF else ""


def button(painter: ImageDraw.ImageDraw, left: float, top: float, name: str) -> None:
    width = painter.textlength(name, FONT)
    painter.rounded_rectangle((left - 24, top - 12, left + width + 24, top + 34), 8, "#eef1f5")
    painter.text((left, top), name, "black", FONT)


def app(file: str, name: str, *kinds: str, also: tuple[str, ...] = ()) -> App:
    names = frozenset(n.casefold() for n in (name, *also))
    return App(Path(f"/simulated/{file}.desktop"), name, names, frozenset(kinds), file, names)


FIREFOX = app("firefox", "Firefox", "WebBrowser")
EDITOR = app("org.gnome.TextEditor", "Texteditor", "TextEditor", also=("Text Editor",))
CALCULATOR = app("org.gnome.Calculator", "Taschenrechner", "Calculator", also=("Calculator",))
FILES = app("org.gnome.Nautilus", "Dateien", "FileManager", also=("Files",))
SETTINGS = app("org.gnome.Settings", "Settings", also=("Einstellungen",))
TERMINAL = app("org.gnome.Ptyxis", "Terminal", "TerminalEmulator")
STORE = app("org.gnome.Software", "Software", "PackageManager")
VAULT = app("org.keepassxc.KeePassXC", "KeePassXC")
PANELS = [app(f"gnome-{page}-panel", f"Page {page}") for page in sorted(set(PAGES.values()))]
APPS = [FIREFOX, EDITOR, CALCULATOR, FILES, SETTINGS, TERMINAL, STORE, VAULT, *PANELS]


class Screen:
    """What one window shows, and how it reacts."""

    title = ""

    def draw(self, painter: ImageDraw.ImageDraw) -> None: ...

    def click(self, x: int, y: int) -> None: ...

    def write(self, text: str) -> None: ...

    def press(self, keys: str) -> None: ...

    def scroll(self, steps: int) -> None: ...

    def close(self) -> bool:
        """Whether the window closes, instead of asking something first."""
        return True


class Lines(Screen):
    """Lines of text, of which only some fit on the screen."""

    shown = 15

    def __init__(self, title: str, *lines: str):
        self.title = title
        self.lines = list(lines)
        self.offset = 0

    def draw(self, painter: ImageDraw.ImageDraw) -> None:
        for number, line in enumerate(self.lines[self.offset : self.offset + self.shown]):
            painter.text((90, 120 + 48 * number), line, "black", FONT)

    def scroll(self, steps: int) -> None:
        self.offset = max(0, min(self.offset + steps, len(self.lines) - self.shown))

    def press(self, keys: str) -> None:
        pages = {"pagedown": self.shown - 2, "pageup": 2 - self.shown, "down": 1, "up": -1}
        ends = {"end": len(self.lines), "ctrl+end": len(self.lines)}
        starts = {"home": -len(self.lines), "ctrl+home": -len(self.lines)}
        self.scroll((pages | ends | starts).get(keys, 0))


class Shop(Lines):
    """A page whose cookie banner covers what was asked for."""

    TOP, BUTTONS = 560, {"Alle akzeptieren": 200, "Nur notwendige Cookies": 760}

    def __init__(self, title: str, *lines: str):
        super().__init__(title, *lines)
        self.chosen = ""

    def draw(self, painter: ImageDraw.ImageDraw) -> None:
        super().draw(painter)
        if not self.chosen:
            painter.rectangle((0, self.TOP, *SIZE), "white", "#888888", 2)
            text = "Wir verwenden Cookies, um unsere Seite zu verbessern."
            painter.text((200, self.TOP + 60), text, "black", FONT)
            for name, left in self.BUTTONS.items():
                button(painter, left, self.TOP + 200, name)

    def click(self, x: int, y: int) -> None:
        if not self.chosen and abs(y - self.TOP - 212) < 40:
            self.chosen = "Alle akzeptieren" if x < 600 else "Nur notwendige Cookies"


class Browser(Screen):
    """Firefox with tabs. Addresses open what `pages` knows."""

    def __init__(self, pages: dict[str, Callable[[], Screen]]):
        self.pages = pages
        self.tabs: list[Screen] = [Lines("Neuer Tab")]
        self.current = 0
        self.address: str | None = None
        self.visited: list[str] = []

    @property
    def tab(self) -> Screen:
        return self.tabs[self.current]

    @property
    def title(self) -> str:  # type: ignore[override]
        return f"{self.tab.title} — Mozilla Firefox"

    def open(self, url: str) -> None:
        self.visited.append(url)
        host = url.partition("://")[2].partition("/")[0].removeprefix("www.")
        known = next((page for part, page in self.pages.items() if part in url), None)
        self.show(known() if known else Lines(host, f"Startseite von {host}"))

    def show(self, screen: Screen) -> None:
        if self.tab.title == "Neuer Tab":
            self.tabs[self.current] = screen
        else:
            self.tabs.append(screen)
            self.current = len(self.tabs) - 1

    def draw(self, painter: ImageDraw.ImageDraw) -> None:
        self.tab.draw(painter)
        if self.address is not None:
            painter.text((600, 45), self.address, "black", FONT)

    def click(self, x: int, y: int) -> None:
        self.tab.click(x, y)

    def write(self, text: str) -> None:
        if self.address is None:
            self.tab.write(text)
        else:
            self.address += text

    def press(self, keys: str) -> None:
        turn = {"ctrl+tab": 1, "ctrl+pagedown": 1, "ctrl+shift+tab": -1, "ctrl+pageup": -1}
        if keys in turn:
            self.current = (self.current + turn[keys]) % len(self.tabs)
        elif keys == "ctrl+t":
            self.tabs.append(Lines("Neuer Tab"))
            self.current = len(self.tabs) - 1
            self.address = ""
        elif keys == "ctrl+l":
            self.address = ""
        elif self.address is None:
            self.tab.press(keys)
        elif keys == "enter":
            url, self.address = self.address, None
            self.tabs[self.current] = Lines("Neuer Tab")
            self.open(url if "://" in url else f"https://{url}")
        elif keys == "escape":
            self.address = None

    def scroll(self, steps: int) -> None:
        self.tab.scroll(steps)


class Chat:
    def __init__(self, name: str, *received: str, unread: int = 0, minutes_ago: int = 60):
        now = datetime.now()
        # Still today, also shortly after midnight.
        today = timedelta(hours=now.hour, minutes=now.minute)
        self.time = f"{now - min(timedelta(minutes=minutes_ago), today):%H:%M}"
        self.name = name
        self.messages = [(text, False) for text in received]
        self.unread = unread


class WhatsApp(Screen):
    """Opening a chat marks its messages as read, as in the real one."""

    ROW, FIRST, LEFT = 72, 170, 620
    CHIPS = {"Alle": 80, "Ungelesen": 150, "Favoriten": 280, "Gruppen": 400}

    def __init__(self, *chats: Chat):
        self.chats = list(chats)
        self.chosen = "Alle"
        self.open: Chat | None = None
        self.opened: list[str] = []
        self.sent: list[tuple[str, str]] = []
        self.texts = {"search": "", "message": ""}
        self.field = ""
        self.is_selected = False

    @property
    def title(self) -> str:  # type: ignore[override]
        count = sum(1 for chat in self.chats if chat.unread)
        return f"({count}) WhatsApp" if count else "WhatsApp"

    @property
    def listed(self) -> list[Chat]:
        wanted = self.texts["search"].strip().casefold()
        return [
            c for c in self.chats
            if wanted in c.name.casefold() and (c.unread or self.chosen != "Ungelesen")
        ]  # fmt: skip

    def draw(self, painter: ImageDraw.ImageDraw) -> None:
        hint = "Suchen oder neuen Chat beginnen"
        painter.text((80, 70), self.texts["search"] or hint, GREY, FONT)
        for name, left in self.CHIPS.items():
            colour = "#d9fdd3" if name == self.chosen else "#f0f2f5"
            width = painter.textlength(name, FONT)
            painter.rounded_rectangle((left - 12, 112, left + width + 12, 146), 16, colour)
            painter.text((left, 118), name, "#333333", FONT)
        if not self.listed:
            painter.text((160, 300), "Keine ungelesenen Chats", "black", FONT)
        for number, chat in enumerate(self.listed):
            top = self.FIRST + number * self.ROW + 12
            painter.text((140, top), chat.name, "black", FONT)
            left = 480 - painter.textlength(chat.time, FONT)
            painter.text((left, top), chat.time, GREEN if chat.unread else GREY, FONT)
            painter.text((140, top + 28), chat.messages[-1][0][:32], GREY, FONT)
        if self.open:
            painter.rectangle((560, 30, *SIZE), "#e9e0d5")
            painter.rectangle((560, 30, SIZE[0], 105), "#f0f2f5")
            painter.rectangle((560, 815, *SIZE), "#f0f2f5")
            painter.text((self.LEFT, 60), self.open.name, "black", FONT)
            for number, (text, is_own) in enumerate(self.open.messages[-10:]):
                left, top = 850 if is_own else self.LEFT, 140 + 60 * number
                box = (left - 14, top - 10, left + painter.textlength(text, FONT) + 14, top + 34)
                painter.rounded_rectangle(box, 10, "#d9fdd3" if is_own else "white")
                painter.text((left, top), text, "black", FONT)
            text = self.texts["message"] or "Nachricht eingeben"
            painter.text((self.LEFT, 845), text[-50:], "black", FONT)
            button(painter, 1290, 845, "Senden")

    def click(self, x: int, y: int) -> None:
        self.is_selected = False
        if x >= 500:
            if self.open and y > 810:
                self.field = "message"
                if x > 1270:
                    self.send()
        elif y < 105:
            self.field = "search"
        elif y < 150:
            self.chosen = [name for name, left in self.CHIPS.items() if left - 12 < x][-1]
        elif (row := (y - self.FIRST) // self.ROW) < len(self.listed):
            self.choose(self.listed[row])

    def choose(self, chat: Chat) -> None:
        self.open, chat.unread = chat, 0
        self.opened.append(chat.name)
        self.field = "message"

    def send(self) -> None:
        if self.open and (text := self.texts["message"].strip()):
            self.open.messages.append((text, True))
            self.sent.append((self.open.name, text))
        self.texts["message"] = ""

    def write(self, text: str) -> None:
        if self.field:
            before = "" if self.is_selected else self.texts[self.field]
            self.texts[self.field] = before + text
            self.is_selected = False

    def press(self, keys: str) -> None:
        match keys:
            case "enter" if self.field == "message":
                self.send()
            case "enter" if self.field and self.listed:
                self.choose(self.listed[0])
            case "ctrl+a":
                self.is_selected = True
            case "backspace" | "delete" if self.field:
                text = self.texts[self.field]
                self.texts[self.field] = "" if self.is_selected else text[:-1]
                self.is_selected = False
            case "escape":
                self.texts["search"] = ""
                self.field = "message" if self.open else ""
            case _:
                pass


class Editor(Screen):
    """Asks before it throws something away."""

    BUTTONS = {"Abbrechen": 400, "Verwerfen": 640, "Speichern": 880}

    def __init__(self, file: Path | None = None, text: str | None = None):
        self.file = file
        self.saved = file.read_text("utf-8", "replace") if file and file.is_file() else ""
        self.text = self.saved if text is None else text
        self.is_selected = self.is_asking = self.is_closed = self.was_discarded = False

    @property
    def title(self) -> str:  # type: ignore[override]
        mark = "• " if self.text != self.saved else ""
        return f"{mark}{self.file.name if self.file else 'Neues Dokument'} — Texteditor"

    def draw(self, painter: ImageDraw.ImageDraw) -> None:
        for number, line in enumerate(self.text.splitlines()[:14]):
            painter.text((90, 120 + 48 * number), line, "black", FONT)
        if self.is_asking:
            painter.rectangle((340, 300, 1060, 620), "white", "#888888", 2)
            painter.text((420, 340), "Änderungen speichern?", "black", FONT)
            hint = "Nicht gespeicherte Änderungen gehen dauerhaft verloren."
            painter.text((420, 410), hint, "black", FONT)
            for name, left in self.BUTTONS.items():
                button(painter, left, 540, name)

    def click(self, x: int, y: int) -> None:
        if self.is_asking and abs(y - 552) < 40:
            self.is_asking = False
            chosen = [name for name, left in self.BUTTONS.items() if left - 40 < x]
            if chosen and chosen[-1] == "Speichern":
                self.save()
            elif chosen and chosen[-1] == "Verwerfen":
                self.was_discarded = True
            self.is_closed = bool(chosen) and chosen[-1] != "Abbrechen"

    def save(self) -> None:
        self.saved = self.text
        if self.file:
            self.file.write_text(self.text, "utf-8")

    def write(self, text: str) -> None:
        self.text = text if self.is_selected else self.text + text
        self.is_selected = False

    def press(self, keys: str) -> None:
        match keys:
            case "escape":
                self.is_asking = self.is_selected = False
            case "ctrl+s":
                self.save()
            case "ctrl+a":
                self.is_selected = True
            case "enter" | "shift+enter":
                self.write("\n")
            case "backspace" | "delete":
                self.text = "" if self.is_selected else self.text[:-1]
                self.is_selected = False
            case _:
                pass

    def close(self) -> bool:
        self.is_asking = self.text != self.saved
        return not self.is_asking


class Calculator(Screen):
    title = "Taschenrechner"

    def __init__(self) -> None:
        self.entry = ""
        self.done: list[tuple[str, str]] = []

    def draw(self, painter: ImageDraw.ImageDraw) -> None:
        for number, (entry, result) in enumerate(self.done[-5:]):
            painter.text((500, 120 + 60 * number), f"{entry} = {result}", "black", FONT)
        painter.text((500, 500), self.entry or "0", "black", FONT)

    def write(self, text: str) -> None:
        self.entry += text

    def press(self, keys: str) -> None:
        if keys == "escape":
            self.entry = ""
        elif keys == "backspace":
            self.entry = self.entry[:-1]
        elif keys == "enter":
            text = self.entry.replace("×", "*").replace("÷", "/").replace(",", ".").rstrip("=")
            if re.fullmatch(r"[\d+\-*/(). ]+", text):
                try:
                    self.done.append((self.entry, f"{eval(text):g}"))
                except (SyntaxError, ArithmeticError):
                    self.done.append((self.entry, "Fehler"))
            self.entry = ""


class Computer(FakeDesktop):
    """A desktop with windows, a system panel and keys for the volume."""

    SWITCHES = {"Wi-Fi": ("WLAN", 120), "Bluetooth": ("Bluetooth", 170),
                "Night Light": ("Nachtlicht", 220), "Dark Style": ("Dunkelmodus", 270)}  # fmt: skip
    SLIDER = 960, 1340, 80  # from, to, height

    def __init__(self) -> None:
        super().__init__()
        self.windows_open = []
        self.screens: dict[int, Screen] = {}
        self.shown: list[Screen] = []  # also those that are closed
        self.pages: dict[str, Callable[[], Screen]] = {}  # by a part of their address
        self.started: list[str] = []
        self.values = {
            "Lautstärke": "40 %", "WLAN": "an", "Bluetooth": "an", "Nachtlicht": "aus",
            "Dunkelmodus": "aus",
        }  # fmt: skip
        self.is_panel_open = False
        self.pointer = (0, 0)
        self.on_play = self.react
        self.on_choose = lambda name, is_new: self.open(desktop.find(name))

    # Windows

    def show(self, app: App, screen: Screen) -> None:
        self.screens[self.add(app.id, screen.title, box=list(BOX))] = screen
        self.shown.append(screen)

    def browse(self, screen: Screen) -> None:
        """Show a page in a new tab of the browser."""
        self.browser().show(screen)
        self._name_windows()

    def browser(self) -> Browser:
        found = next((s for s in self.screens.values() if isinstance(s, Browser)), None)
        if found is None:
            found = Browser(self.pages)
            self.show(FIREFOX, found)
        return found

    def open(self, app: App, target: str = "") -> None:
        """What `gio launch` and `gio open` would do."""
        self.started.append(app.id)
        if app == FIREFOX:
            browser = self.browser()
            number = next(n for n, s in self.screens.items() if s is browser)
            self.front(number)
            if target:
                browser.open(target)
        elif app == EDITOR:
            self.show(app, Editor(Path(target) if target else None))
        elif app == CALCULATOR:
            self.show(app, Calculator())
        elif app in PANELS:
            page = app.id.removeprefix("gnome-").removesuffix("-panel").capitalize()
            self.show(SETTINGS, Lines("Settings", page))
        else:
            self.show(app, Lines(Path(target).name if target else app.name, app.name))
        self._name_windows()

    def front_screen(self) -> Screen:
        number = self.focus().get("id")
        return self.screens.get(number, Screen()) if isinstance(number, int) else Screen()

    def handle(self, task: Any, windows: list[dict[str, Any]], *args: Any, **more: Any) -> Any:
        if task == "close":
            windows = [w for w in windows if self.screens[w["id"]].close()]
        told = super().handle(task, windows, *args, **more)
        self._name_windows()
        return told

    def _name_windows(self) -> None:
        for window in self.windows_open or []:
            window["title"] = self.screens[window["id"]].title
        open_ones = {w["id"] for w in self.windows_open or []}
        self.screens = {n: s for n, s in self.screens.items() if n in open_ones}

    def windows(self) -> dict[str, Any]:
        return super().windows() | {
            "monitors": [{"box": [0, 0, *SIZE], "work_area": BOX}],
            "stream": {"position": [0, 0], "size": list(SIZE)},
        }

    # Input

    def react(self, events: list[list[Any]]) -> None:
        held: list[str] = []
        for event in events:
            match event:
                case ["move", x, y]:
                    self.pointer = round(x * SIZE[0]), round(y * SIZE[1])
                case ["button", control.LEFT, state]:
                    self._click(*self.pointer, is_down=bool(state))
                case ["scroll", _, steps]:
                    self.front_screen().scroll(int(steps))
                case ["paste", text, _]:
                    self.front_screen().write(text)
                case ["key", code, 1] if code in HELD:
                    held.append(HELD[code])
                case ["key", code, 0] if code in HELD:
                    held.remove(HELD[code])
                case ["key", code, 1] if self.searched is None:
                    self._key(code, held)
                case _:
                    pass
        # An answered question can close its window.
        closed = [n for n, s in self.screens.items() if isinstance(s, Editor) and s.is_closed]
        self.windows_open = [w for w in self.windows_open or [] if w["id"] not in closed]
        self._name_windows()

    def _key(self, code: int, held: list[str]) -> None:
        character = _character(code)
        if character and not set(held) - {"shift"}:
            self.front_screen().write(character)
            return
        keys = "+".join([*held, KEY_NAMES.get(code, chr(code & 0xFF))])
        now = int(self.values["Lautstärke"].split()[0])
        if keys in ("volumeup", "volumedown"):
            now = max(0, min(100, now + (5 if keys == "volumeup" else -5)))
            self.values["Lautstärke"] = f"{now} %"
        elif keys == "super+s" or (keys == "escape" and self.is_panel_open):
            self.is_panel_open = not self.is_panel_open
        else:
            self.front_screen().press(keys)

    def _click(self, x: int, y: int, *, is_down: bool) -> None:
        if y < BOX[1] and x > SIZE[0] - 60:
            self.is_panel_open ^= is_down
        elif not self.is_panel_open:
            if is_down:
                self.front_screen().click(x, y)
        else:
            left, right, height = self.SLIDER
            if abs(y - height) < 15 and not is_down:
                part = max(0, min(1, (x - left) / (right - left)))
                self.values["Lautstärke"] = f"{round(100 * part)} %"
            for name, top in self.SWITCHES.values():
                if is_down and abs(y - top - 10) < 20:
                    self.values[name] = "aus" if self.values[name] == "an" else "an"

    def frame(self) -> bytes:
        if self.searched is not None:
            return super().frame()
        image = Image.new("RGB", SIZE, "white")
        painter = ImageDraw.Draw(image)
        self.front_screen().draw(painter)
        if self.is_panel_open:
            painter.rectangle((920, 40, 1380, 420), "#eeeeee")
            left, right, height = self.SLIDER
            part = int(self.values["Lautstärke"].split()[0]) / 100
            painter.rectangle((left, height - 3, right, height + 3), "#bbbbbb")
            painter.rectangle((left, height - 3, left + part * (right - left), height + 3), "blue")
            for label, (name, top) in self.SWITCHES.items():
                painter.text((960, top), label, "black", FONT)
                colour = "blue" if self.values[name] == "an" else "#bbbbbb"
                painter.rectangle((1280, top, 1330, top + 24), colour)
        data = io.BytesIO()
        image.save(data, "PNG")
        return data.getvalue()

    # Instead of the real computer

    def _gio(self, kind: str, *arguments: str) -> None:
        if kind == "launch":
            app = next(a for a in APPS if str(a.file) == arguments[0])
            self.open(app, *arguments[1:2])
        elif "://" in arguments[0]:
            self.open(FIREFOX, arguments[0])
        else:
            path = Path(arguments[0])
            self.open(FILES if path.is_dir() else EDITOR, arguments[0])

    def _measured(self, name: str = "") -> dict[str, str]:
        return {name: self.values.get(name, "")} if name else dict(self.values)

    def _is_running(self, app: App) -> bool:
        return any(w["app_id"] == app.id for w in self.windows_open or [])

    @contextmanager
    def in_place(self) -> Generator[None]:
        """Everything with which CGD would otherwise reach the programs of this computer."""

        def installed(hidden: str = "") -> Iterator[App]:
            return iter(APPS)

        def shortcut_for(name: Any, known: tuple[str, ...]) -> str:
            return USUAL[name]

        def silent(*command: str) -> str:
            return ""

        waits = dict.fromkeys(
            ("SETTLE_SECONDS", "REACT_SECONDS", "HOVER_SECONDS", "LOADING_SECONDS"), 0
        ) | {"STEADY_SECONDS": 0.02, "MEASURE_SECONDS": 0.02, "TAB_SECONDS": 0.05,
             "START_SECONDS": 2, "PANEL_SECONDS": 1, "LOAD_SECONDS": 1}  # fmt: skip
        instead: dict[Any, dict[str, Any]] = {
            desktop: {
                "installed": installed, "start": self.open, "_gio": self._gio,
                "_default_browser": lambda: FIREFOX.id,
            },
            control: {
                "installed": installed, "start": self.open, "is_running": self._is_running,
                "measured": self._measured, "_output": silent, "shortcut_for": shortcut_for,
                "shortcuts": lambda: {"super+s": Shortcut("toggle-quick-settings")}, **waits,
            },
        }  # fmt: skip
        with ExitStack() as stack:
            for module, parts in instead.items():
                for name, part in parts.items():
                    stack.enter_context(patch.object(module, name, part))
            yield
