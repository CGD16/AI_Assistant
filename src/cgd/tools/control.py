"""Operates programs like a person: looks at the screen, uses mouse and keyboard, closes them."""

import os
import re
import shutil
import subprocess
import threading
import time
from collections import Counter
from collections.abc import Callable, Generator, Hashable, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field, replace
from datetime import datetime
from difflib import SequenceMatcher
from functools import partial
from itertools import count
from pathlib import Path
from typing import Annotated, Any, Literal, NamedTuple

from PIL import Image
from pydantic import AliasChoices, Field

from cgd.domain.briefing import only_reads_messages
from cgd.domain.desktop_settings import (
    PAGES,
    PANEL,
    SETTINGS,
    SHORTCUTS,
    SYSTEM,
    records_keys,
    shows_panel,
    takes_command,
)
from cgd.domain.errors import Interrupted, ToolError
from cgd.domain.grants import Grant
from cgd.domain.models import Action, Control, Origin, Risk, ToolCall, ToolOutput
from cgd.domain.overlays import Kind
from cgd.domain.unsaved import Question, loses, question_in
from cgd.domain.web_apps import KNOWN, WebApp, named
from cgd.policy.commands import is_final, looks_final
from cgd.policy.control import CLOSES, is_own, refusal
from cgd.policy.plugins import CONTROL, Plugins
from cgd.policy.secrets import is_secret_text, without_secrets
from cgd.tools import chats, window_extension
from cgd.tools.action_log import ActionLog
from cgd.tools.arguments import Arguments
from cgd.tools.desktop import (
    GENERIC,
    NOT_INSTALLED,
    App,
    OpenApp,
    application_of,
    find,
    identify,
    installed,
    missing_web_app,
    start,
    usual_browser,
)
from cgd.tools.device_state import (
    BRIGHTNESS,
    MICROPHONE,
    OF_KEY,
    VOLUME,
    changes,
    measured,
)
from cgd.tools.effects import (
    Attempts,
    Fingerprint,
    fingerprint,
    has_changed_at,
    has_reacted,
    is_changed_view,
    is_other_screen,
)
from cgd.tools.gnome import Steering
from cgd.tools.keys import KEYS, MEDIA, MODIFIERS, canonical
from cgd.tools.launching import (
    LAUNCH_SECONDS,
    Launch,
    OpenApps,
    ShowTab,
    start_all,
    wait_until,
)
from cgd.tools.overlays import Overlay, is_there, would_consent
from cgd.tools.overlays import find as find_overlay
from cgd.tools.reading import Collection, is_expander, moved, says
from cgd.tools.screen import Item, View, can_be_found, decode, differs, has_changed, letters, read
from cgd.tools.shortcuts import PANEL_KEYS, USUAL_PANEL_KEYS, shortcuts
from cgd.tools.tabs import (
    OFFICE,
    RETITLED,
    WRITTEN_IN,
    is_blank,
    is_secluded,
    shortcut,
    suitable,
)
from cgd.tools.targets import (
    contradiction,
    fits,
    is_mere_label,
    is_save_button,
    is_scrap,
    same_goal,
    says_saved,
)
from cgd.tools.title_bar import BAR, Button, find_button, free_spot
from cgd.tools.window_keys import Shortcut, menu_says, shortcut_for
from cgd.tools.windows import Box, Inventory, Layout, Size, Window, arranged, inventory

LEFT, RIGHT = 0x110, 0x111
VERTICAL = 0
SETTLE_SECONDS = 0.7  # until a program has reacted
REACT_SECONDS = 2.5  # at most, until something can be seen of an input
HOVER_SECONDS = 0.25  # until a program has highlighted what is under the pointer
CLOSE_SECONDS = 5
OWN = "CGD"
START_SECONDS = 8  # until the window of a program that was started is active
SWITCH_SECONDS = 2.5
LOAD_SECONDS = 10  # until the title of a web page is there
CLICKS_PER_GOAL = 3  # within one answer, except for entries of a list
SCROLLS = 10  # at most, to read or find one thing within one answer
LOADING_SECONDS = 1.0  # before the end of a page is taken for its end
SCROLLS_UP = 5  # of these
TABS = 15  # that are gone through to find one, for each way
TAB_SECONDS = 0.8  # until the title shows that the tab has changed
STEADY_SECONDS = 0.4  # that a window has to stay in front, and a picture the same
STEADY_AT_MOST = 5  # seconds to wait for that, as some pages never stand still
STRIP = 46  # height of the bar with the tabs; below, there may be bookmarks with the same names
CHAT_LOADS = 6  # times that WhatsApp is looked at until its list is there
NOTCHES = 4  # of the mouse wheel, before it is known how far they lead
MOST_NOTCHES = 15
PAGE = 0.5  # of the height of the picture, so that views overlap
EXPANSIONS = 5  # parts that are opened while reading
SEARCHES = 2  # without success, for the same program within one answer
SEARCH_SECONDS = 0.8  # before looking a second time for a slow result
# In the overview, as parts of the height: the search field ends above, and programs are the first
# results below.
RESULTS_BEGIN, RESULTS_END = 0.14, 0.6
ALIKE = 0.85  # a name may be read a little differently
# Then a program that is not open can still be started directly.
SEARCH_FAILED = frozenset(
    {
        "OVERVIEW_FAILED", "SEARCH_NO_MATCH", "SEARCH_AMBIGUOUS", "SEARCH_LIMIT",
    }
)  # fmt: skip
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
SEVERAL = "Mehrere Fenster erkennen"
ONLY_PROGRAMS = (
    "Nummern für Fenster gibt es ohne die Fensterliste nicht. Das hält dich nicht auf: "
    "switch_to_app, open_app und maximize_window gehen auch ohne sie, mit dem Namen des Programms, "
    "und press_keys mit super+left und super+right ordnet an. Nur um mehrere Fenster desselben "
    "Programms zu unterscheiden, muss der Nutzer unter „Einstellungen → Plugins“ bei „Mehrere "
    "Fenster erkennen“ auf „Einschalten“ klicken."
)
SIZES: dict[Size, str] = {"maximized": "maximiert", "full": "im Vollbild, F11 beendet es"}
TOGGLES = frozenset({"toggle-maximized", "toggle-fullscreen", "f11"})
OVERLAYS = 4  # banners and popups that are put away for one view, at most
OVERLAY_TRIES = 2  # for the same one within one answer
WAY_TRIES = 2  # for each way to reach or enlarge the same window within one answer
CLOSINGS = 10  # windows or programs that are closed within one answer, at most
MOUSE_TRIES = 2  # with the mouse, for the same keys within one answer
STAYS_SECONDS = 0.4  # that a window has to stay away
TOLD = 3  # texts that are named as new or gone after an input
# If these keys do nothing, the button that says the same is clicked, but never one that could
# send, buy or delete something. What a web page calls so is something else.
SAID_BY: dict[str, frozenset[str]] = {
    "ctrl+s": frozenset({"speichern", "sichern", "save"}),
    "ctrl+shift+s": frozenset({"speichernunter", "saveas"}),
    "ctrl+n": frozenset({"neu", "neuesdokument", "neuedatei", "new", "newdocument", "newfile"}),
    "ctrl+t": frozenset({"neuertab", "newtab"}),
    "ctrl+o": frozenset({"öffnen", "open", "dateiöffnen", "openfile"}),
    "ctrl+p": frozenset({"drucken", "print"}),
    "f2": frozenset({"umbenennen", "rename"}),
}
ENLARGES = frozenset({"alt+f10", "super+up"})
# After these, something has to be seen, also if the program needs a moment.
SHOWS = (SAID_BY.keys() | CLOSES | ENLARGES) - {"ctrl+s"}
BY_MOUSE = (
    "Nimm jetzt die Maus, ohne zu fragen: Suche in dieser neuen Ansicht das passende Menü, Feld, "
    "Symbol oder den Knopf und klicke es an (click, auch mit double oder button right für das "
    "Kontextmenü, oder drag). Höchstens zwei Versuche, dann ein anderer Weg."
)
SHOWN_MEDIA = {
    "volumeup": "Lauter", "volumedown": "Leiser", "mute": "Ton stumm", "micmute": "Mikrofon stumm",
    "brightnessup": "Heller", "brightnessdown": "Dunkler", "playpause": "Wiedergabe/Pause",
    "stop": "Wiedergabe stoppen", "next": "Nächster Titel", "previous": "Voriger Titel",
    "keyboardbrightnessup": "Tastatur heller", "keyboardbrightnessdown": "Tastatur dunkler",
}  # fmt: skip
# The quick settings, measured like windows from the upper right corner of the screen.
PANEL_SIZE = 520, 760
PANEL_SECONDS = 2.5
MEASURE_SECONDS = 1.2  # until a changed value can be read
ROW_EDGE = 12  # pixels that a switch may stand above or below the text of its row
SAME_SPOT = 4  # pixels that a button may move while the pointer goes there
ROTATIONS = 4  # windows that are visited with the switcher of GNOME, at most
ROTATE_SECONDS = 0.6
MENU_WAIT = 500  # milliseconds until the window menu is there
# F11 shows these in full screen. Elsewhere, it can mean anything.
FULLSCREENS = frozenset(
    {"WebBrowser", "Player", "Video", "AudioVideo", "Viewer", "TextEditor", "IDE"}
)
UNCLEAR = (
    "Ein Knopf zum Ablehnen ist nicht eindeutig zu erkennen. Siehst du ihn im Bild, klicke ihn "
    "einmal an. Stimme nie allen Cookies zu, sondern lass das Banner sonst stehen."
)
IN_SETTINGS = (
    "Prüfe im Bild, ob nur „Essenziell“ oder „Notwendig“ eingeschaltet ist. Nur dann klicke "
    "einmal auf „Auswahl speichern“. Ist das unklar, ändere nichts und sag es dem Nutzer."
)
ASKS_TO_SAVE: dict[Question, str] = {
    "unsaved": (
        "Achtung: Ein Programm fragt, ob etwas gespeichert werden soll. [UNSAVED_CHANGES] Verwirf "
        "nichts von dir aus. Hat der Nutzer gesagt, was damit geschehen soll, klicke genau das an. "
        "Gehört die Änderung zu deiner Aufgabe, speichere sie. Sonst klicke auf „Abbrechen“, lass "
        "das Fenster offen und frag den Nutzer: speichern oder verwerfen?"
    ),
    "running": (
        "Achtung: Ein Programm meldet, dass in diesem Fenster noch etwas läuft. [UNSAVED_CHANGES] "
        "Schließ es nicht von dir aus. Klicke auf „Abbrechen“ und frag den Nutzer."
    ),
}
BUTTONS: dict[Button, str] = {
    "minimize": "Minimieren", "maximize": "Maximieren", "close": "Schließen",
}  # fmt: skip
TELL_WAYS = (
    "Nenne dem Nutzer genau, was versucht wurde, statt GNOME oder Wayland pauschal die Schuld zu "
    "geben."
)
LISTED = 12  # windows that are named with every view of the screen
TITLE = 70  # characters of a title that are shown
WINDOWS_AT_ONCE = 6
IDLE_SECONDS = 120  # afterwards, the remote control is ended
OWN_CLICK_SECONDS = 2.0  # so long, a click in the window of CGD could be its own


APP = Field(
    max_length=100,
    description="The application to do this in. It is started or brought to the front first",
)


# Models often write "name", as for open_app and close_app.
OPEN_APP = Field(
    max_length=100,
    description="Name of the open application",
    validation_alias=AliasChoices("app", "name"),
)


class InWindow(Arguments):
    window: Annotated[
        int | None,
        Field(ge=1, description="Number from list_windows. This window comes to the front first"),
    ] = None
    go_back: Annotated[
        bool, Field(description="Afterwards, return to the window that was in front before")
    ] = False


class LookAtScreen(InWindow):
    """Look at the user's screen: a picture and every text on it, with number and position.

    Call this before you click. Clicks, keys and typing also show the screen afterwards.
    """

    app: Annotated[str, APP] = ""


class ListWindows(Arguments):
    """List all open windows with number, application, title and workspace.

    Works in the background and changes nothing. Use it when several windows are involved, or to
    find a window that is covered, minimized or on another workspace.
    """


class FocusWindow(Arguments):
    """Bring one certain window to the front, by its number from list_windows."""

    window: Annotated[int, Field(ge=1)]


class ArrangeWindows(Arguments):
    """Place windows next to each other or in another way on the current workspace.

    The order of the numbers is from left to right and from top to bottom. "left" and "right" put
    a single window into that half of the screen.
    """

    windows: Annotated[list[int], Field(min_length=1, max_length=WINDOWS_AT_ONCE)]
    layout: Layout


class MaximizeWindow(Arguments):
    """Make a window as large as the screen, in every application.

    Brings the window to the front, tries all ways one after the other, and checks its size.
    Works without list_windows. Without app and window, it is the one that was used last.
    """

    app: Annotated[str, OPEN_APP] = ""
    window: Annotated[int | None, Field(ge=1, description="Number from list_windows")] = None
    fullscreen: Annotated[
        bool, Field(description="Only if the user asks for full screen, without any bars")
    ] = False


class Target(InWindow):
    """Something on the newest view that the mouse goes to."""

    view: Annotated[int, Field(ge=1, description="Number of the newest view (Ansicht)")]
    target: Annotated[
        str,
        Field(
            min_length=1,
            max_length=200,
            description="Always needed: the text exactly as in the list; with x, y what is there",
        ),
    ]
    goal: Annotated[
        str,
        Field(
            min_length=2,
            max_length=100,
            description="The one step this is for, such as: Endzeit ändern",
        ),
    ]
    number: Annotated[int | None, Field(ge=1)] = None
    x: Annotated[int | None, Field(ge=0, le=1000)] = None
    y: Annotated[int | None, Field(ge=0, le=1000)] = None


class Click(Target):
    """Click with the mouse on something you have seen on the screen, in any application.

    Always give view, target and goal. If the text is there several times, add number from the
    same list. For symbols without text, add x and y in the picture from 0 to 1000 (from left to
    right, from top to bottom). To click in a certain window, call look_at_screen with window first.
    """

    button: Literal["left", "right"] = "left"
    double: bool = False


class Drag(Target):
    """Hold the left mouse button on something, and let it go at another place of the same window.

    For sliders, dividers, entries that are put in another order or folder, and for marking text.
    The beginning is given as for click, the end as to_target, or with to_x and to_y.
    """

    to_target: Annotated[
        str,
        Field(
            max_length=200,
            description="Text where it ends, exactly as in the list; not needed with to_x, to_y",
        ),
    ] = ""
    to_x: Annotated[int | None, Field(ge=0, le=1000)] = None
    to_y: Annotated[int | None, Field(ge=0, le=1000)] = None

    @property
    def end(self) -> Target:
        x, y = self.to_x, self.to_y
        name = self.to_target.strip() or "Ziel"
        return Target(view=self.view, target=name, goal=self.goal, x=x, y=y)


class Scroll(InWindow):
    """Scroll the page or list in the middle of the window, or of the screen."""

    direction: Literal["down", "up"]
    steps: Annotated[int, Field(ge=1, le=30)] = 5


class ReadAll(InWindow):
    """Read everything in a window at once, also what is above, below or folded in.

    Scrolls by itself, opens "Mehr anzeigen" and the like, and returns all texts together. Use it
    without asking whenever a question is about contents that may not fit on the screen, such as
    appointments, mails, documents, lists or logs, or when something cannot be found in the view.
    """

    app: Annotated[str, APP] = ""
    until: Annotated[
        str,
        Field(max_length=100, description="Stop as soon as this text is visible, to click on it"),
    ] = ""
    from_here: Annotated[
        bool, Field(description="Only downwards, for example in a chat or a feed without end")
    ] = False
    next_page: Annotated[
        Literal["", "n", "j", "pagedown", "ctrl+pagedown"],
        Field(
            description="Only for a calendar: the key that shows the next week or month, in Google "
            "Kalender n. That page is read as well"
        ),
    ] = ""


class CheckMessages(Arguments):
    """Read the unread WhatsApp messages of today from the list of chats.

    WhatsApp has to be open, so call open_app first. No chat is opened, so nothing is marked as
    read. Use it for questions about new or missed messages.
    """


class OpenSettings(Arguments):
    """Open the quick settings or a page of the GNOME settings, and show it.

    "quick" is the system panel at the top right: volume, microphone, brightness, Wi-Fi,
    Bluetooth, power mode, night light, dark style, do not disturb. "shortcuts" lists all keyboard
    shortcuts, where they can be changed and added. Then go on with click, drag and press_keys.
    """

    page: Literal[
        "quick", "sound", "display", "network", "wifi", "bluetooth", "power", "keyboard",
        "shortcuts", "mouse", "appearance", "notifications", "date_time", "default_apps",
        "accessibility", "multitasking", "language", "search", "printers", "color", "privacy",
        "system",
    ]  # fmt: skip


class PressKeys(InWindow):
    """Press a key or a shortcut in an application, such as "ctrl+t", "ctrl+s", "tab", "escape".

    Useful: ctrl+n new document, ctrl+t new tab, ctrl+l address bar, ctrl+s save, ctrl+c copy,
    ctrl+v paste. Without app, also for the whole computer: volumeup, volumedown, mute, micmute,
    brightnessup, brightnessdown, playpause, next, previous. The result says the measured value.
    """

    keys: Annotated[str, Field(min_length=1, max_length=40)]
    app: Annotated[str, APP] = ""
    times: Annotated[int, Field(ge=1, le=20)] = 1


class TypeText(InWindow):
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
    """Close an application normally, as with its close button. Runs at once, without a question.

    With window instead of name, only this one window is closed. Only for what the user wants
    closed, or what you have opened yourself and no longer need. The program can still ask whether
    to save.
    """

    name: Annotated[str, Field(max_length=100)] = ""
    window: Annotated[int | None, Field(ge=1, description="Number from list_windows")] = None


class WindowButton(Arguments):
    """Click a button in the title bar of a window: minimize (_), maximize (□) or close (×).

    Finds the symbol on a fresh picture and clicks it, never at an old place. If it is not to be
    seen, another way with the same effect is used. Without app and window, it is the window that
    was used last. For close, the same rules apply as for close_app.
    """

    button: Button
    app: Annotated[str, OPEN_APP] = ""
    window: Annotated[int | None, Field(ge=1, description="Number from list_windows")] = None


Steps = (
    LookAtScreen
    | Click
    | Drag
    | Scroll
    | ReadAll
    | CheckMessages
    | PressKeys
    | TypeText
    | EnterPassword
    | SwitchToApp
    | CloseApp
    | ListWindows
    | FocusWindow
    | ArrangeWindows
    | MaximizeWindow
    | WindowButton
    | OpenSettings
    | OpenApp
)
STEPS = (
    LookAtScreen, Click, Drag, Scroll, ReadAll, PressKeys, TypeText, EnterPassword, SwitchToApp,
    CloseApp, ListWindows, FocusWindow, ArrangeWindows, MaximizeWindow,
    WindowButton, CheckMessages, OpenSettings,
)  # fmt: skip


class Front(NamedTuple):
    """The active window."""

    app: str = ""  # as the user knows it; empty: unknown
    title: str = ""
    plugin: str = ""
    is_password: bool = False  # the cursor is in a password field
    window_id: int = 0
    workspace: int = 0


class _Meaning(NamedTuple):
    """What a shortcut does outside of the program in front."""

    triggers: str
    name: str = ""
    runs: str = ""
    is_global: bool = False


class Spot(NamedTuple):
    """Where a click goes on the picture."""

    x: int
    y: int
    label: str = ""  # the text that is there
    is_entry: bool = False  # of a list, for example an e-mail


class Check(NamedTuple):
    """Something that mouse and keyboard control needs."""

    name: str
    is_met: bool
    hint: str
    fix: Literal["", "windows", "extension"] = ""  # what a click of the user turns on


READING_STILL = 8  # pixels, below which a view has not moved
SAME_AREA = 200  # pixels
POINTING = 2  # events at the beginning of a click that only move the pointer
# If these change nothing, they did not arrive. Of others, such as Ctrl+C, nothing can be seen.
MOVING_KEYS = frozenset(
    {"enter", "space", "up", "down", "left", "right", "pageup", "pagedown", "home", "end"}
)
LAYOUTS: dict[Layout, str] = {
    "side_by_side": "Nebeneinander anordnen", "stacked": "Übereinander anordnen",
    "grid": "Im Raster anordnen", "left": "In die linke Hälfte", "right": "In die rechte Hälfte",
    "maximize": "Maximieren", "minimize": "Minimieren",
}  # fmt: skip
MARKS = re.compile(r"^(?:[\s*●•]|\(\d+\+?\))+|[\s*●•]+$")
OFF_BY = 60  # pixels
CHANGED = "Das Fenster hat gewechselt. Eingegeben wurde nichts. Sieh erst neu hin."
ELSEWHERE = (
    "Es liegt auf einem Bildschirm, den CGD nicht sieht. arrange_windows holt es auf den geteilten."
)


@dataclass
class _Reading:
    """How far reading a whole window has come."""

    view: View
    rows: Collection
    until: str
    limit: int
    notches: int = field(default_factory=lambda: NOTCHES)
    speed: float = 0  # pixels for each notch
    scrolls: int = 0
    expanded: int = 0
    is_at_end: bool = False
    has_top: bool = False
    is_sensitive: bool = False
    stopped: str = ""
    tried: set[tuple[str, int]] = field(default_factory=set[tuple[str, int]])

    def show(self, view: View) -> None:
        self.is_sensitive |= self.view.is_sensitive
        self.view = view

    def stop(self, reason: str) -> None:
        self.stopped = reason

    @property
    def is_found(self) -> bool:
        return bool(self.until) and any(says(i.text, self.until) for i in self.view.items)

    @property
    def is_over(self) -> bool:
        return self.is_at_end or self.is_found or bool(self.stopped)

    @property
    def is_complete(self) -> bool:
        return self.is_at_end and not self.stopped

    @property
    def reason(self) -> str:
        if self.stopped:
            return self.stopped
        if self.rows.is_empty:
            return "Es ist kein Text zu erkennen."
        begin = "vom Anfang" if self.has_top else "ab der ersten gelesenen Stelle"
        return f"Gelesen {begin} bis zum Ende. Gescrollt wurde die Mitte des Fensters."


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
        # Inputs in a row without any visible effect, for the mouse and for the keyboard.
        self._futile = Counter[Literal["mouse", "keyboard"]]()
        self._minimized: dict[str, int] = {}  # programs and windows put away in this turn
        self._print: Fingerprint | None = None  # of the screen as it was seen last
        self._attempts = Attempts()
        self._scrolls = Counter[Hashable]()  # for each thing that was read in this turn
        self._thorough: View | None = None  # the newest view, read once more with small texts
        self._missing = set[str]()  # not found on it
        self._next_snapshot = count(1)
        self._snapshot = 0  # number of the newest view; clicks have to name it
        self._goals: list[str] = []  # what the clicks of this turn were for, one entry each
        self._saved_goals: list[str] = []  # those before something was saved
        self._is_unmoved = False  # the picture, when a silent program was brought up
        self._last_app: App | None = None  # the program that was seen or operated last
        self._tabs: dict[str, str] = {}  # programs whose open tab the model knows, with its title
        self._opened = set[str]()  # programs that were opened for the request of this turn
        self._has_panel = False  # the quick settings are open, and CGD has opened them
        self._commands = set[str]()  # of shortcuts, which the user has seen or said
        self._launched = set[str]()  # programs started in this turn that may still be loading
        # Web applications with a tab that may be hidden, with their browser, from left to right.
        self._known_tabs: dict[str, str] = {}
        self._searches = Counter[str]()  # without success, for each program in this turn
        self._tries = Counter[tuple[str, Hashable]]()  # of each way to a window in this turn
        self._asks: Question = ""  # what a program asks on the newest view
        self._asking = ""  # the program that was in front then
        self._request = ""  # what the user wants in this turn
        self._interrupted_turn: int | None = None
        self._is_calendar = False  # what was read last
        self._must_look = False  # before going on with what was interrupted
        self._last_use = float("-inf")
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._own_focus = set[object]()
        self._seen = Inventory()  # the windows on the picture that belongs to the view
        self._numbers: dict[int, int] = {}  # short ones for the model, never used again
        self._next_number = count(1)
        self._apps: dict[tuple[str, str, int], App | None] = {}  # looking them up is slow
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
                return self._prepare_closing(call, arguments)
            case SwitchToApp():
                app, window = self._to_switch_to(arguments.name)
                wanted = self._meant(Control("switch", app.name), window)
                title = f"Wechseln zu: {wanted.place or app.name}"
                return Action(call, Risk.REVERSIBLE, title, control=wanted, plugin=app.plugin)
            case OpenApp():
                app = find(arguments.name)
                wanted = Control("switch", app.name)
                if self._plugins.is_on(CONTROL):
                    plan, window, _ = self._plan(app, arguments.new)
                    if plan != "window":
                        wanted = self._meant(wanted, window or self._window_of(app))
                more = {"tab": ", neuer Tab", "window": ", neues Fenster"}.get(arguments.new, "")
                title = f"Programm öffnen: {app.name}{more}"
                return Action(call, Risk.REVERSIBLE, title, control=wanted, plugin=app.plugin)
            case OpenSettings():
                if arguments.page == "quick":
                    wanted = Control("switch", PANEL)
                    return Action(call, Risk.REVERSIBLE, "Systempanel öffnen", control=wanted)
                app = _settings()
                title = f"Einstellungen öffnen: {arguments.page}"
                wanted = Control("switch", app.name)
                return Action(call, Risk.REVERSIBLE, title, control=wanted, plugin=app.plugin)
            case ListWindows():
                title = "Offene Fenster auflisten"
                return Action(call, Risk.READ, title, control=Control("list"))
            case FocusWindow():
                if not self._plugins.is_on(CONTROL):
                    title = "Zu einem Fenster wechseln"
                    return Action(call, Risk.REVERSIBLE, title, control=Control("switch"))
                window = self._numbered(arguments.window)
                wanted = self._meant(Control("switch", window.app), window)
                title = f"Wechseln zu: {wanted.place}"
                return Action(call, Risk.REVERSIBLE, title, control=wanted, plugin=window.plugin)
            case ArrangeWindows():
                return self._prepare_arranging(call, arguments)
            case MaximizeWindow():
                title = "Vollbild" if arguments.fullscreen else "Maximieren"
                return self._prepare_window(call, arguments, title, "arrange")
            case WindowButton():
                title = f"Knopf „{BUTTONS[arguments.button]}“ in der Titelleiste"
                kind = "close" if arguments.button == "close" else "arrange"
                return self._prepare_window(call, arguments, title, kind)
            case Target() if app := self._instead_of_own():
                wanted = Control("switch", app.name)
                title = f"Wechseln zu: {app.name}, statt in CGD zu klicken"
                return Action(call, Risk.REVERSIBLE, title, control=wanted, plugin=app.plugin)
            case _:
                return self._prepare_step(call, arguments)

    def _instead_of_own(self) -> App | None:
        """Where a click belongs if the window of CGD is in front, which is never clicked."""
        if not self._plugins.is_on(CONTROL) or self._inventory().is_complete:
            return None  # with all windows known, the one under the click counts
        front = self._focus()
        return (self._chosen or self._last_app) if is_own(front.app, front.title) else None

    def _to_switch_to(self, name: str) -> tuple[App, Window | None]:
        """By the name of the program, or else by the title of a window."""
        try:
            app = find(name)
            return app, self._window_of(app)
        except ToolError as e:
            if e.code != NOT_INSTALLED or not self._plugins.is_on(CONTROL):
                raise
            title = name.strip().casefold()
            hits = [
                (app, w)
                for w in self._inventory().windows
                if w.id and not self._hides(w) and title in w.title.casefold()
                if (app := identify(w.app, 0))
            ]
            if len(hits) != 1:
                raise
            return hits[0]

    def _prepare_window(
        self,
        call: ToolCall,
        arguments: MaximizeWindow | WindowButton,
        title: str,
        kind: Literal["arrange", "close"],
    ) -> Action:
        risk = Risk.DESTRUCTIVE if kind == "close" else Risk.REVERSIBLE
        if not self._plugins.is_on(CONTROL):
            return Action(call, risk, title, control=Control(kind))
        app = find(arguments.app) if arguments.app else None
        if arguments.window is not None:
            window = self._numbered(arguments.window)
        elif app:
            window = self._window_of(app)
        else:
            others = (w for w in self._inventory().windows if not is_own(w.app, w.title))
            window = next((w for w in others if w.id and not w.parent), None)
            app = None if window else self._chosen or self._last_app
        if window is None and app is None:
            raise ToolError("Nenne das Programm mit app.", "INVALID_ARGUMENTS")
        if window is None and app and not self._has_window(app):
            raise ToolError(
                f"{app.name} ist nicht offen. Öffne es zuerst mit open_app.", "WINDOW_MISSING"
            )
        name = window.app if window else app.name if app else ""
        plugin = window.plugin if window else app.plugin if app else ""
        text = window.title if window else ""
        others = ((name, text),) if kind == "arrange" else ()
        wanted = self._meant(Control(kind, name, text, windows=others), window)
        title = f"{title}: {wanted.place or name}"
        return Action(call, risk, title, control=wanted, plugin=plugin)

    def _prepare_closing(self, call: ToolCall, arguments: CloseApp) -> Action:
        if arguments.window is not None:
            if not self._plugins.is_on(CONTROL):
                title = "Ein Fenster schließen"
                return Action(call, Risk.DESTRUCTIVE, title, control=Control("close"))
            window = self._numbered(arguments.window)
            wanted = self._meant(Control("close", window.app), window)
            title = f"Fenster schließen: {wanted.place}"
            return Action(call, Risk.DESTRUCTIVE, title, control=wanted, plugin=window.plugin)
        if not arguments.name.strip():
            raise ToolError("Gib name oder window an.")
        app = find(arguments.name)
        if not is_running(app):
            raise ToolError(f"{app.name} läuft gerade nicht.")
        title = f"Programm schließen: {app.name}"
        needs_input, private = not _can_quit(app), ""
        if self._plugins.is_on(CONTROL):
            found = self._inventory()
            windows = found.of(app.name) if found.is_complete else []
            if len(windows) > 1:
                title += f" (alle {len(windows)} Fenster)"
            # Its windows can ask whether to save. The message to the program may not do that.
            needs_input |= bool(windows) or not found.is_complete
            looks = (Control("look", w.app, w.title) for w in windows)
            private = next((look.window for look in looks if refusal(look)), "")
        wanted = Control("close", app.name, private, needs_input=needs_input)
        return Action(call, Risk.DESTRUCTIVE, title, control=wanted, plugin=app.plugin)

    def _prepare_arranging(self, call: ToolCall, arguments: ArrangeWindows) -> Action:
        name = LAYOUTS[arguments.layout]
        if not self._plugins.is_on(CONTROL):
            return Action(call, Risk.REVERSIBLE, name, control=Control("arrange"))
        numbers = list(dict.fromkeys(arguments.windows))
        if arguments.layout in ("left", "right") and len(numbers) > 1:
            raise ToolError("left und right gelten für ein einzelnes Fenster. Nimm side_by_side.")
        found = self._inventory()
        windows = [self._numbered(number, found) for number in numbers]
        places = [self._place(w.app, w.title, w.plugin, w.workspace) for w in windows]
        wanted = Control(
            "arrange", windows=tuple((w.app, w.title) for w in windows), place=", ".join(places)
        )
        plugins = [w.plugin for w in windows]
        plugin = next((p for p in plugins if not self._plugins.is_on(p)), plugins[0])
        title = f"{name}: {wanted.place}"
        return Action(call, Risk.REVERSIBLE, title, control=wanted, plugin=plugin)

    def _prepare_step(
        self,
        call: ToolCall,
        arguments: LookAtScreen
        | Click
        | Drag
        | Scroll
        | ReadAll
        | CheckMessages
        | PressKeys
        | TypeText
        | EnterPassword,
    ) -> Action:
        kind, title, text, detail = self._describe(arguments)
        meaning = None
        if isinstance(arguments, PressKeys) and self._plugins.is_on(CONTROL):
            meaning = None if self._records() else self._meaning(text)
        if isinstance(arguments, PressKeys) and (text in MEDIA or (meaning and meaning.is_global)):
            runs, triggers = (meaning.runs, meaning.triggers) if meaning else ("", "")
            title += f" ({meaning.name})" if meaning and meaning.name else ""
            wanted = Control("keys", SYSTEM, text=text, runs=runs, triggers=triggers)
            return Action(call, Risk.REVERSIBLE, title, control=wanted)
        is_entry = consents = could_lose = False
        asks = self._asks if self._view else ""
        if isinstance(arguments, Target) and self._plugins.is_on(CONTROL):
            spot = self._spot(arguments)
            is_entry = isinstance(arguments, Click) and arguments.button == "left" and spot.is_entry
            could_lose = loses(asks, spot.label, arguments.target)
            if view := self._view:
                texts = spot.label, arguments.target
                consents = would_consent(view.items, view.size, (spot.x, spot.y), *texts)
        app, window, plugin, is_password = "", "", "", False
        window_id = workspace = 0
        named = getattr(arguments, "app", "")
        hidden = self._hidden_tab(arguments)
        target = hidden[1] if hidden else self._program(named) if named else None
        meant: Window | None = None
        if self._plugins.is_on(CONTROL):  # otherwise, not even the active window is looked at
            app, window, plugin, is_password, window_id, workspace = self._focus()
            meant = self._aimed_at(arguments, target)
            if isinstance(arguments, EnterPassword) and not is_password:
                raise ToolError(
                    "Es ist kein Passwortfeld zu erkennen, in dem der Cursor steht. Bitte den "
                    "Nutzer, das Passwort selbst einzugeben."
                )
            if meant and meant.id != window_id:
                app, window, plugin, is_password = meant.app, meant.title, meant.plugin, False
                window_id, workspace = meant.id, meant.workspace
            elif target and app != target.name:
                # It does not matter what is in front now, except if the target does not tell.
                is_unsure = not app and self._chosen == target
                app, window, is_password = "" if is_unsure else target.name, "", False
                window_id = workspace = 0
        if hidden:  # what is in front of it now does not matter
            app, window, is_password = hidden[1].name, hidden[0].name, False
        if target:
            app = app if self._plugins.is_on(CONTROL) else target.name
            plugin = target.plugin
        place = self._place(app, window, plugin, workspace) if app else ""
        if name := place or (target.name if target else ""):
            title += f" in {name}"
        program = target or identify(app, 0)
        is_settings = program is not None and program.id == SETTINGS
        records = is_settings and isinstance(arguments, PressKeys) and self._records()
        if records and (bound := shortcuts().get(text)) and not bound.command:
            meaning = _Meaning(bound.action)
        wanted = Control(
            kind,
            app,
            window,
            text,
            is_password,
            triggers=meaning.triggers if meaning else "",
            is_settings=is_settings,
            beside=self._beside(arguments) if is_settings else "",
            becomes_command=is_settings and self._becomes_command(arguments, app),
            records=records,
            enters=isinstance(arguments, TypeText) and arguments.then_press == "enter",
            stays_local=bool(app) and _stays_local(program),
            assumed=self._chosen.name if self._chosen and not app else "",
            window_id=window_id,
            place=place,
            is_entry=is_entry,
            consents=consents,
            is_drag=isinstance(arguments, Drag),
            asks_to_save=bool(asks) and app in ("", self._asking),
            loses=could_lose,
        )
        is_on = self._plugins.is_on(CONTROL) and self._plugins.is_on(plugin or CONTROL)
        if target and is_on and _writes_over(arguments, target) and not is_secret_text(text):
            self._check_tab(wanted, target)  # before anybody is asked for permission
        risk = Risk.READ if kind == "look" else Risk.REVERSIBLE
        return Action(call, risk, title, detail, control=wanted, plugin=plugin)

    def _describe(self, arguments: Steps) -> tuple[Any, str, str, str]:
        match arguments:
            case Click():
                _check_click(arguments)
                if not self._plugins.is_on(CONTROL):
                    return "click", "Mausklick", "", ""
                label = self._spot(arguments).label
                target = without_secrets(arguments.target)
                name = {"left": "Klick", "right": "Rechtsklick"}[arguments.button]
                name = "Doppelklick" if arguments.double else name
                goal = without_secrets(arguments.goal)
                title = f"{name} auf „{label or target}“ für „{goal}“"
                return "click", title, f"{label}\n{target}", ""
            case Drag():
                for part in (arguments, arguments.end):
                    _check_click(part)
                if not self._plugins.is_on(CONTROL):
                    return "click", "Ziehen mit der Maus", "", ""
                labels = [self._spot(part).label for part in (arguments, arguments.end)]
                names = [arguments.target, arguments.end.target]
                begin, end = (without_secrets(a or b) for a, b in zip(labels, names, strict=True))
                goal = without_secrets(arguments.goal)
                title = f"Ziehen von „{begin}“ nach „{end}“ für „{goal}“"
                return "click", title, "\n".join([*labels, *names]), ""
            case Scroll():
                way = {"down": "unten", "up": "oben"}[arguments.direction]
                return "scroll", f"Nach {way} scrollen", "", ""
            case ReadAll():
                goal = without_secrets(arguments.until)
                return "scroll", f"Suchen: „{goal}“" if goal else "Alles lesen", "", ""
            case CheckMessages():
                return "scroll", "Ungelesene Nachrichten in der Chatliste lesen", "", ""
            case PressKeys():
                keys = canonical(arguments.keys)
                if keys in CLOSES and arguments.times > 1:
                    raise ToolError(
                        "Fenster werden einzeln geschlossen, damit nichts anderes getroffen wird. "
                        "Nimm close_app.",
                        "INVALID_ARGUMENTS",
                    )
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

    def _meaning(self, keys: str) -> "_Meaning | None":
        """What GNOME does for a shortcut, whatever is in front."""
        if "+" not in keys or (found := shortcuts().get(keys)) is None:
            return None
        if not found.command:
            return _Meaning(found.action, is_global=found.action == PANEL_KEYS)
        command = found.command.strip()
        is_known = command in self._commands and not (is_final(command) or looks_final(command))
        name = without_secrets(found.action)[:60]
        if is_known or _only_opens(command):
            return _Meaning("own", name=name, is_global=True)
        return _Meaning("", name=name, runs=without_secrets(command)[:300], is_global=True)

    def _records(self) -> bool:
        """Whether the settings are in front and wait for the keys of a new shortcut."""
        if self._view is None or not records_keys(i.text for i in self._view.items):
            return False
        app = identify(self._asking, 0)
        return app is not None and app.id == SETTINGS

    def _becomes_command(self, arguments: Steps, app: str) -> bool:
        if not isinstance(arguments, TypeText) or not self._plugins.is_on(CONTROL):
            return False
        if self._view is None or self._asking != app:
            raise ToolError(
                "Noch nicht eingegeben: Sieh zuerst mit look_at_screen nach, was die Einstellungen "
                "gerade zeigen und wohin der Text geht.",
                "LOOK_FIRST",
            )
        return _can_run(arguments.text) and takes_command(i.text for i in self._view.items)

    def _beside(self, arguments: Steps) -> str:
        """Which row a switch without a text belongs to."""
        if not isinstance(arguments, Target) or self._view is None:
            return ""
        spot = self._spot(arguments)
        if spot.label:
            return ""
        return "\n".join(
            i.text
            for i in self._view.items
            if i.top - ROW_EDGE <= spot.y <= i.bottom + ROW_EDGE and i.centre[0] < spot.x
        )

    def _focus(self) -> Front:
        if self._own_focus:
            return Front(OWN, OWN)  # what was chosen comes back after an approval
        found = self._steering.focus()
        if self._has_panel:
            # Questions of the system also belong to the shell, but these are not the panel.
            if found["app"] == "gnome-shell" and (
                found["is_password"] or self._inventory().is_complete
            ):
                self._has_panel = False
            else:
                return Front(PANEL, "Schnelleinstellungen")
        if not found["app"]:
            return Front(plugin=self._chosen.plugin if self._chosen else "")
        app = None if found.get("is_desktop") else self._app(found)
        name = app.name if app else found["app"]
        if not is_own(name, found["title"]):
            self._chosen = None  # in front of CGD, the user only answers a question
        return Front(
            name, found["title"], app.plugin if app else "apps", found["is_password"],
            found.get("id", 0), found.get("workspace", 0),
        )  # fmt: skip

    def _app(self, found: Mapping[str, Any]) -> App | None:
        """The program of a window, by what GNOME or the program itself says."""
        key = found.get("app_id", ""), found["app"], found["pid"]
        if key not in self._apps:
            app = identify(key[0], 0) if key[0] else None
            self._apps[key] = app or identify(key[1], key[2])
        return self._apps[key]

    # Windows

    def _inventory(self) -> Inventory:
        """All windows as they are now, or what is known without the extension."""

        def window(found: Mapping[str, Any]) -> Window:
            app = self._app(found)
            left, top, width, height = found.get("box", (0, 0, 0, 0))
            return Window(
                found.get("id", 0),
                app.name if app else found["app"],
                found["title"],
                app.plugin if app else "apps",
                parent=found.get("parent", 0),
                workspace=found.get("workspace", 0),
                monitor=found.get("monitor", 0),
                box=(left, top, width, height),
                layer=found.get("layer", 0),
                is_active=found["is_active"],
                is_minimized=found.get("is_minimized", False),
                is_shown=found.get("is_shown", False),
            )

        return inventory(self._steering.windows(), window)

    def _number(self, window: Window) -> int:
        if window.id not in self._numbers:
            self._numbers[window.id] = next(self._next_number)
        return self._numbers[window.id]

    def _numbered(self, number: int, found: Inventory | None = None) -> Window:
        found = found or self._inventory()
        if not found.is_complete:
            raise ToolError(ONLY_PROGRAMS, "MULTI_WINDOW_UNSUPPORTED")
        for window in found.windows:
            if self._numbers.get(window.id) == number:
                return window
        raise ToolError(
            f"Das Fenster {number} gibt es nicht oder nicht mehr. Rufe list_windows auf.",
            "WINDOW_GONE",
        )

    def _window_of(self, app: App) -> Window | None:
        """The window of a program that the user has used last."""
        if not self._plugins.is_on(CONTROL):
            return None
        found = self._inventory()
        return next(iter(found.of(app.name)), None) if found.is_complete else None

    def _aimed_at(self, arguments: Steps, app: App | None) -> Window | None:
        """The window that a call means, if it is not simply the one in front."""
        if isinstance(arguments, CheckMessages):
            return self._window_of(app) if app else self._messenger()
        number = getattr(arguments, "window", None)
        window = self._numbered(number) if number is not None else None
        if window and app and window.app != app.name:
            raise ToolError(f"Das Fenster {number} gehört zu {window.app}, nicht zu {app.name}.")
        if isinstance(arguments, Target):
            spot = self._spot(arguments)
            hit = self._hit(self._seen, spot.x, spot.y)
            if isinstance(arguments, Drag):
                end = self._spot(arguments.end)
                other = self._hit(self._seen, end.x, end.y)
                if (hit.id if hit else 0) != (other.id if other else 0):
                    raise ToolError(
                        "Nicht gezogen: Anfang und Ende liegen in verschiedenen Fenstern. Gezogen "
                        "wird nur innerhalb eines Fensters. Für Dateien nimm move_path.",
                        "INVALID_ARGUMENTS",
                    )
            if window and (hit is None or hit.id != window.id):
                raise ToolError(
                    f"An dieser Stelle ist das Fenster {number} auf dem letzten Bild nicht. Rufe "
                    f"zuerst look_at_screen mit window={number} auf."
                )
            return hit
        return window or (self._window_of(app) if app else None)

    def _messenger(self) -> Window | None:
        """The window that shows WhatsApp, as a program or in the visible tab of a browser."""
        front = self._focus()
        if self._shows_whatsapp(front.app, front.title):
            return self._inventory().get(front.window_id)
        for window in self._inventory().windows:
            is_it = window.id and self._shows_whatsapp(window.app, window.title)
            if is_it and not self._hides(window):
                return window
        if not front.app or not front.title:
            return None  # it does not tell, so its contents decide
        raise ToolError(
            "WhatsApp ist nicht zu sehen. Öffne es zuerst mit open_app, name „WhatsApp“.",
            "WINDOW_MISSING",
        )

    def _hidden_tab(self, arguments: Steps) -> tuple[WebApp, App] | None:
        """The web application that is to be read, if it has a tab but is not in front."""
        if not self._plugins.is_on(CONTROL):
            return None
        if isinstance(arguments, CheckMessages):
            service = named("WhatsApp")
            if any(self._shows_whatsapp(w.app, w.title) for w in self._inventory().windows):
                return None
        elif isinstance(arguments, ReadAll | LookAtScreen) and arguments.app:
            service = missing_web_app(arguments.app)
        else:
            return None
        browser = self._named_browser(self._known_tabs.get(service.name, "")) if service else None
        if service is None or browser is None or not self._has_window(browser):
            return None
        front = self._focus()
        is_there = front.app == browser.name and service.is_in(
            _without_browser(front.title, browser)
        )
        return None if is_there else (service, browser)

    def _program(self, name: str) -> App:
        """By name. A web application is the browser, if its page is in front."""
        try:
            return find(name)
        except ToolError:
            service = named(name) if self._plugins.is_on(CONTROL) else None
            front = self._focus()
            browser = self._named_browser(front.app)
            if service and browser and service.is_in(_without_browser(front.title, browser)):
                return browser
            raise

    def _shows_whatsapp(self, app: str, title: str) -> bool:
        if "whatsapp" in app.casefold():
            return True
        browser, service = self._named_browser(app), named("WhatsApp")
        assert service
        return browser is not None and service.is_in(_without_browser(title, browser))

    def _hit(self, windows: Inventory, x: int, y: int) -> Window | None:
        """The window at a place of the picture. It need not be the one in front."""
        if self._view is None or self._has_panel:  # which lies above all windows
            return None
        width, height = self._view.size
        return windows.at((x + 0.5) / width, (y + 0.5) / height)

    def _meant(self, wanted: Control, window: Window | None) -> Control:
        if window is None:
            return wanted
        place = self._place(window.app, window.title, window.plugin, window.workspace)
        return replace(wanted, window=window.title, window_id=window.id, place=place)

    def _place(self, app: str, title: str, plugin: str, workspace: int) -> str:
        """Program, title and workspace, as the user sees them in questions and in the list."""
        # Without a grant: what is confidential does not belong into a list that is kept.
        text = app if self._is_private(app, title, plugin, None) else f"{app}{_quoted(title)}"
        return f"{text} (Arbeitsfläche {workspace})" if workspace else text

    def _is_private(self, app: str, title: str, plugin: str, grant: Grant | None) -> bool:
        is_off = bool(plugin) and not self._plugins.is_on(plugin)
        return is_off or refusal(Control("look", app, title), grant) is not None

    def _hides(self, window: Window) -> bool:
        return self._is_private(window.app, window.title, window.plugin, self._grant)

    def _opened_by_grant(self, found: Inventory) -> bool:
        """Whether a title is only told because the user has opened such data."""
        return any(
            not self._hides(w) and refusal(Control("look", w.app, w.title)) is not None
            for w in found.windows
        )

    def _list(self) -> ToolOutput:
        found = self._inventory()
        shown = [w for w in found.windows if not self._hides(w)]
        hidden = len(found.windows) - len(shown)
        if not found.is_complete:
            return self._list_programs(shown)
        lines = [
            f"{len(found.windows)} Fenster erkannt (multi_window_supported: true).",
            f"Aktive Arbeitsfläche: {found.workspace} von {found.workspaces}",
        ]
        for window in shown:
            left, top, width, height = window.box
            state = (
                "im Vordergrund"
                if window.is_active
                else "minimiert"
                if window.is_minimized
                else "auf einer anderen Arbeitsfläche"
                if not window.is_shown
                else "verdeckt"
                if found.is_covered(window)
                else "sichtbar"
            )
            lines.append(
                f"[{self._number(window)}] {window.app}{_quoted(window.title)}, "
                f"Arbeitsfläche {window.workspace}, Bildschirm {window.monitor}, {state}, "
                f"{width}×{height} bei ({left}, {top})"
            )
        if hidden:
            lines.append(f"Nicht gezeigt: {_hidden_windows(hidden)}.")
        is_sensitive = self._opened_by_grant(found)
        return ToolOutput("\n".join(lines), Origin.SCREEN, is_sensitive=is_sensitive)

    def _list_programs(self, told: Sequence[Window]) -> ToolOutput:
        """The best that is possible without the extension."""
        lines = ["GNOME verrät nicht alle Fenster (multi_window_supported: false)."]
        for window in told:
            state = ", im Vordergrund" if window.is_active else ""
            lines.append(f"- {window.app}{_quoted(window.title)}{state}")
        names = {w.app for w in told}
        units = {application_of(unit) for unit in _units()}
        others = sorted({a.name for a in installed() if a.id in units} - names, key=str.casefold)
        if others:
            lines.append(f"Laufen auch, sagen aber nichts über ihre Fenster: {', '.join(others)}")
        return ToolOutput("\n".join([*lines, ONLY_PROGRAMS]), Origin.SCREEN)

    def _overview(self, found: Inventory) -> str:
        """The open windows in short, so that the model always knows the current state."""
        shown = [w for w in found.windows if not self._hides(w)]
        if not found.is_complete or len(shown) < 2:
            return ""
        lines = [
            f"[{self._number(w)}] {w.app}{_quoted(w.title)}"
            + ("" if w.is_shown else f" (Arbeitsfläche {w.workspace})")
            for w in shown[:LISTED]
        ]
        more = f" und {len(shown) - LISTED} weitere" if len(shown) > LISTED else ""
        return f"Offene Fenster für window: {'; '.join(lines)}{more}\n"

    def _picture(self) -> tuple[Image.Image, Inventory]:
        """The shared screen, on which confidential windows are painted over."""
        before = self._inventory()
        image = decode(self._steering.frame())
        after = self._inventory()  # one of them could just have been moved or opened
        for found in (before, after):
            found.cover(image, self._hides)
        return image, after

    def _spot(self, arguments: Target) -> Spot:
        """The place on the newest picture. What contradicts itself is not clicked."""
        if (view := self._view) is None:
            message = "Rufe zuerst look_at_screen auf, um zu sehen, wohin du klickst."
            raise ToolError(message, "LOOK_FIRST")
        target = arguments.target.strip()
        if arguments.view != self._snapshot:
            raise ToolError(
                f"Nicht geklickt: Ansicht {arguments.view} ist veraltet, ihre Nummern und Stellen "
                f"gelten nicht mehr. Die neueste ist Ansicht {self._snapshot}. Suche das Ziel dort "
                "neu, statt die alte Nummer zu übernehmen. Liegt sie dir nicht vor, rufe "
                "look_at_screen auf.",
                "STALE_VIEW",
            )
        if arguments.number is not None:
            if arguments.number > len(view.items):
                raise ToolError(
                    f"Nicht geklickt: Ansicht {self._snapshot} hat nur {len(view.items)} Texte. "
                    f"Nummer {arguments.number} gibt es nicht. Nummern sind keine Koordinaten.",
                    "INVALID_NUMBER",
                )
            item = view.items[arguments.number - 1]
            x, y = item.centre
        elif arguments.x is not None and arguments.y is not None:
            width, height = view.size
            x, y = arguments.x * (width - 1) // 1000, arguments.y * (height - 1) // 1000
            item = view.item_at(x, y)
            if item and is_scrap(item):  # maybe a symbol that was read as a letter
                return Spot(x, y, item.text)
        else:
            item = self._found(view, target)
            x, y = item.centre
        if item is None:
            return Spot(x, y)
        # A symbol may stand beside a text, but nothing else may be meant on the text itself.
        is_inside = item.left <= x <= item.right and item.top <= y <= item.bottom
        others = [] if fits(item.text, target) else view.find(target)
        if others or (is_inside and not fits(item.text, target)):
            hint = f" Gemeint ist wohl: {_numbered(view, others)}" if others else ""
            raise ToolError(
                f"Nicht geklickt: Dort steht „{item.text}“, nicht „{target}“.{hint}",
                "TARGET_MISMATCH",
            )
        if is_inside and (why := contradiction(item.text, arguments.goal)):
            raise ToolError(
                f"Nicht geklickt: „{item.text}“ passt nicht zu „{arguments.goal}“. {why}",
                "TARGET_MISMATCH",
            )
        return Spot(x, y, item.text, view.is_entry(item))

    def _found(self, view: View, target: str) -> Item:
        found = view.find(target)
        if not found and (letters(target) or target) not in self._missing:
            found = self._read_again(view).find(target)
        if len(found) == 1:
            return found[0]
        if found:
            raise ToolError(
                f"Nicht geklickt: „{target}“ gibt es mehrmals. Nimm number: "
                f"{_numbered(self._view or view, found)}",
                "TARGET_AMBIGUOUS",
            )
        if (letters(target) or target) in self._missing:
            raise ToolError(
                f"Nicht geklickt: „{target}“ wurde auf genau diesem Bildschirm schon vergeblich "
                "gesucht. Rufe jetzt read_all mit until auf, oder nimm x und y mit target.",
                "REPEAT_BLOCKED",
            )
        self._missing.add(letters(target) or target)
        raise ToolError(
            f"Nicht geklickt: „{target}“ steht nicht in der neuesten Liste. Klicke nicht "
            "stattdessen auf etwas anderes. Siehst du es auf dem Bild, nimm x und y mit target als "
            "Beschreibung. Sonst rufe read_all mit until auf: Das scrollt, bis es zu sehen ist.",
            "TARGET_NOT_FOUND",
        )

    def _read_again(self, view: View) -> View:
        """Small texts, such as the days of a calendar, are easily missed on a large screen.

        What is found is added at the end of the view, so that the numbers stay valid.
        """
        if self._thorough is None:
            more = read(view.image, self._grant, thorough=True).items
            new = [i for i in more if not any(_overlap(i, old) for old in view.items)]
            self._view = self._thorough = replace(view, items=(*view.items, *new))
        return self._thorough

    # Carrying out

    def _begin_turn(self, action: Action) -> None:
        """What counts for one answer only begins anew."""
        if action.turn_id != self._current_turn:
            self._has_panel = False  # the user may have closed it
            self._futile.clear()
            self._minimized.clear()
            self._searches.clear()
            self._tries.clear()
            self._launched.clear()
            self._scrolls.clear()
            self._goals.clear()
            self._saved_goals.clear()
            self._must_look = action.resumes
            if not action.resumes:  # otherwise, what had no effect before has none now either
                self._attempts.clear()
                self._tabs.clear()
                self._opened.clear()
        self._current_turn = action.turn_id

    def execute(
        self, action: Action, arguments: Steps | ShowTab, cancelled: Callable[[], bool]
    ) -> ToolOutput:
        assert action.control
        self._begin_turn(action)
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
            if output.is_failed:
                has_acted = output.code in ("NO_STATE_CHANGE", "STILL_OPEN", "UNSAVED_CHANGES")
                outcome = "ohne Wirkung" if has_acted else "nicht ausgeführt"
                cause = output.code
            elif output.code == "UNCONFIRMED":
                outcome, cause = "ausgeführt, nicht bestätigt", output.code
            return output
        except Interrupted as e:
            outcome, cause = "durch Nutzer unterbrochen", f"{e.code} {e.cause}".strip()
            self._interrupted_turn = action.turn_id
            raise
        except ToolError as e:
            outcome, cause = "abgebrochen" if stops() else outcome, e.code
            raise
        finally:
            title = without_secrets(action.title)
            if action.is_sensitive:
                title = re.sub(r"„[^“]*“", "„…“", title)
            wanted = action.control
            app = wanted.place or wanted.app or wanted.assumed or "unbekannt"
            if action.is_sensitive:
                app = re.sub(r"„[^“]*“", "„…“", app)
            if wanted.kind == "list":
                app = "CGD"
            for ignored in self._ignored:
                self._log.add("Aktivität ohne Eingriff", app, "ignoriert", cause=ignored)
            self._log.add(title, app, outcome, cause=cause)

    def _carry_out(
        self, action: Action, wanted: Control, arguments: Steps | ShowTab, stops: Callable[[], bool]
    ) -> ToolOutput:
        if isinstance(arguments, ListWindows):
            self._grant = action.grant.on_screen if action.grant else None
            return self._list()
        if not wanted.needs_input:
            app = find(wanted.app)
            _quit(app)
            return ToolOutput(_closed(app))
        self._stops = stops
        self._request = action.request
        self._grant = action.grant.on_screen if action.grant else None
        # Whatever the user did before the first own input is no interruption. What they did
        # afterwards is, unless they have just clicked to permit this.
        self._goes_on = action.turn_id == self._turn and not action.approved
        needs_clipboard = isinstance(arguments, TypeText) and not _is_typeable(arguments.text)
        named = wanted.app
        with _step("Zugriff auf Maus, Tastatur und Bildschirm"):
            try:
                can_paste = self._steering.start(stops, needs_clipboard=needs_clipboard)
            except Interrupted:
                raise
            except ToolError as e:
                if not isinstance(arguments, OpenApp) or stops() or self._has_window(find(named)):
                    raise
                start(find(named))
                return ToolOutput(f"{named} wurde gestartet. Bedienen lässt es sich nicht: {e}")
        if needs_clipboard and not can_paste:
            raise ToolError(
                "Der Text enthält Zeichen, die sich nur über die Zwischenablage eingeben lassen. "
                "Eingegeben wurde nichts. Der Nutzer muss in der Freigabe von GNOME „Zugriff auf "
                "die Zwischenablage erlauben“ einschalten. Dazu die Maus- & Tastatursteuerung "
                "unter „Einstellungen → Plugins“ aus- und wieder einschalten: Dann fragt GNOME neu."
            )
        self._end_later()
        try:
            before = self._focus().window_id if getattr(arguments, "go_back", False) else 0
            output = self._operate(action, wanted, arguments, can_paste)
            if not (isinstance(arguments, OpenApp | CloseApp) and output.is_failed):
                self._remember_tab()
            return self._go_back(before, output) if before else output
        except Interrupted:
            self._turn = None
            self._has_panel = False
            self._view = None  # the user has probably changed something
            raise
        finally:
            self._end_later()

    def _operate(
        self, action: Action, wanted: Control, arguments: Steps | ShowTab, can_paste: bool
    ) -> ToolOutput:
        """In the front, input, check. An error says which of these steps has failed."""
        if isinstance(arguments, PressKeys) and wanted.app == SYSTEM:
            return self._press_system(action, wanted, arguments)
        if isinstance(arguments, OpenSettings) and arguments.page == "quick":
            return self._show_panel("")
        if self._has_panel and wanted.app != PANEL:
            self._close_panel()
        if isinstance(arguments, OpenSettings):
            return self._open_settings(arguments.page)
        if isinstance(arguments, ShowTab):
            return self._show_tab(arguments, wanted)
        if isinstance(arguments, ArrangeWindows):
            return self._arrange(action, wanted, arguments)
        if isinstance(arguments, MaximizeWindow):
            return self._maximize(action, wanted, is_full=arguments.fullscreen)
        if isinstance(arguments, WindowButton):
            return self._use_button(action, wanted, arguments.button)
        if isinstance(arguments, OpenApp):
            return self._open(wanted, arguments)
        if isinstance(arguments, Target) and wanted.kind == "switch":
            self._bring_up(find(wanted.app))
            return self._not_done(
                f"Vorn war das Fenster von CGD, jetzt ist es {wanted.app}. Suche das Ziel in "
                "dieser neuen Ansicht.",
                "SELF_WINDOW",
            )
        if isinstance(arguments, CloseApp) and (output := self._close_windows(wanted)):
            return output
        named = getattr(arguments, "app", "") or (
            wanted.app if isinstance(arguments, SwitchToApp | CloseApp) else ""
        )
        hidden = self._hidden_tab(arguments)
        app = hidden[1] if hidden else self._program(named) if named else None
        number = getattr(arguments, "window", None)
        is_named = app is not None or (number is not None and not isinstance(arguments, Target))
        if isinstance(arguments, LookAtScreen) and self._is_put_away(wanted, app):
            # Looking must not undo it.
            return self._look(
                f"{wanted.app or wanted.assumed} ist minimiert und bleibt es. Zu sehen ist, was "
                "jetzt vorn ist."
            )
        is_meant = is_named or action.approved or isinstance(arguments, CheckMessages)
        if wanted.window_id and is_meant:
            self._raise(wanted.window_id, wanted.app)
        elif app:
            self._bring_up(app)
        elif action.approved:
            self._return(wanted)  # the click was in the window of CGD
        if hidden:
            wanted = self._show_page_of(hidden, wanted)
        if app is None and is_named:
            app = identify(wanted.app, 0)
        match arguments:
            case LookAtScreen():
                return self._look(f"{action.title}: erledigt.")
            case SwitchToApp() | FocusWindow():
                name = wanted.place or wanted.app
                return self._look(f"{name} ist im Vordergrund. Eingegeben wurde noch nichts.")
            case CloseApp():
                assert app
                return self._close_front(app)
            case EnterPassword():
                if not _is_typeable(action.secret):
                    raise ToolError(
                        "Das Passwort enthält Zeichen, die CGD nicht zuverlässig tippen kann. "
                        "Eingegeben wurde nichts. Der Nutzer muss es selbst in das Feld eingeben."
                    )
                front = self._focus()
                if front[:2] != (wanted.app, wanted.window) or not front.is_password:
                    raise ToolError("Das Passwortfeld ist nicht mehr im Vordergrund.")
                self._play(_typed(action.secret))
                return ToolOutput(
                    "Erledigt: Das Passwort steht jetzt im Feld, eingegeben vom Nutzer. "
                    "Abgeschickt wurde noch nichts."
                )
            case _:
                pass
        if isinstance(arguments, ReadAll):
            with _step("Prüfen, was gelesen wird"):
                self._check_place(action, wanted, arguments, app, is_named=is_named)
            return self._read_pages(action, wanted, arguments)
        if isinstance(arguments, CheckMessages):
            with _step("Prüfen, was gelesen wird"):
                self._check_place(action, wanted, arguments, app, is_named=is_named)
            return self._check_messages(action)
        if self._must_look:
            return self._not_done(
                "Vor der Unterbrechung war es anders. Prüfe, was schon erledigt ist, und mach dann "
                "mit dem nächsten offenen Schritt weiter.",
                "LOOK_FIRST",
            )
        spot = self._spot(arguments) if isinstance(arguments, Target) else None
        goal, place = self._goal(arguments, wanted, spot)
        seen = self._print
        if seen and self._attempts.are_used_up(wanted.kind, goal, place, seen):
            raise ToolError(
                "Nicht ausgeführt: Das blieb auf genau diesem Bildschirm schon zweimal ohne "
                "Wirkung und ist dafür jetzt gesperrt. Geh anders vor: mit der Tastatur "
                "(press_keys mit tab, down oder enter), durch Scrollen oder über ein anderes "
                "Element. Geht das nicht, nenne dem Nutzer die "
                "Versuche und was gemessen wurde. Vermute keine Ursache.",
                "REPEAT_BLOCKED",
            )
        if isinstance(arguments, Target) and spot:
            self._check_goal(arguments.goal, is_entry=spot.is_entry)
        device = "mouse" if spot else "keyboard"
        self._check_futile(device)
        with _step("Prüfen, wohin die Eingabe geht"):
            self._check_place(action, wanted, arguments, app, is_named=is_named)
        if wanted.kind == "keys" and wanted.text in CLOSES:
            self._count_closing(wanted.window_id or (wanted.app, self._focus().title))
        before, _ = self._picture()
        events = self._events(arguments, app, wanted.window_id, can_paste)
        if isinstance(arguments, Target) and spot and self._view:
            is_other = has_changed(self._view, before, spot.x, spot.y)
            if isinstance(arguments, Drag):
                end = self._spot(arguments.end)
                is_other |= has_changed(self._view, before, end.x, end.y)
            if is_other or is_other_screen(self._view.image, before):
                return self._outdated(action)
            still = before
            # What only lights up under the pointer is no effect of the click.
            with _step("Mauszeiger bewegen"):
                self._play(events[:POINTING])
            events = events[POINTING:]
            _sleep(HOVER_SECONDS, self._stops)
            before, _ = self._picture()
            is_highlighted = has_reacted(still, before, spot.x, spot.y)
            is_label = isinstance(arguments, Click) and is_mere_label(spot.label, arguments.goal)
            if is_label and not is_highlighted:
                raise ToolError(
                    f"Nicht geklickt: „{spot.label}“ ist wohl nur eine Beschriftung. Unter dem "
                    "Mauszeiger reagiert dort nichts. Nimm das Feld oder den Knopf selbst.",
                    "NOT_CLICKABLE",
                )
            with _step("Prüfen, wohin die Eingabe geht"):
                self._check_place(action, wanted, arguments, app, is_named=is_named)
            self._goals.append(arguments.goal)
        is_measured = wanted.is_settings or wanted.app == PANEL
        values = measured() if is_measured and not isinstance(arguments, Scroll) else None
        if wanted.becomes_command and isinstance(arguments, TypeText):
            self._commands.add(arguments.text.strip())
        front_before = self._focus()
        title, view_before = front_before.title, self._view
        is_known = self._asking == front_before.app  # whether that view shows the same program
        with _step(f"Eingabe in {app.name}" if app else "Eingabe"):
            self._play(events)
        slide: tuple[Spot, Spot] | None = None
        if isinstance(arguments, Drag):  # what matters is where it was let go
            slide = self._spot(arguments), self._spot(arguments.end)
            spot = self._spot(arguments.end)._replace(is_entry=False)
        has_effect = self._reacts(before, arguments, spot) or self._focus().title != title
        earlier = {letters(i.text) for i in self._view.items} if self._view else set[str]()
        output = self._look("")
        if has_effect and spot and spot.is_entry and seen and self._looks_like(seen):
            _sleep(REACT_SECONDS / 2, self._stops)  # what it opens may still be loading
            output = self._look("")
        now = self._print
        if self._view is None or now is None:  # what is there now is confidential
            return replace(output, text=f"{action.title}: ausgeführt.{output.text}")
        told: list[str] = []
        if values is not None:
            after = measured()
            if slide and self._fine_tune(arguments, slide, values, after, front_before):
                output, after = self._look(""), measured()
            told = changes(values, after)
        has_effect = has_effect or bool(told)
        is_same = seen is not None and now.is_like(seen)
        is_futile = not has_effect or (spot is not None and spot.is_entry and is_same)
        if is_futile:
            self._futile[device] += 1
        else:
            self._futile.clear()
        if seen and (is_futile or (spot and is_same)):
            self._attempts.add(wanted.kind, goal, place, seen, is_clear=is_futile)
        effect, is_failed = self._effect(arguments, spot, is_futile=is_futile, is_same=is_same)
        if told:
            effect, is_failed = f"erledigt. Übernommen und gemessen: {'; '.join(told)}.", False
        elif values is not None and not is_futile:
            effect += (
                " Ein messbarer Wert hat sich dabei nicht geändert. Beim Blättern ist das normal; "
                "sollte es etwas umstellen, prüfe Regler, Schalter oder Anzeige am Bild."
            )
        code = "NO_STATE_CHANGE" if is_futile else ""
        if spot and spot.is_entry and not is_same and not self._shows(spot.label):
            # Something has opened, but nothing there says that it is what was meant.
            code = "UNCONFIRMED"
            effect = (
                f"ausgeführt, aber „{spot.label}“ steht nirgends in der neuen Ansicht. "
                "[UNCONFIRMED] Vielleicht ist etwas anderes offen, oder der Text war falsch "
                "erkannt. Vergleiche Absender, Betreff und Datum, bevor du daraus berichtest."
            )
        may_save = spot is not None or wanted.enters or wanted.text in ("enter", "ctrl+s")
        done = [i.text for i in self._view.items if says_saved(i.text)] if may_save else []
        if message := next((text for text in done if letters(text) not in earlier), ""):
            return self._saved(action, f"das Programm meldet „{message}“", output)
        if spot and has_effect and is_save_button(spot.label) and self._is_gone(spot.label):
            return self._saved(action, f"„{spot.label}“ ist nicht mehr zu sehen", output)
        now_in_front = self._focus().app
        if spot and wanted.app and now_in_front and now_in_front != wanted.app:
            effect += (
                f" Achtung: Im Vordergrund ist jetzt {now_in_front}. War das nicht gewollt, "
                "schließe es mit escape, bevor du weitermachst."
            )
        if is_futile and isinstance(arguments, PressKeys) and arguments.times == 1:
            if done := self._with_mouse(action, wanted):
                return done
            if not _is_silent(wanted.text):
                effect += f" {BY_MOUSE}"
        if spot or wanted.kind == "keys":
            earlier_view = view_before if is_known else None
            effect += f" {self._difference(earlier_view, front_before, output)}"
        text = f"{action.title}: {effect}{output.text}"
        return replace(output, text=text, code=code, is_failed=is_failed)

    def _check_futile(self, device: Literal["mouse", "keyboard"]) -> None:
        if (count := self._futile[device]) < FUTILE_AT_MOST:
            return
        other = "keyboard" if device == "mouse" else "mouse"
        if self._futile[other] < FUTILE_AT_MOST:
            way = "die Maus: click oder drag" if other == "mouse" else "die Tastatur: press_keys"
            raise ToolError(
                f"Nicht ausgeführt: Die letzten {count} Eingaben auf diesem Weg haben auf dem "
                f"Bildschirm nichts geändert. Nimm jetzt {way}, nach der neuesten Ansicht.",
                "REPEAT_BLOCKED",
            )
        raise ToolError(
            f"Weder Maus noch Tastatur haben etwas geändert, je {FUTILE_AT_MOST} Eingaben in "
            "Folge. CGD versucht es deshalb nicht weiter. Sag dem Nutzer, was geklappt hat, "
            "welcher Schritt ohne Wirkung blieb, was versucht wurde und was jetzt zu sehen ist.",
            "RETRY_LIMIT",
        )

    def _with_mouse(self, action: Action, wanted: Control) -> ToolOutput | None:
        """Do with the mouse what keys should have done. None if there is nothing to click.

        The view has just been made, and the click goes through all the checks of any other.
        """
        keys, front = wanted.text, self._focus()
        if self._has_panel:
            return None
        name = front.app or wanted.assumed
        if front.plugin == "terminal" or self._asks or not name or is_own(name, front.title):
            return None
        if wanted.app and front.app and wanted.app != front.app:
            return None
        closes, enlarges = keys in CLOSES, self._enlarges(keys)
        item = None if closes or enlarges else self._button_for(keys, front.plugin)
        if not (item or ((closes or enlarges) and front.window_id)):
            return None
        self._tries["mouse", (name, keys)] += 1
        if self._tries["mouse", (name, keys)] > MOUSE_TRIES:
            return None
        begin = f"{action.title}: ohne sichtbare Wirkung. Deshalb mit der Maus: "
        aim = replace(
            wanted, app=front.app, window=front.title, window_id=front.window_id, enters=False
        )
        step = replace(action, approved=False)
        try:
            if item:
                output = self._click_instead(step, aim, item, keys)
            elif closes:
                output = self._use_button(step, replace(aim, kind="close"), "close")
            else:
                output = self._use_button(step, replace(aim, kind="arrange"), "maximize")
        except Interrupted:
            raise
        except ToolError as e:
            if e.code == "WINDOW_GONE":  # it only needed a moment
                return ToolOutput(f"{action.title}: erledigt. Das Fenster ist zu.")
            is_failed = keys != "ctrl+s"
            output = self._look(f"{begin}{e} [NO_STATE_CHANGE]")
            return replace(output, code="NO_STATE_CHANGE", is_failed=is_failed)
        what = f"Knopf „{item.text}“" if item else "Knopf in der Titelleiste"
        outcome = "ohne Wirkung" if output.is_failed else "erledigt"
        self._log.add(f"{what} statt {shown(keys)}", wanted.place or name, outcome)
        # Saving often shows nothing, so the keys may have worked all the same.
        note = " Vielleicht war schon vorher gespeichert: Prüfe es." if keys == "ctrl+s" else ""
        is_failed = output.is_failed and keys != "ctrl+s"
        return replace(output, text=f"{begin}{output.text}{note}", is_failed=is_failed)

    def _enlarges(self, keys: str) -> bool:
        return keys in ENLARGES or keys in map(self._shortcut, ("maximize", "toggle-maximized"))

    def _button_for(self, keys: str, plugin: str) -> Item | None:
        """The only text in the window in front that says what the keys are for."""
        if (view := self._view) is None or (plugin == "browser" and keys != "ctrl+t"):
            return None
        found = [i for i in view.items if letters(i.text) in SAID_BY.get(keys, ())]
        number = self._focus().window_id
        if len(found) != 1 or found[0].is_unsure or view.is_entry(found[0]):
            return None
        hit = self._hit(self._seen, *found[0].centre)
        return found[0] if (hit.id if hit else 0) == number else None

    def _click_instead(self, action: Action, wanted: Control, item: Item, keys: str) -> ToolOutput:
        assert self._view
        goal = f"{item.text} statt {shown(keys)}"
        number = self._view.items.index(item) + 1
        click = Click(view=self._snapshot, target=item.text, goal=goal, number=number)
        action = replace(action, title=f"Klick auf „{item.text}“")
        return self._operate(action, replace(wanted, kind="click", text=item.text), click, False)

    def _is_put_away(self, wanted: Control, app: App | None) -> bool:
        name = app.name if app else wanted.app
        if name not in self._minimized:
            return False
        number = self._minimized[name]
        if wanted.window_id and wanted.window_id != number:
            return False
        window = self._inventory().get(number)
        return window.is_minimized if window else not number and self._focus().app != name

    def _difference(self, before: View | None, front: Front, output: ToolOutput) -> str:
        """What was measured, so that nobody has to guess why something has not worked."""
        now, view = self._focus(), self._view
        told: list[str] = []
        if before and view and not (before.is_sensitive or output.is_sensitive):
            old, new = ({letters(i.text) for i in v.items} for v in (before, view))
            for name, items, others in (("neu", view.items, old), ("weg", before.items, new)):
                texts = [
                    i.text
                    for i in items
                    if not i.is_unsure and len(plain := letters(i.text)) > 2 and plain not in others
                ]
                if texts:
                    more = f" und {len(texts) - TOLD} weitere" if len(texts) > TOLD else ""
                    told.append(f"{name}: „{'“, „'.join(texts[:TOLD])}“{more}")
        if now.app != front.app:
            told.append(f"vorn ist jetzt {now.app or 'ein unbekanntes Fenster'}")
        elif now.title != front.title and not output.is_sensitive:
            told.append("anderer Fenstertitel")
        return f"Gemessen: {'; '.join(told) or 'Texte, Titel und Fenster wie vorher'}."

    def _shows(self, label: str) -> bool:
        """Whether something of an entry can be read in the newest view or the title."""
        view = self._view
        if view is None or not can_be_found(label):
            return True  # nothing to compare
        if view.find(label):
            return True
        # Programs shorten and wrap what they show, so most of the longer words are enough.
        words = {w for word in label.split() if len(w := letters(word)) > 3}
        texts = [self._focus().title, *(item.text for item in view.items)]
        seen = "".join(map(letters, texts))
        return not words or sum(word in seen for word in words) * 2 > len(words)

    def _is_gone(self, label: str) -> bool:
        view = self._view
        return view is not None and bool(view.items) and not view.find(label)

    def _saved(self, action: Action, sign: str, output: ToolOutput) -> ToolOutput:
        """The work is done. More clicks would only change it again."""
        self._saved_goals += self._goals
        self._view = None
        text = (
            f"{action.title}: erledigt, {sign}. [SAVED] Hör hier mit dem Bearbeiten auf. Prüfe "
            "höchstens noch mit look_at_screen oder read_all den Endzustand und antworte dann. "
            f"Nur wenn das Programm noch etwas fragt, beantworte das.{output.text}"
        )
        return replace(output, text=text, code="SAVED")

    def _check_goal(self, goal: str, *, is_entry: bool) -> None:
        """A step that does not succeed after some clicks will not succeed by more of them."""
        if any(same_goal(goal, g) for g in self._saved_goals):
            raise ToolError(
                f"Nicht geklickt: „{goal}“ war schon erledigt, als gespeichert wurde. Prüfe nur "
                "noch den Endzustand und antworte. Hat der Nutzer noch einen anderen Eintrag "
                "verlangt, nenne dessen Namen in goal.",
                "ALREADY_SAVED",
            )
        if not is_entry and sum(same_goal(goal, g) for g in self._goals) >= CLICKS_PER_GOAL:
            raise ToolError(
                f"Nicht geklickt: Für „{goal}“ gab es schon {CLICKS_PER_GOAL} Klicks. Nimm die "
                "Tastatur, zum Beispiel type_text in das Feld, oder sag dem Nutzer genau, was "
                "jetzt eingestellt ist und was fehlt.",
                "GOAL_LIMIT",
            )

    # Reading what does not fit on the screen

    def _read_pages(self, action: Action, wanted: Control, arguments: ReadAll) -> ToolOutput:
        """With `next_page`, two pages of a calendar. Turning a page alone is easily taken for
        having read it."""
        first = self._read_all(action, wanted, arguments)
        key = arguments.next_page
        if not key or arguments.until or self._view is None:
            return first
        before, front = self._view, self._focus()
        if (front.app, front.window_id) != (wanted.app, wanted.window_id or front.window_id):
            return first
        if not self._is_calendar:
            return replace(first, text=f"{first.text}\nNicht weitergeblättert: kein Kalender.")
        with _step("Im Kalender weiterblättern"):
            self._play(_pressed(key))
        _sleep(SETTLE_SECONDS, self._stops)
        after = self._capture(front)
        if isinstance(after, str) or [i.text for i in after.items] == [
            i.text for i in before.items
        ]:
            why = after if isinstance(after, str) else f"Die Taste „{key}“ blieb ohne Wirkung."
            text = f"{first.text}\nNächste Seite nicht gelesen: {why}"
            return replace(first, text=text, code="INCOMPLETE")
        second = self._read_all(action, wanted, arguments, page=2)
        return replace(
            second,
            text=f"{first.text}\n\nNächste Seite, mit „{key}“ geöffnet:\n{second.text}",
            code=first.code or second.code,
            is_sensitive=first.is_sensitive or second.is_sensitive,
        )

    def _read_all(
        self, action: Action, wanted: Control, arguments: ReadAll, page: int = 1
    ) -> ToolOutput:
        """Scroll and read in one go, until the end or what is looked for is reached."""
        front = self._focus()
        if only_reads_messages(self._request) and self._shows_whatsapp(front.app, front.title):
            raise ToolError(
                "In WhatsApp zeigt read_all auch Gelesenes und den offenen Chat, ohne Unterschied. "
                "Was ungelesen ist, liefert nur check_messages. War das schon da, gilt es.",
                "USE_CHECK_MESSAGES",
            )
        key = front.app, front.window_id or hash(front.title), letters(arguments.until), page
        left = SCROLLS - self._scrolls[key]
        if left <= 0:
            raise ToolError(
                f"Hier wurde in dieser Antwort schon {SCROLLS}-mal gescrollt. Antworte mit dem, "
                "was gelesen ist, und sag, dass es noch weitergeht.",
                "SCROLL_LIMIT",
            )
        first = self._capture(front)
        if isinstance(first, str):
            return ToolOutput(f"{action.title}: nicht gelesen.\n{first}", Origin.SCREEN)
        note = self._tidy(first, self._seen)
        if note:
            front, first = self._focus(), self._capture(self._focus())
            if isinstance(first, str):
                return ToolOutput(f"{action.title}: {note}\n{first}", Origin.SCREEN)
        run = _Reading(
            first, Collection(first.size[0], datetime.now().date()), arguments.until, left
        )
        run.rows.add(first.items, 0)
        try:
            self._expand(run, front)
            if not (arguments.from_here or run.is_found):
                self._read_upwards(run, front)
            while not run.is_over:
                self._read_on(run, front, 1)
        finally:
            self._scrolls[key] += run.scrolls
        self._must_look = False
        self._is_calendar = run.rows.is_calendar
        if run.is_found:
            text = f"{action.title}: „{arguments.until}“ ist jetzt zu sehen."
        elif arguments.until:
            text = f"{action.title}: „{arguments.until}“ wurde nicht gefunden. {run.reason}"
        else:
            text = f"{action.title}: {run.reason}"
        text += f" ({run.scrolls}-mal gescrollt, {run.expanded}-mal aufgeklappt)"
        text += f"\n{note}" if note else ""
        code = "" if run.is_found or run.is_complete else "INCOMPLETE"
        body = (
            f"Zu sehen ist jetzt in Ansicht {self._snapshot}, mit Nummer und Position:\n"
            f"{run.view.describe()}"
            if run.is_found
            else run.rows.text
        )
        is_sensitive = run.view.is_sensitive or run.is_sensitive
        is_sensitive |= refusal(Control("look", front.app, front.title)) is not None
        is_sensitive |= self._opened_by_grant(self._seen)
        return ToolOutput(
            f"{text}\n{body}", Origin.SCREEN, images=(run.view.jpeg(),), code=code,
            is_sensitive=is_sensitive,
        )  # fmt: skip

    def _check_messages(self, action: Action) -> ToolOutput:
        """Read the list of chats in WhatsApp. Clicks go to its filters, never to a chat."""
        front = self._focus()
        view, pane = self._find_chats(front)
        pane, is_filtered, was_clicked = self._filter_unread(front, view, pane)
        found, scrolls, problem = self._read_chats(front, pane, is_filtered=is_filtered)
        if was_clicked:
            self._show_all(front)
        self._must_look = False
        where = "mit dem Filter „Ungelesen“" if is_filtered else "ohne Filter"
        text = f"{action.title}: Gelesen wurde die Chatliste {where}, {scrolls}-mal gescrollt."
        if not found and not pane.is_empty:
            return ToolOutput(
                f"{text}\nEs ist kein Chat zu erkennen, aber auch kein Hinweis, dass es keine "
                "ungelesenen gibt. Sag dem Nutzer, dass das nicht sicher ist. [UNCONFIRMED]",
                Origin.SCREEN,
                code="UNCONFIRMED",
            )
        text += f"\n{problem}" if problem else ""
        text += f"\n{chats.told(found, is_filtered=is_filtered)}"
        text += (
            "\nGeöffnet wurde kein Chat. Gekürzte und frühere Nachrichten sind nur nach dem Öffnen "
            "lesbar, und das markiert sie als gelesen: nur, wenn der Nutzer es verlangt."
        )
        is_sensitive = self._opened_by_grant(self._seen) or (
            self._view is not None and self._view.is_sensitive
        )
        code = "INCOMPLETE" if problem else ""
        return ToolOutput(text, Origin.SCREEN, code=code, is_sensitive=is_sensitive)

    def _pane(self, front: Front, view: View) -> chats.Pane | None:
        window = self._seen.get(front.window_id)
        box = self._seen.pixels_of(window, view.size) if window else None
        return chats.find_pane(view.image, view.items, box or (0, 0, *view.size), datetime.now())

    def _find_chats(self, front: Front) -> tuple[View, chats.Pane]:
        """Wait until the list is there, and clear what is in front of it."""
        has_taken_over = is_tidied = False
        problem = ""
        for number in range(CHAT_LOADS):
            view = self._capture(front)
            if isinstance(view, str):  # the title also changes while the page is loading
                problem = view
                _sleep(LOADING_SECONDS, self._stops)
                continue
            problem = ""
            if not is_tidied and self._tidy(view, self._seen):
                is_tidied = True
                continue
            if (pane := self._pane(front, view)) and (pane.chats or pane.is_empty or number >= 2):
                return view, pane
            if any(chats.LOGIN.search(i.text) for i in view.items):
                raise ToolError(
                    "WhatsApp zeigt die Anmeldung. Der Nutzer meldet sich selbst mit dem Telefon "
                    "an; sag ihm das. Nachrichten sind bis dahin nicht lesbar.",
                    "LOGIN_NEEDED",
                )
            here = next((i for i in view.items if chats.USE_HERE.fullmatch(i.text)), None)
            if here and not has_taken_over:  # it is open in another tab as well
                has_taken_over = True
                self._click_item(front, view, here)
            _sleep(LOADING_SECONDS, self._stops)
        if problem:
            raise ToolError(problem, "WINDOW_CHANGED")
        raise ToolError(
            "In WhatsApp ist keine Chatliste zu erkennen. Sieh mit look_at_screen nach, was das "
            "Fenster zeigt, und klicke keinen Chat an.",
            "TARGET_NOT_FOUND",
        )

    def _click_item(self, front: Front, view: View, item: Item) -> bool:
        """One click on a known label, if it still stands there and belongs to the window."""
        x, y = item.centre
        hit = self._hit_on(self._seen, view, x, y)
        if front.window_id and (hit is None or hit.id != front.window_id):
            return False
        now, _ = self._picture()
        if has_changed(view, now, x, y) or self._focus()[:2] != front[:2]:
            return False
        place = ["move", x / view.size[0], y / view.size[1]]
        button = [["button", LEFT, 1], ["wait", 40], ["button", LEFT, 0]]
        self._play([place, ["wait", 80], *button])
        _sleep(SETTLE_SECONDS, self._stops)
        return True

    def _filter_unread(
        self, front: Front, view: View, pane: chats.Pane
    ) -> tuple[chats.Pane, bool, bool]:
        """The list with only unread chats, whether that worked, and whether it was clicked."""
        if pane.unread is None:
            return pane, False, False
        if chats.is_chosen(view.image, pane.unread):
            return pane, True, False
        was_clicked = False
        with _step("Filter „Ungelesen“ wählen"):
            for _ in range(MOUSE_TRIES):
                if not pane.unread or not self._click_item(front, view, pane.unread):
                    break
                was_clicked = True
                after = self._capture(front)
                new = None if isinstance(after, str) else self._pane(front, after)
                if isinstance(after, str) or new is None:
                    raise ToolError("Nach dem Filtern ist die Chatliste nicht zu sehen.")
                view, pane = after, new
                if pane.unread and chats.is_chosen(view.image, pane.unread):
                    if not (pane.chats or pane.is_empty):  # the list is still being drawn
                        _sleep(LOADING_SECONDS, self._stops)
                        later = self._capture(front)
                        again = None if isinstance(later, str) else self._pane(front, later)
                        pane = again or pane
                    return pane, True, True
        return pane, False, was_clicked

    def _show_all(self, front: Front) -> None:
        """Leave the list as it was. What was read stays valid if this fails."""
        with suppress(ToolError):
            view = self._capture(front)
            pane = None if isinstance(view, str) else self._pane(front, view)
            if not isinstance(view, str) and pane and pane.all:
                self._click_item(front, view, pane.all)

    def _read_chats(
        self, front: Front, pane: chats.Pane, *, is_filtered: bool
    ) -> tuple[list[chats.Chat], int, str]:
        """All entries of today, how often it was scrolled, and why something may be missing."""

        def wheel(notches: int) -> chats.Pane | str:
            assert pane.centre and self._view
            width, height = self._view.size
            self._wheel(front, notches, (pane.centre[0] / width, pane.centre[1] / height))
            view = self._capture(front)
            if isinstance(view, str):
                return view
            return self._pane(front, view) or "Nicht vollständig: Die Chatliste ist verdeckt."

        scrolls = 0
        if not is_filtered:  # a filter has just put the list back to its beginning
            for _ in range(SCROLLS_UP):
                if pane.centre is None:
                    break
                above = wheel(-MOST_NOTCHES)
                scrolls += 1
                if isinstance(above, str):
                    return list(pane.chats), scrolls, above
                is_top = moved(pane.items, above.items) == 0
                pane = above
                if is_top:
                    break
        found, notches = chats.added([], pane.chats), NOTCHES
        down = 0
        while pane.centre and any(c.is_today or c.is_unclear for c in pane.chats):
            if down >= SCROLLS:
                return found, scrolls, f"Nicht vollständig: Nach {down} Schritten ging es weiter."
            below = wheel(notches)
            down, scrolls = down + 1, scrolls + 1
            if isinstance(below, str):
                return found, scrolls, below
            distance = moved(pane.items, below.items)
            if distance is None and notches > 1:  # nothing of the view before is left
                back = wheel(-notches)
                notches = 1
                if isinstance(back, str):
                    return found, scrolls, back
                pane = back
                continue
            if distance is None:
                return found, scrolls, "Nicht vollständig: Die Liste hat sich verändert."
            if abs(distance) <= READING_STILL:
                _sleep(LOADING_SECONDS, self._stops)  # older chats may still be loading
                later = self._capture(front)
                again = None if isinstance(later, str) else self._pane(front, later)
                if again is None or not chats.is_longer(found, again.chats):
                    return chats.added(found, below.chats), scrolls, ""
                below = again
            found = chats.added(found, below.chats)
            pane = below
        return found, scrolls, ""

    def _read_upwards(self, run: "_Reading", front: Front) -> None:
        """What is above comes first. Then back to where it began, without reading again."""
        begin, notches = run.view, 0
        for _ in range(SCROLLS_UP):
            notches += self._read_on(run, front, -1)
            if run.is_over:
                break
        is_at_top, run.is_at_end = run.is_at_end, False
        run.has_top = is_at_top
        if run.is_over or not notches:
            return
        self._wheel(front, notches)
        after = self._capture(front)
        if isinstance(after, str):
            run.stop(after)
            return
        run.rows.go_back_to(begin.items)
        run.show(after)
        run.rows.add(after.items, moved(begin.items, after.items) or 0)

    def _read_on(self, run: "_Reading", front: Front, way: Literal[1, -1]) -> int:
        """One step up or down. Returns by how many notches it has really moved."""
        if run.rows.is_full:
            run.stop("Nicht vollständig: Es ist zu viel Text. Darunter geht es weiter.")
            return 0
        notches = run.notches
        while True:
            if run.scrolls >= run.limit:
                run.stop(f"Nicht vollständig: Nach {run.scrolls} Schritten ging es noch weiter.")
                return 0
            before = run.view
            self._wheel(front, way * notches)
            run.scrolls += 1
            after = self._capture(front)
            if isinstance(after, str):
                run.stop(after)
                return 0
            distance = moved(before.items, after.items)
            if distance is not None:
                break
            # Nothing of the view before is left: too far, or another page instead of the next part.
            self._wheel(front, -way * notches)
            if notches == 1:
                run.stop(
                    "Nicht vollständig: Scrollen blättert hier zu etwas anderem um. Gelesen ist, "
                    "was vorher zu sehen war. Wechsle die Ansicht mit Tasten oder einem Klick."
                )
                self._capture(front)  # so that later clicks refer to what is there again
                return 0
            run.notches = notches = 1
        if way > 0 and abs(distance) <= READING_STILL:  # more may still be loading
            _sleep(LOADING_SECONDS, self._stops)
            later = self._capture(front)
            if not isinstance(later, str) and moved(before.items, later.items) == distance:
                after = later
        new = run.rows.add(after.items, distance, above=way < 0)
        run.show(after)
        if not (new or abs(distance) > READING_STILL):
            run.is_at_end = True
            return 0
        if abs(distance) > READING_STILL:
            # Close to the end, a step is shorter and says nothing about the speed.
            run.speed = max(run.speed, abs(distance) / notches)
            run.notches = max(1, min(MOST_NOTCHES, int(PAGE * after.size[1] / run.speed)))
        if not run.is_found:
            self._expand(run, front, above=way < 0)
        return notches

    def _expand(self, run: "_Reading", front: Front, *, above: bool = False) -> None:
        """Open what is folded in, where a label says nothing else than that."""
        for item in run.view.items:
            if run.expanded >= EXPANSIONS or run.is_over:
                return
            name = letters(item.text), item.left // SAME_AREA
            if not is_expander(item.text) or item.is_unsure or name in run.tried:
                continue
            run.tried.add(name)
            x, y = item.centre
            width, height = run.view.size
            hit = self._hit(self._seen, x, y)
            if front.window_id and (hit is None or hit.id != front.window_id):
                continue
            button = [["button", LEFT, 1], ["wait", 40], ["button", LEFT, 0]]
            self._play([["move", x / width, y / height], ["wait", 80], *button])
            _sleep(SETTLE_SECONDS, self._stops)
            before, title = run.view, self._focus().title
            after = self._capture(front)
            if isinstance(after, str):
                return run.stop(after)
            distance = moved(before.items, after.items)
            if distance is None or not _same_title(title, front.title):
                run.show(after)
                return run.stop(
                    f"Nicht vollständig: „{item.text}“ hat etwas anderes geöffnet. Sieh neu hin."
                )
            run.expanded += 1
            run.rows.add(after.items, distance, above=above)
            run.show(after)
            return self._expand(run, front, above=above)  # the places have changed

    def _wheel(self, front: Front, notches: int, place: tuple[float, float] | None = None) -> None:
        now = self._focus()
        if (now.app, now.window_id) != (front.app, front.window_id):  # something else has loaded
            raise ToolError(CHANGED, "WINDOW_CHANGED")
        window = self._inventory().get(front.window_id)
        centre = place or (self._inventory().centre(window) if window else (0.5, 0.5))
        if centre is None:
            raise ToolError(ELSEWHERE)
        step = 1 if notches > 0 else -1
        self._play([["move", *centre], *([["scroll", VERTICAL, step]] * abs(notches))])
        _sleep(SETTLE_SECONDS, self._stops)

    def _capture(self, front: Front) -> View | str:
        """The next view of the same window, or why there is none."""
        if self._stops():
            raise ToolError("Abgebrochen.")
        app, title, plugin, *_ = now = self._focus()
        if (app, now.window_id) != (front.app, front.window_id):
            return "Nicht vollständig: Inzwischen ist ein anderes Fenster im Vordergrund."
        if reason := self._hidden(app, title, plugin):
            return reason
        image, found = self._picture()
        view = read(image, self._grant)
        if self._focus()[:2] != (app, title):
            return "Nicht vollständig: Das Fenster hat beim Lesen gewechselt."
        self._remember(view, found, title, image)
        return view

    def _remember(self, view: View, found: Inventory, title: str, image: Image.Image) -> None:
        """What later clicks refer to."""
        self._view, self._seen = view, found
        self._print = fingerprint(title, view.items, image)
        self._thorough = None
        self._missing.clear()
        self._asks = question_in(item.text for item in view.items)
        self._asking = self._focus().app
        self._snapshot = next(self._next_snapshot)

    def _looks_like(self, before: Fingerprint) -> bool:
        return self._print is not None and self._print.is_like(before)

    def _goal(
        self, arguments: Steps, wanted: Control, spot: Spot | None
    ) -> tuple[Hashable, tuple[float, float] | None]:
        """What an input aims at, so that another spelling of it counts as the same."""
        match arguments:
            case Click() if spot and self._view:
                width, height = self._view.size
                how = arguments.button, arguments.double
                name = letters(spot.label or arguments.target)
                return (hash(name), *how), (spot.x / width, spot.y / height)
            case Drag() if spot and self._view:
                end = self._spot(arguments.end)
                return ("drag", spot.x // 20, spot.y // 20, end.x // 20, end.y // 20), None
            case Scroll():
                return (arguments.direction, wanted.app), None
            case TypeText():
                return (hash(arguments.text), arguments.then_press, wanted.app), None
            case _:
                return (wanted.text, wanted.app), None

    def _reacts(self, before: Image.Image, arguments: Steps, spot: Spot | None) -> bool:
        """Whether something changes on the screen. A program or a page may need a moment."""
        is_quiet = (
            isinstance(arguments, PressKeys)
            and not _moves(arguments)
            and canonical(arguments.keys) not in SHOWS
        )
        end = time.monotonic() + (0 if is_quiet else REACT_SECONDS)
        _sleep(SETTLE_SECONDS, self._stops)
        while True:
            # Before anything is painted over: that would look like a change.
            now, _ = self._picture()
            if has_reacted(before, now, spot.x, spot.y) if spot else differs(before, now):
                return True
            if time.monotonic() > end or self._stops():
                return False
            _sleep(0.3, self._stops)

    def _effect(
        self, arguments: Steps, spot: Spot | None, *, is_futile: bool, is_same: bool
    ) -> tuple[str, bool]:
        """What can be said about the success of an input, and whether it has failed."""
        text = arguments.text if isinstance(arguments, TypeText) else ""
        if text and self._view and self._view.contains(text):
            return "erledigt. Der Text ist auf dem Bildschirm zu sehen.", False
        if not is_futile and spot and is_same:
            return (
                "ausgeführt. Verändert hat sich nur eine Kleinigkeit, zum Beispiel ein Häkchen "
                "oder die Markierung. Geöffnet wurde wohl nichts. Prüfe am Bild, ob das reicht.",
                False,
            )
        if not is_futile:
            return "ausgeführt. Prüfe am Bild, ob das Ergebnis stimmt.", False
        if spot:
            what = "Der Eintrag wurde nicht geöffnet" if spot.is_entry else "Es ist nichts passiert"
            return (
                f"ohne Wirkung. {what}, der Bildschirm zeigt dasselbe wie vorher. "
                "[NO_STATE_CHANGE] Versuch es höchstens noch einmal, und zwar anders: number eines "
                "anderen Textes desselben Eintrags, click mit double, oder press_keys mit enter. "
                "Sag nicht, dass es geöffnet ist.",
                True,
            )
        if isinstance(arguments, Scroll):
            return (
                "ausgeführt, aber es hat sich nichts geändert. [NO_STATE_CHANGE] Hier ist das Ende "
                "erreicht, oder diese Stelle lässt sich nicht scrollen.",
                False,
            )
        if isinstance(arguments, PressKeys) and not _moves(arguments):
            return (
                "ausgeführt. Auf dem Bildschirm hat sich nichts geändert. [NO_STATE_CHANGE] Beim "
                "Kopieren oder Speichern ist das normal. Wiederhole die Tasten nicht.",
                False,
            )
        return (
            "ohne Wirkung. Auf dem Bildschirm hat sich nichts geändert, wahrscheinlich kam die "
            "Eingabe nicht an. [NO_STATE_CHANGE] Klicke zuerst in das Feld oder die Liste und "
            "versuche es noch einmal.",
            True,
        )

    def _outdated(self, action: Action) -> ToolOutput:
        """Without a new list, so that the next click is planned on a fresh view."""
        self._view = self._print = None
        text = (
            f"{action.title}: nicht ausgeführt, der Bildschirm hat sich seit dieser Ansicht "
            "geändert. [SCREEN_CHANGED] Alle Nummern sind verfallen. Rufe jetzt look_at_screen auf "
            "und suche das Ziel dort neu."
        )
        return ToolOutput(text, Origin.SCREEN, code="SCREEN_CHANGED", is_failed=True)

    def _not_done(self, why: str, code: str) -> ToolOutput:
        output = self._look(f"Noch nicht ausgeführt: {why} [{code}] So sieht es jetzt aus.")
        return replace(output, code=code, is_failed=True)

    def _arrange(self, action: Action, wanted: Control, arguments: ArrangeWindows) -> ToolOutput:
        found = self._inventory()
        windows = [self._numbered(n, found) for n in dict.fromkeys(arguments.windows)]
        now = tuple((w.app, w.title) for w in windows)
        if reason := refusal(replace(wanted, windows=now), self._grant):
            raise ToolError(reason)
        if arguments.layout == "maximize" and len(windows) == 1:
            window = windows[0]
            one = replace(wanted, app=window.app, window=window.title, window_id=window.id)
            return self._maximize(action, one, is_full=False)
        places = arranged(arguments.layout, len(windows), found.work_area)
        tasks = [
            {"id": window.id, "state": state, "box": box}
            for window, (state, box) in zip(windows, places, strict=True)
        ]
        with _step("Fenster anordnen"):
            self._handle("place", tasks)
        if arguments.layout != "minimize":
            self._raise(windows[0].id, windows[0].app)
        after = self._inventory()
        if arguments.layout == "minimize":
            if still := [w.app for w in windows if (n := after.get(w.id)) and not n.is_minimized]:
                text = f"{action.title}: Noch zu sehen: {', '.join(still)}. [NO_STATE_CHANGE]"
                return replace(self._look(text), code="NO_STATE_CHANGE", is_failed=True)
            self._minimized |= {w.app: w.id for w in windows}
        off = [
            window.app
            for window, (state, box) in zip(windows, places, strict=True)
            if state == "normal"
            and (is_now := after.get(window.id))
            and any(abs(a - b) > OFF_BY for a, b in zip(is_now.box, box, strict=True))
        ]
        note = f" Nicht genau passend, weil das Programm es nicht zulässt: {', '.join(off)}."
        return self._look(f"{action.title}: erledigt.{note if off else ''}")

    def _close_windows(self, wanted: Control) -> ToolOutput | None:
        """Without bringing them to the front. None if GNOME does not tell the windows."""
        found = self._inventory()
        if not found.is_complete:
            return None
        if wanted.window_id:
            window = found.get(wanted.window_id)
            if window is None:
                raise ToolError("Dieses Fenster ist schon geschlossen.", "WINDOW_GONE")
            if not _same_title(window.title, wanted.window):
                raise ToolError(CHANGED, "WINDOW_CHANGED")
            windows, name = [window], wanted.place
        else:
            windows, name = found.of(wanted.app), wanted.app
            if not windows:
                raise ToolError(f"{wanted.app} hat kein offenes Fenster, das CGD schließen könnte.")
        self._count_closing(wanted.window_id or wanted.app)
        with _step("Schließen"):
            self._handle("close", [{"id": w.id} for w in windows])
        return self._wait_until_closed(windows, name)

    def _wait_until_closed(self, windows: Sequence[Window], name: str) -> ToolOutput:
        deadline = time.monotonic() + CLOSE_SECONDS
        while left := [w for w in windows if self._inventory().get(w.id)]:
            if time.monotonic() > deadline or self._stops():
                text = f"{name} wurde zum Schließen aufgefordert, ist aber noch offen."
                return self._still_open(text, left[0])
            time.sleep(0.25)
        return ToolOutput(f"{name} wurde geschlossen.")

    def _close_front(self, app: App) -> ToolOutput:
        """With the keyboard, if GNOME does not tell the windows."""
        front = self._focus()
        if front.app != app.name:
            raise ToolError(
                f"CGD kann nicht sicher erkennen, ob {app.name} im Vordergrund ist, "
                f"und schließt deshalb nichts. {NOT_TELLING}",
                "FOCUS_UNKNOWN",
            )
        self._count_closing((app.name, front.title))
        with _step("Schließen"):
            self._play(_pressed("alt+f4"))
        if _has_ended(app):
            return ToolOutput(f"{app.name} wurde geschlossen.")
        text = f"{app.name} wurde zum Schließen aufgefordert, läuft aber noch."
        return self._still_open(text, None)

    def _still_open(self, text: str, window: Window | None) -> ToolOutput:
        """Show what the program asks. Nothing is answered here, so that nothing gets lost."""
        text += " Sag nicht, dass es geschlossen ist."
        if self._stops() or (window and is_own(window.app, window.title)):
            return ToolOutput(text, code="STILL_OPEN", is_failed=True)
        if window:
            try:
                self._raise(window.id, window.app)
            except Interrupted:
                raise
            except ToolError as e:
                return ToolOutput(f"{text} {e}", code="STILL_OPEN", is_failed=True)
        output = self._look(text)
        if self._view and self._asks:
            return replace(output, code="UNSAVED_CHANGES", is_failed=True)
        hint = (
            "[STILL_OPEN] Prüfe im Bild, ob das Programm etwas fragt oder weitere Fenster hat. "
            "Versuch es sonst höchstens noch einmal."
        )
        return replace(output, text=f"{output.text}\n{hint}", code="STILL_OPEN", is_failed=True)

    def _count_closing(self, target: Hashable) -> None:
        """Closing needs no permission, so it is limited: no chains, and nothing again and again."""
        if self._tries["close", target] >= WAY_TRIES:
            raise ToolError(
                "Dieses Fenster zu schließen hat schon zweimal nicht geklappt. Sag dem Nutzer, was "
                "im Weg steht.",
                "RETRY_LIMIT",
            )
        if sum(n for (way, _), n in self._tries.items() if way == "close") >= CLOSINGS:
            raise ToolError(
                f"In dieser Antwort hat CGD schon {CLOSINGS}-mal etwas geschlossen. Sag dem "
                "Nutzer, was zu ist und was noch offen ist, und frag, ob du weitermachen sollst.",
                "CLOSE_LIMIT",
            )
        self._tries["close", target] += 1

    # Buttons in the title bar

    def _use_button(self, action: Action, wanted: Control, button: Button) -> ToolOutput:
        """Click it if it can be seen. Otherwise do the same in another way."""
        name, number, app = wanted.app, wanted.window_id, identify(wanted.app, 0)
        if number:
            window = self._inventory().get(number)
            if window is None:
                raise ToolError("Dieses Fenster gibt es nicht mehr.", "WINDOW_GONE")
            if button == "close" and not _same_title(window.title, wanted.window):
                raise ToolError(CHANGED, "WINDOW_CHANGED")
            self._raise(number, name)
        elif app:
            self._bring_up(app)
        self._check_target(name, number, wanted.kind)
        if button == "maximize":
            size = self._size(number)
            if number and size not in ("maximized", "full") and self._press_button(button, wanted):
                size = self._wait_for_size(number, ("maximized", "full"))
                if size in ("maximized", "full"):
                    return self._look(f"{action.title}: angeklickt. Das Fenster ist {SIZES[size]}.")
            return self._maximize(action, wanted, is_full=False)
        if button == "close":
            window = self._inventory().get(number)
            if window is None:
                if number or app is None:
                    raise ToolError("Dieses Fenster gibt es nicht mehr.", "WINDOW_GONE")
                return self._close_front(app)
            self._count_closing(number)
            if not self._press_button(button, wanted):
                with _step("Schließen"):
                    self._handle("close", [{"id": number}])
            return self._wait_until_closed([window], wanted.place or name)
        return self._minimize(action, wanted)

    def _minimize(self, action: Action, wanted: Control) -> ToolOutput:
        name, number = wanted.app, wanted.window_id

        def is_gone() -> bool:
            window = self._inventory().get(number)
            return window.is_minimized if window else self._focus().app != name

        def is_away() -> bool:
            end = time.monotonic() + REACT_SECONDS
            while True:
                if is_gone():
                    _sleep(STAYS_SECONDS, self._stops)  # some programs come back at once
                    if is_gone():
                        return True
                if time.monotonic() > end or self._stops():
                    return False
                time.sleep(0.05)

        how = "angeklickt"
        is_done = number > 0 and self._press_button("minimize", wanted) and is_away()
        if not is_done and number and not self._stops():
            how = "Der Knopf war nicht zu erkennen oder ohne Wirkung, deshalb über die Fensterliste"
            box = list(self._area_of(number))
            self._handle("place", [{"id": number, "state": "minimized", "box": box}])
            is_done = is_away()
        elif not is_done and (keys := self._shortcut("minimize")) and not self._stops():
            how = f"mit {shown(keys)}"
            self._play([*_pressed(keys), ["wait", 300]])
            is_done = is_away()
        if is_done:
            self._minimized[name] = number
            return self._look(
                f"{action.title}: {how}. Das Fenster ist minimiert, das ist geprüft. Hol es nicht "
                "wieder nach vorn, um nachzusehen."
            )
        text = (
            f"{action.title}: Das Fenster ist noch zu sehen. Versucht: Knopf in der Titelleiste, "
            "Fensterliste oder Tastenkürzel. Siehst du im Bild den Strich „_“ oben im Fenster, "
            f"klicke ihn einmal mit x, y und target „Minimieren“ an. Sonst: {TELL_WAYS} "
            "[NO_STATE_CHANGE]"
        )
        return replace(self._look(text), code="NO_STATE_CHANGE", is_failed=True)

    def _press_button(self, button: Button, wanted: Control) -> bool:
        """Whether a button of the window in front was clicked. If in doubt, nothing is."""
        name, number = wanted.app, wanted.window_id
        if not self._may_try(f"button {button}", number):
            return False
        if (found := self._button_at(button, number)) is None:
            return False
        (x, y), box, before = found
        place = ["move", x / before.width, y / before.height]
        with _step("Mauszeiger bewegen"):
            self._play([place, ["wait", 80]])
        _sleep(HOVER_SECONDS, self._stops)
        self._check_target(name, number, wanted.kind)
        again = self._button_at(button, number)
        if again:
            (now_x, now_y), now_box, _ = again
            is_same = now_box == box and max(abs(now_x - x), abs(now_y - y)) <= SAME_SPOT
        else:  # the highlighting can hide the symbol, and shows that it is a button
            image, windows = self._picture()
            window = windows.get(number)
            is_same = (
                window is not None
                and window.box == box
                and self._is_at(windows, image, x, y, number)
                and has_reacted(before, image, x, y)
            )
        if not is_same or self._stops():
            return False
        with _step(f"Knopf „{BUTTONS[button]}“ anklicken"):
            self._play([["button", LEFT, 1], ["wait", 40], ["button", LEFT, 0]])
        _sleep(SETTLE_SECONDS, self._stops)
        return True

    def _button_at(
        self, button: Button, number: int
    ) -> tuple[tuple[int, int], Box, Image.Image] | None:
        """Where it is now, with the place of its window and the picture."""
        image, found = self._picture()
        window = found.get(number)
        if window is None or not window.is_shown or found.mode != "normal":
            return None
        if not found.shows_corner(window):
            return None  # what is at the edge of the picture then is something else
        if (pixels := found.pixels_of(window, image.size)) is None:
            return None
        spot = find_button(image, pixels, found.scale(image.width), button)
        if spot is None or not self._is_at(found, image, *spot, number):
            return None
        return spot, window.box, image

    def _is_at(self, found: Inventory, image: Image.Image, x: int, y: int, number: int) -> bool:
        hit = found.at((x + 0.5) / image.width, (y + 0.5) / image.height)
        return hit is not None and hit.id == number

    def _raise_by_click(self, window_id: int, name: str) -> bool:
        """Click an empty place of a window that can be seen at least in part."""
        if not self._may_try("click", window_id):
            return False
        image, found = self._picture()
        window = found.get(window_id)
        if window is None or not window.is_shown or found.mode != "normal" or self._hides(window):
            return False
        if (pixels := found.pixels_of(window, image.size)) is None:
            return False

        def is_visible(x: int, y: int) -> bool:
            return self._is_at(found, image, x, y, window_id)

        spot = free_spot(image, pixels, found.scale(image.width), is_visible)
        if spot is None:
            return False
        is_in_bar = spot[1] <= pixels[1] + BAR * found.scale(image.width)
        if (
            not is_in_bar
            and only_reads_messages(self._request)
            and self._shows_whatsapp(window.app, window.title)
        ):
            return False  # it could be a chat, which would be marked as read
        self._play([["move", spot[0] / image.width, spot[1] / image.height], ["wait", 80]])
        now, windows = self._picture()
        if not self._is_at(windows, now, *spot, window_id) or has_changed_at(image, now, *spot):
            return False  # something has come in between
        self._play([["button", LEFT, 1], ["wait", 40], ["button", LEFT, 0]])
        end = time.monotonic() + ROTATE_SECONDS
        while not (is_up := self._is_front(name, window_id)):
            if time.monotonic() > end or self._stops():
                break
            time.sleep(0.05)
        return is_up

    def _raise(self, window_id: int, name: str) -> None:
        """Bring one certain window to the front, also from another workspace."""
        self._minimized.pop(name, None)
        if not self._own_focus and self._focus().window_id == window_id:
            return
        with _step(f"{name} in den Vordergrund holen"):
            try:
                self._handle("activate", [{"id": window_id}])
            except Interrupted:
                raise
            except ToolError as e:
                if e.code != "FOCUS_FAILED" or self._stops():
                    raise
                if not self._raise_by_click(window_id, name):
                    self._raise_by_search(window_id, name)
            deadline = time.monotonic() + SWITCH_SECONDS
            while self._own_focus and time.monotonic() < deadline:
                time.sleep(0.05)  # the window of CGD tells it a moment later

    def _reach(self, name: str, app: App | None, window_id: int = 0) -> tuple[bool, str]:
        """The ways that are left to an open window after the list and the search of GNOME.

        Returns whether it is in front now, and what was tried.
        """
        tried = ["Klick auf das Fenster"] if self._tries["click", window_id] else []

        def is_there() -> bool:
            end = time.monotonic() + ROTATE_SECONDS
            while not self._is_front(name, window_id):
                if time.monotonic() > end or self._stops():
                    return False
                time.sleep(0.05)
            return True

        for setting in ("switch-windows", "switch-applications"):
            keys = self._shortcut(setting)
            if keys and self._may_try(setting, window_id or name):
                tried.append(f"Fensterwechsel mit {shown(keys)}")
                if self._rotate(keys, is_there):
                    return True, ""
        if app and self._may_try("activate", window_id or name) and self._activate_again(app):
            tried.append("erneutes Aktivieren des Programms")
            if is_there():
                return True, ""
        if not tried:
            return False, ""
        return False, f" Auch versucht: {', '.join(tried)}. {TELL_WAYS}"

    def _is_front(self, name: str, window_id: int) -> bool:
        if self._own_focus:
            return False
        if window_id:
            windows = self._inventory().windows
            return any(w.is_active and window_id in (w.id, w.parent) for w in windows)
        return self._focus().app == name

    def _may_try(self, way: str, target: Hashable) -> bool:
        if self._stops():
            raise ToolError("Abgebrochen.")
        self._tries[way, target] += 1
        return self._tries[way, target] <= WAY_TRIES

    def _shortcut(self, name: Shortcut) -> str:
        return shortcut_for(name, tuple(KEYS))

    def _rotate(self, keys: str, is_there: Callable[[], bool]) -> bool:
        """Visit the other windows with the switcher of GNOME, and return if none is the one."""
        *held, key = _codes(keys)

        def switch(steps: int) -> None:
            tab = [["key", key, 1], ["key", key, 0], ["wait", 60]] * steps
            down, up = [["key", c, 1] for c in held], [["key", c, 0] for c in reversed(held)]
            self._play([*down, *tab, *up, ["wait", 300]])

        begin = self._focus()[:2]
        for steps in range(1, ROTATIONS + 1):  # the one that was used last comes first
            switch(steps)
            if is_there():
                return True
            now = self._focus()
            if now[:2] == begin:
                return False  # that was all, or the shortcut does nothing
            if not now.app or steps == ROTATIONS or self._stops():
                switch(steps)
                return False
        return False

    def _activate_again(self, app: App) -> bool:
        """Ask a running program to show its window. Never opens a second one."""
        if "." in app.id and _bus(app, "List"):
            _show(app)
            return True
        if app.is_single:
            start(app)
            return True
        return False

    # Making windows larger

    def _maximize(self, action: Action, wanted: Control, *, is_full: bool) -> ToolOutput:
        """One way after the other, each checked by the size or by the window menu."""
        name, number, app = wanted.app, wanted.window_id, identify(wanted.app, 0)
        if number:
            self._raise(number, name)
        elif app:
            self._bring_up(app)
        self._check_target(name, number)
        if (size := self._size(number)) == "full" or (size == "maximized" and not is_full):
            return self._look(f"{action.title}: Das Fenster war schon {SIZES[size]}.")
        tried: list[str] = []
        has_changed = False
        for way in self._ways_to_enlarge(app, is_full=is_full, is_listed=bool(number)):
            is_for_full = way in ("toggle-fullscreen", "f11")
            if is_full and not is_for_full and (size := self._size(number)) == "maximized":
                break  # there is no more to get
            # These also undo what may have worked, if nobody tells the size.
            if (has_changed and way in TOGGLES) or not self._may_try(way, number or name):
                continue
            self._check_target(name, number)
            before = decode(self._steering.frame())
            says, label = self._enlarge(way, number)
            if not label:
                continue
            tried.append(label)
            if says == "maximized":
                size = says
                break
            goal: tuple[Size, ...] = ("full",) if is_full and is_for_full else ("maximized", "full")
            if size := self._wait_for_size(number, goal):
                break
            if not number:
                has_changed |= is_changed_view(before, decode(self._steering.frame()))
        if size in ("maximized", "full"):
            sign = "" if number else ", das sagt das Fenstermenü"
            note = " Ein Vollbild ließ sich nicht erreichen." if is_full and size != "full" else ""
            return self._look(f"{action.title}: Das Fenster ist {SIZES[size]}{sign}.{note}")
        if not tried:
            raise ToolError(
                "Alle Wege wurden in dieser Antwort schon versucht. Sag dem Nutzer, was zu sehen "
                "ist und was versucht wurde.",
                "RETRY_LIMIT",
            )
        ways = f"Versucht: {', '.join(tried)}."
        if has_changed:
            text = (
                f"{action.title}: ausgeführt, das Bild hat sich geändert. {ways} [UNCONFIRMED] Ob "
                "das Fenster jetzt den Bildschirm füllt, siehst du nur im Bild."
            )
            return replace(self._look(text), code="UNCONFIRMED")
        text = (
            f"{action.title}: Das Fenster ist nicht größer geworden. {ways} Ein Weg ist noch "
            "offen: Ist oben im Fenster ein Knopf mit einem Quadrat zu sehen, klicke ihn einmal "
            f"an, mit x und y aus diesem Bild und target „Maximieren“. Sonst: {TELL_WAYS} "
            "[NO_STATE_CHANGE]"
        )
        return replace(self._look(text), code="NO_STATE_CHANGE", is_failed=True)

    def _ways_to_enlarge(self, app: App | None, *, is_full: bool, is_listed: bool) -> list[str]:
        f11 = ["f11"] if app and app.kinds & FULLSCREENS else []
        if is_listed:  # then the size is known, so a shortcut that toggles does no harm
            normal = ["list", "maximize", "toggle-maximized", "button", "menu"]
        else:
            # The menu tells the state, and is asked once more after it was used.
            normal = ["maximize", "menu", "menu", "toggle-maximized"]
        return ["toggle-fullscreen", *f11, *normal] if is_full else [*normal, *f11]

    def _enlarge(self, way: str, number: int) -> tuple[str, str]:
        """What the menu says about the window, and what was done, or nothing."""
        match way:
            case "list":
                area = list(self._area_of(number))
                self._handle("place", [{"id": number, "state": "maximized", "box": area}])
                return "", "Fensterliste"
            case "menu":
                return self._use_window_menu()
            case "button":
                window = self._inventory().get(number)
                wanted = Control("arrange", window.app if window else "", window_id=number)
                if window and self._press_button("maximize", wanted):
                    return "", "Knopf in der Titelleiste"
            case "f11":
                self._play([*_pressed("f11"), ["wait", 300]])
                return "", "F11"
            case "maximize" | "toggle-maximized" | "toggle-fullscreen":
                if keys := self._shortcut(way):
                    self._play([*_pressed(keys), ["wait", 300]])
                    return "", shown(keys)
            case _:
                pass
        return "", ""

    def _use_window_menu(self) -> tuple[str, str]:
        """Choose "Maximieren" in the menu that GNOME shows for every window.

        The picture may show anything. It is only compared here, never kept or passed on.
        """
        if not (keys := self._shortcut("activate-window-menu")):
            return "", ""
        before = read(decode(self._steering.frame())).items
        self._play([*_pressed(keys), ["wait", MENU_WAIT]])
        image = decode(self._steering.frame())
        now = read(image).items
        says, entry = menu_says(before, now)
        if entry:
            x, y = entry.centre
            button = [["button", LEFT, 1], ["wait", 40], ["button", LEFT, 0]]
            place = ["move", x / image.width, y / image.height]
            self._play([place, ["wait", 80], *button, ["wait", 400]])
        elif {letters(i.text) for i in now} - {letters(i.text) for i in before}:
            self._play([*_pressed("escape"), ["wait", 200]])
        return says, "Fenstermenü"

    def _check_target(self, name: str, number: int, kind: str = "arrange") -> None:
        """Shortcuts go to whatever is in front, so it has to be the right window."""
        front = self._focus()
        if reason := refusal(
            Control("close" if kind == "close" else "arrange", front.app or name, front.title),
            self._grant,
        ):
            raise ToolError(reason)
        if front.app != name and (front.app or number):
            raise ToolError(CHANGED, "WINDOW_CHANGED")

    def _area_of(self, number: int) -> tuple[int, int, int, int]:
        found = self._inventory()
        window = found.get(number)
        return found.area_of(window) if window else found.work_area

    def _size(self, number: int) -> Size:
        found = self._inventory()
        window = found.get(number)
        return found.size_of(window) if window else ""

    def _wait_for_size(self, number: int, goal: tuple[Size, ...]) -> Size:
        end = time.monotonic() + REACT_SECONDS
        while number:
            if (size := self._size(number)) in goal:
                return size
            if time.monotonic() > end or self._stops():
                break
            time.sleep(0.05)
        return ""

    def _raise_by_search(self, window_id: int, name: str) -> None:
        """The other ways, if GNOME has not obeyed. They never open a second window."""
        found, app = self._inventory(), identify(name, 0)
        # The search only knows programs, so it could bring up another window of the same one.
        if app and len([w for w in found.of(name) if not w.parent]) == 1:
            try:
                self._search(app, new_window=False)
                self._comes_up(app, SWITCH_SECONDS)
            except Interrupted:
                raise
            except ToolError:
                if self._stops():
                    raise
        if self._is_front(name, window_id):
            return
        is_up, tried = self._reach(name, app, window_id)
        if is_up:
            return
        windows = self._inventory()
        window = windows.get(window_id)
        if window and window.is_minimized:
            raise ToolError(
                f"{name} ist offen, aber minimiert, und das Fenster kam nicht zurück. Eingegeben "
                f"und neu gestartet wurde nichts.{tried} Der Nutzer kann {name} im Dock anklicken.",
                "WINDOW_MINIMIZED",
            )
        front = next((w.app for w in windows.windows if w.is_active), "")
        raise ToolError(
            f"{name} ist offen, aber das Fenster kam nicht in den Vordergrund"
            f"{f', dort ist noch {front}' if front else ''}. Eingegeben und neu gestartet wurde "
            f"nichts.{tried} Der Nutzer kann kurz in das Fenster von {name} klicken.",
            "FOCUS_FAILED",
        )

    def _go_back(self, window_id: int, output: ToolOutput) -> ToolOutput:
        if self._focus().window_id == window_id:
            return output
        before = self._inventory().get(window_id)
        if before is None:
            return replace(output, text=f"{output.text}\nDas vorherige Fenster gibt es nicht mehr.")
        done = output.text.partition("\n")[0]
        try:
            self._raise(window_id, before.app)
        except Interrupted as e:
            raise Interrupted(f"{done} Nur das Zurückwechseln fehlt. {e}", e.code, e.cause) from e
        except ToolError as e:
            return replace(output, text=f"{output.text}\nDas Zurückwechseln ging nicht: {e}")
        self._view = None  # the numbers on the picture belong to a window that is covered now
        name = "das vorherige Fenster" if self._hides(before) else before.app
        note = f"Danach ist wieder {name} im Vordergrund. Sieh vor einem Klick neu hin."
        return replace(output, text=f"{output.text}\n{note}")

    def _handle(
        self, task: Literal["activate", "place", "close"], windows: list[dict[str, Any]]
    ) -> None:
        goes_on, self._goes_on = self._goes_on, True
        self._ignored += self._steering.handle(
            task, windows, self._stops, quiet=self._pause, goes_on=goes_on
        )
        self._turn = self._current_turn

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
        if not self._own_focus and self._focus().app == wanted.app:
            return
        app = identify(wanted.app, 0) if wanted.app != OWN else None
        if app := app or self._chosen:
            self._bring_up(app)
        elif wanted.app != OWN:
            with _step("Zurück zum vorherigen Fenster"):
                self._play([*_pressed("alt+tab"), ["wait", 600]])

    def _check_place(
        self,
        action: Action,
        wanted: Control,
        arguments: Steps,
        app: App | None,
        *,
        is_named: bool,
    ) -> None:
        """What the user has permitted must not end up in another window or in a password field."""
        if isinstance(arguments, Target) and wanted.window_id:
            spot, found = self._spot(arguments), self._inventory()
            hit = self._hit(found, spot.x, spot.y)
            if isinstance(arguments, Drag):
                end = self._spot(arguments.end)
                if (other := self._hit(found, end.x, end.y)) is None or other != hit:
                    raise ToolError(CHANGED, "WINDOW_CHANGED")
            if (
                hit is None
                or hit.id != wanted.window_id
                or not _same_title(hit.title, wanted.window)
            ):
                raise ToolError(CHANGED, "WINDOW_CHANGED")
            if self._focus().app == "gnome-shell":
                raise ToolError("Vor den Fenstern ist ein Dialog von GNOME. Geklickt wurde nichts.")
            if reason := refusal(replace(wanted, window=hit.title), self._grant):
                raise ToolError(reason)
            return
        name, window, plugin, is_password, window_id, _ = self._focus()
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
        if wanted.window_id and window_id != wanted.window_id:
            # For example a question of the program, or another window with the same name.
            raise ToolError(
                f"Im Vordergrund ist ein anderes Fenster von {name}, vielleicht ein Dialog. "
                "Eingegeben wurde nichts. Sieh erst neu hin.",
                "WINDOW_CHANGED",
            )
        # The title of a terminal changes with every command.
        was_approved = action.approved and wanted.window and plugin != "terminal"
        if (not is_named or was_approved) and not _same_title(window, wanted.window):
            raise ToolError(CHANGED, "WINDOW_CHANGED")
        if reason := refusal(replace(wanted, window=window), self._grant):
            raise ToolError(reason)

    def _events(
        self, arguments: Steps, app: App | None, window_id: int, can_paste: bool
    ) -> list[list[Any]]:
        match arguments:
            case Click():
                spot = self._spot(arguments)
                assert self._view
                width, height = self._view.size
                button = {"left": LEFT, "right": RIGHT}[arguments.button]
                click = [["button", button, 1], ["wait", 40], ["button", button, 0]]
                again = [["wait", 60], *click] if arguments.double else []
                return [["move", spot.x / width, spot.y / height], ["wait", 80], *click, *again]
            case Drag():
                assert self._view
                width, height = self._view.size
                a, b = (self._spot(part) for part in (arguments, arguments.end))
                # A program takes it for a drag only after a few pixels, and some need a moment.
                way = [
                    [
                        "move",
                        (a.x + (b.x - a.x) * n / 8) / width,
                        (a.y + (b.y - a.y) * n / 8) / height,
                    ]
                    for n in range(1, 9)
                ]
                return [
                    ["move", a.x / width, a.y / height], ["wait", 80],
                    ["button", LEFT, 1], ["wait", 150], *way, ["wait", 200], ["button", LEFT, 0],
                ]  # fmt: skip
            case Scroll():
                step = 1 if arguments.direction == "down" else -1
                found = self._inventory()
                window = found.get(window_id)
                centre = found.centre(window) if window else (0.5, 0.5)
                if centre is None:
                    raise ToolError(ELSEWHERE)
                return [["move", *centre], *([["scroll", VERTICAL, step]] * arguments.steps)]
            case PressKeys():
                keys = _pressed(canonical(arguments.keys))
                return [event for _ in range(arguments.times) for event in (*keys, ["wait", 40])]
            case TypeText():
                is_terminal = self._focus().plugin == "terminal"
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

    # Opening programs and switching to them

    def can_open(self, arguments: OpenApp) -> bool:
        """Whether to look for an open window first. Otherwise, the program is only started."""
        if not self._plugins.is_on(CONTROL):
            return False
        # A password safe may be started, but CGD never operates its window.
        return refusal(Control("switch", find(arguments.name).name)) is None

    def _open(self, wanted: Control, arguments: OpenApp) -> ToolOutput:
        """An open window is used again, but not a tab that contains something else."""
        app = find(arguments.name)
        plan, window, why = self._plan(app, arguments.new)
        if plan == "current":
            window = self._inventory().get(wanted.window_id)
        was_open = self._bring_up(app, new_window=plan == "window", window=window)
        self._view = self._print = None  # the numbers belong to what was in front before
        if was_open and plan == "tab" and is_secluded(app, self._focus().title):
            plan, why = "window", "das offene Fenster ist ein privates"
            self._bring_up(app, new_window=True)
        is_sure = self._focus().app == app.name
        front = (
            "und ist jetzt im Vordergrund"
            if is_sure
            else "und wurde nach vorn geholt. Es verrät aber nicht, ob es wirklich vorn ist: Prüfe "
            "das mit look_at_screen"
        )
        if not is_sure and self._is_unmoved:
            front += ". Auf dem Bildschirm hat sich dabei fast nichts geändert"
        code = ""
        if not was_open:
            state = f"{app.name} war nicht offen, wurde gestartet {front}."
        elif plan == "window":
            state = f"{app.name} war schon offen, wurde um ein neues Fenster gebeten {front}."
            state += f" Grund: {why}." if why else ""
            if not self._inventory().is_complete:
                state += " Ob es ein neues Fenster ist, verrät GNOME nicht."
        else:
            state = f"{app.name} war schon offen {front}. Ein neues Fenster gibt es nicht."
            if plan == "tab":
                done, code = self._new_tab(app, wanted)
                state += f" {done}"
        if not code:
            self._opened.add(app.name)
        return ToolOutput(f"{state} {not_entered(app.name)}", code=code, is_failed=bool(code))

    def _plan(
        self, app: App, new: Literal["auto", "current", "tab", "window"]
    ) -> tuple[Literal["current", "tab", "window"], Window | None, str]:
        """How to open a program that may be open, in which window, and why in a new one."""
        if new == "auto":
            is_going_on = app.name in self._opened
            plan = "current" if is_going_on or not shortcut(app) else "tab"
        else:
            plan = new
        found = self._inventory()
        windows = found.of(app.name)
        if plan != "tab" or not shortcut(app) or not (found.is_complete and windows):
            return plan, None, ""
        usable = [w for w in windows if not self._hides(w)]
        window, why = suitable(app, usable, found, may_move=new == "tab")
        return ("tab", window, "") if window else ("window", None, why)

    def _new_tab(self, app: App, wanted: Control) -> tuple[str, str]:
        """What has happened, and a code if it did not work."""
        if not (keys := shortcut(app)):
            return "Neue Tabs kennt CGD in diesem Programm nicht. Nimm das offene Fenster.", ""
        name, title, *_ = self._focus()
        self._check_still_front(app)
        if is_blank(app, title):
            return "Der offene Tab ist leer und wird benutzt.", ""
        if reason := refusal(replace(wanted, kind="keys", text=keys, window=title), self._grant):
            raise ToolError(reason)
        before, _ = self._picture()
        with _step(f"Neuer Tab in {app.name}"):
            self._play(_pressed(keys))
        has_changed_view = self._reacts(before, LookAtScreen(), None)
        self._check_still_front(app)
        if has_changed_view and self._is_retitled(app, title if name else ""):
            now = self._focus().title
            is_shown = now and not self._is_private(app.name, now, app.plugin, None)
            title_now = f" Titel: „{without_secrets(now)[:TITLE]}“." if is_shown else ""
            if app.kinds & OFFICE:
                return (
                    "Ein neues, leeres Dokument ist offen, in einem eigenen Fenster, weil das "
                    f"Programm keine Tabs hat.{title_now}",
                    "",
                )
            return f"Ein neuer Tab ist offen.{title_now}", ""
        return (
            "Ein neuer Tab ist nicht zu sehen, vorn ist noch dasselbe wie vorher. Gib dort nichts "
            "ein. Vielleicht wartet ein Dialog, oder das Programm zeigt ein Vollbild: Sieh mit "
            "look_at_screen nach. Lässt sich das nicht ohne Verlust beenden, nimm open_app mit "
            "new window. [NO_STATE_CHANGE]",
            "NO_STATE_CHANGE",
        )

    def _check_still_front(self, app: App) -> None:
        name = self._focus().app
        if name != app.name and not (not name and self._chosen == app):
            raise ToolError(CHANGED, "WINDOW_CHANGED")

    def _is_retitled(self, app: App, before: str) -> bool:
        """A moving picture in the old tab is no new tab. Its title tells, a moment later."""
        if not before or not app.kinds & RETITLED:
            return True
        end = time.monotonic() + SWITCH_SECONDS
        while _same_title(self._focus().title, before):
            if time.monotonic() > end or self._stops():
                return False
            time.sleep(0.1)
        return True

    def _check_tab(self, wanted: Control, app: App) -> None:
        """Nothing is entered in a tab that CGD has neither opened nor seen for this task."""
        if not shortcut(app) or refusal(wanted) or not self._has_window(app):
            return
        front = self._focus()
        title = wanted.window or (front.title if front.app == app.name else "")
        known = self._tabs.get(app.name)
        is_other = bool(known and title and app.kinds & WRITTEN_IN) and not _same_title(
            title, known or ""
        )
        if (known is not None and not is_other) or is_blank(app, title):
            return
        raise ToolError(
            f"Noch nichts eingegeben: In {app.name} ist schon etwas offen, das vielleicht nicht zu "
            "dieser Aufgabe gehört. Für etwas Neues rufe open_app auf, das öffnet dort einen "
            "leeren Tab. Soll es genau in das, was offen ist, sieh es dir zuerst mit "
            "switch_to_app an. Danach gib den Text noch einmal ein.",
            "TAB_IN_USE",
        )

    def _remember_tab(self) -> None:
        """What is in front now is known to the model, or was opened for its task."""
        front = self._focus()
        name = front.app or (self._chosen.name if self._chosen else "")
        if name and not is_own(name, front.title):
            is_private = self._is_private(name, front.title, front.plugin, None)
            self._tabs[name] = "" if is_private else front.title

    def show_page(
        self, action: Action, open_page: Callable[[], str], cancelled: Callable[[], bool]
    ) -> str:
        """Open a web page. An open browser takes it as a new tab, and then comes to the front."""
        app = usual_browser() if self._plugins.is_on(CONTROL) else None
        if app is None or not self._has_window(app):
            return open_page()
        done = (
            f"{open_page()} {app.name} war schon offen und nimmt sie normalerweise als neuen Tab."
        )
        if action.turn_id is not None and action.turn_id == self._interrupted_turn:
            return done  # the user has not agreed to going on with mouse and keyboard
        wanted = Control("switch", app.name)
        title = f"Wechseln zu: {app.name}"
        switch = replace(action, title=title, url="", app=None, control=wanted, plugin=app.plugin)
        try:
            self.execute(switch, OpenApp(name=app.name, new="current"), cancelled)
        except Interrupted as e:
            raise Interrupted(f"{done} {e}", e.code, e.cause) from e
        except ToolError as e:
            return f"{done} Nach vorn holen ging nicht: {e}"
        return done

    def show_web_app(
        self,
        action: Action,
        service: WebApp,
        open_page: Callable[[str, App | None], str],
        cancelled: Callable[[], bool],
    ) -> ToolOutput:
        """Use the tab that is open if it can be seen, or open one, and check what it shows."""
        name = f"{service.name} (Webanwendung)"
        if not self._plugins.is_on(CONTROL):
            open_page(action.url, None)
            state = "Ob die Seite geladen ist, kann CGD ohne Maus- & Tastatursteuerung nicht sehen."
            self._log.add(action.title, "Browser", "ausgeführt, nicht bestätigt")
            return ToolOutput(f"{name} wurde im Browser geöffnet. {state}", code="UNCONFIRMED")
        outcome, code = "fehlgeschlagen", ""
        browser, is_open = self._browser()
        try:
            window = self._tab_of(service) if action.call.arguments.get("new") != "tab" else None
            if window and (app := self._named_browser(window.app)):
                browser = app
                wanted = self._meant(Control("switch", app.name), window)
                done = f"{name} war in {app.name} schon offen."
                if problem := self._switch(action, app, wanted, cancelled):
                    outcome, code = "nicht bestätigt", "FOCUS_FAILED"
                    text = f"{done} Nach vorn holen ging nicht: {problem} [{code}]"
                    return ToolOutput(text, code=code, is_failed=True)
                outcome = "erledigt"
                return ToolOutput(f"{done} Das Fenster ist jetzt im Vordergrund.")
            if cancelled():
                raise ToolError("Abgebrochen, geöffnet wurde nichts.")
            # A certain page of a service is opened, even if another one is open in some tab.
            is_any = (known := named(service.name)) is not None and known.url == action.url
            how = ""
            if browser and is_open and is_any and action.call.arguments.get("new") != "tab":
                how = self._switch_to_tab(action, service, browser, cancelled)
            if browser and how:
                done = f"{name} war in {browser.name} schon offen, in einem anderen Tab. {how}"
                output = self._check_page(service, browser, done, "", set(), cancelled)
                code = output.code
                outcome = "fehlgeschlagen" if output.is_failed else "erledigt"
                return output
            usual = usual_browser()
            before = {w.title for w in self._inventory().windows}
            if browser:
                self._note_visible(browser)
            open_page(action.url, browser if browser != usual else None)
            if browser:
                self._note_tab(service, browser)
            where = f"in {browser.name}" if browser else "im Browser"
            how = f"{where}, in einem neuen Tab" if is_open else f"{where}, der nicht offen war"
            done = f"{name} ist nicht installiert und wurde {how} geöffnet."
            if action.call.name != "open_app":
                done = f"{name} wurde {how} geöffnet."
            problem = ""
            if browser and is_open:
                problem = self._switch(action, browser, Control("switch", browser.name), cancelled)
            output = self._check_page(service, browser, done, problem, before, cancelled)
            code = output.code
            outcome = "fehlgeschlagen" if output.is_failed else "erledigt"
            outcome = "ausgeführt, nicht bestätigt" if code == "UNCONFIRMED" else outcome
            return output
        except Interrupted as e:
            outcome, code = "durch Nutzer unterbrochen", e.code
            raise
        finally:
            self._log.add(
                without_secrets(action.title),
                browser.name if browser else "Browser",
                outcome,
                cause=code,
            )

    def _note_visible(self, browser: App) -> None:
        """Another page is about to cover it."""
        for window in self._inventory().of(browser.name):
            title = _without_browser(window.title, browser)
            service = next((s for s in KNOWN if s.is_in(title)), None)
            if service and not is_secluded(browser, window.title):
                self._known_tabs.setdefault(service.name, browser.name)

    def _note_tab(self, service: WebApp, browser: App) -> None:
        """A new tab is the last one."""
        if named(service.name) is None:
            return
        self._known_tabs.pop(service.name, None)
        self._known_tabs[service.name] = browser.name

    def _switch_to_tab(
        self, action: Action, service: WebApp, browser: App, cancelled: Callable[[], bool]
    ) -> str:
        """How a hidden tab was reached, or an empty text: then the page is opened again."""
        if action.turn_id is not None and action.turn_id == self._interrupted_turn:
            return ""
        is_known = self._known_tabs.get(service.name) == browser.name
        if not is_known and self._window_of(browser) is None:
            return ""  # without the place of the window, nobody knows where its tabs are
        wanted = self._meant(Control("switch", browser.name), self._window_of(browser))
        title = f"Tab suchen: {service.name} in {browser.name}"
        switch = replace(
            action, title=title, url="", app=None, control=wanted, plugin=browser.plugin
        )
        try:
            return self.execute(switch, ShowTab(service=service.name), cancelled).text
        except Interrupted:
            raise
        except ToolError as e:
            if cancelled():
                raise
            if e.code != "TAB_NOT_FOUND":
                self._ignored.append(f"{e.code} bei der Suche nach dem Tab")
            return ""

    def _show_tab(self, arguments: ShowTab, wanted: Control) -> ToolOutput:
        service, browser = named(arguments.service), self._named_browser(wanted.app)
        assert service and browser
        self._bring_up(browser)
        return ToolOutput(self._reach_tab(service, browser))

    def _reach_tab(self, service: WebApp, browser: App) -> str:
        """Bring a tab to the front: shortcuts first, then the mouse. Each step is checked by the
        title, and nothing is pressed while something else or something confidential is in front."""

        def front() -> Front:
            now = self._focus()
            if now.app != browser.name:
                raise ToolError(CHANGED, "WINDOW_CHANGED")
            return now

        def is_closed(now: Front) -> bool:
            """Confidential or private pages get no input, not even to leave them."""
            return bool(self._hidden(*now[:3])) or is_secluded(browser, now.title)

        def is_there() -> bool:
            return service.is_tab(_without_browser(front().title, browser))

        def is_steady() -> bool:
            _sleep(STEADY_SECONDS, self._stops)
            return is_there()

        if is_there() and is_steady():
            return "Der Tab ist im Vordergrund."
        is_known = self._known_tabs.get(service.name) == browser.name
        tried: list[str] = []
        if not is_closed(front()) and (is_known or self._tab_label(service, front())):
            self._view = self._print = None
            for keys in self._tab_keys(service, browser):
                tried.append(shown(keys))
                if self._go_through_tabs(keys, front, is_there, is_closed) and is_steady():
                    return f"Der Tab ist im Vordergrund, erreicht mit {shown(keys)}."
            for _ in range(MOUSE_TRIES):
                now = front()
                if is_closed(now) or not (label := self._tab_label(service, now)):
                    break
                if "Klick auf den Tab" not in tried:
                    tried.append("Klick auf den Tab")
                if self._click_item(now, *label):
                    wait_until(is_there, TAB_SECONDS, self._stops)
                    if is_there() and is_steady():
                        return "Der Tab ist im Vordergrund, erreicht mit einem Klick auf ihn."
        self._known_tabs.pop(service.name, None)
        how = f" Versucht: {', '.join(tried)}." if tried else ""
        raise ToolError(
            f"Ein Tab mit {service.name} ist in {browser.name} nicht zu finden.{how} Öffne die "
            f"Seite mit open_app, name „{service.name}“.",
            "TAB_NOT_FOUND",
        )

    def _tab_keys(self, service: WebApp, browser: App) -> tuple[str, str]:
        """Backwards if the tab is to the left. In some browsers, Ctrl+Tab goes by the last use
        and never gets further than two tabs; the second shortcut always goes from left to right."""
        names = list(self._known_tabs)
        title = _without_browser(self._focus().title, browser)
        now = next((n for n in names if (s := named(n)) and s.is_tab(title)), None)
        if now and service.name in names and names.index(service.name) < names.index(now):
            return "ctrl+shift+tab", "ctrl+pageup"
        return "ctrl+tab", "ctrl+pagedown"

    def _go_through_tabs(
        self,
        keys: str,
        front: Callable[[], Front],
        is_there: Callable[[], bool],
        is_closed: Callable[[Front], bool],
    ) -> bool:
        """Until the tab is found, the first one is back, or the keys have no effect."""
        begin, unchanged = front().title, 0
        for _ in range(TABS):
            now = front()
            if self._stops() or is_closed(now):
                return False
            self._play(_pressed(keys))
            title = now.title

            def has_changed_title(before: str = title) -> bool:
                return front().title != before

            wait_until(has_changed_title, TAB_SECONDS, self._stops)
            if is_there():
                return True
            unchanged = unchanged + 1 if front().title == title else 0
            if unchanged > 1 or (not unchanged and _same_title(front().title, begin)):
                return False
        return False

    def _tab_label(self, service: WebApp, front: Front) -> tuple[View, Item] | None:
        """The text of a tab, only in the bar with the tabs at the top of the window."""
        image, found = self._picture()
        window = found.get(front.window_id)
        box = found.pixels_of(window, image.size) if window else None
        if box is None or self._hidden(*front[:3]):
            return None
        left, top, right, bottom = box
        end = min(bottom, top + round(STRIP * found.scale(image.width)))
        strip = read(image.crop((left, top, right, end)), self._grant)
        for item in strip.items:
            text = re.sub(r"\s*(?:[x×✕]|…|\.{2,})\s*$", "", item.text)
            is_cut = len(letters(text)) >= 6 and letters(service.name).startswith(letters(text))
            if service.is_in(text) or is_cut:
                self._seen = found
                place = replace(
                    item,
                    left=item.left + left, right=item.right + left,
                    top=item.top + top, bottom=item.bottom + top,
                )  # fmt: skip
                return View(image, (place,)), place
        return None

    def _show_page_of(self, hidden: tuple[WebApp, App], wanted: Control) -> Control:
        """Bring the page to the front and wait for it. Returns what is there now."""
        service, browser = hidden
        if window := self._tab_of(service):  # in front of another window, not another tab
            self._raise(window.id, window.app)
        with _step(f"Zum Tab mit {service.name} wechseln"):
            how = self._reach_tab(service, browser)
        self._log.add(f"Tab: {service.name}. {how}", browser.name, "erledigt")

        def page() -> str:
            return service.page(_without_browser(self._focus().title, browser))

        wait_until(lambda: page() != "other", LOAD_SECONDS, self._stops)
        match page():
            case "login":
                raise ToolError(
                    f"{service.name} zeigt die Anmeldung. Der Nutzer meldet sich selbst an; sag "
                    "ihm das. Bis dahin ist dort nichts zu lesen.",
                    "LOGIN_NEEDED",
                )
            case "broken":
                raise ToolError(f"{service.name} zeigt eine Fehlerseite.", "PAGE_NOT_LOADED")
            case "other":
                raise ToolError(
                    f"{service.name} lädt noch. Mach erst mit dem anderen weiter und versuch es "
                    "danach noch einmal.",
                    "STILL_LOADING",
                )
            case _:
                self._wait_until_still()
        front = self._focus()
        return replace(
            wanted, app=front.app, window=front.title, window_id=front.window_id, is_password=False
        )

    def _wait_until_still(self) -> None:
        """A page has its title before its contents."""
        end = time.monotonic() + STEADY_AT_MOST
        before, same = self._picture()[0], 0
        while same < 2 and time.monotonic() < end and not self._stops():
            _sleep(STEADY_SECONDS, self._stops)
            now = self._picture()[0]
            same = 0 if differs(before, now) else same + 1
            before = now

    # Settings of the computer

    def _press_system(self, action: Action, wanted: Control, arguments: PressKeys) -> ToolOutput:
        """Keys that GNOME takes itself, whatever is in front. The real value is read afterwards."""
        keys = wanted.text
        if wanted.triggers == PANEL_KEYS:
            return self._show_panel("")
        if self._tries["system", keys] >= MOUSE_TRIES:
            raise ToolError(
                f"Nicht ausgeführt: {shown(keys)} blieb schon {MOUSE_TRIES}-mal ohne messbare "
                "Wirkung. Nimm open_settings mit click oder drag, oder sag dem Nutzer, was "
                "gemessen wurde.",
                "REPEAT_BLOCKED",
            )
        name = OF_KEY.get(keys, "")
        before, picture = measured(name) if name else {}, self._picture()[0]
        problem = ""
        try:
            with _step(shown(keys)):
                self._play(
                    [e for _ in range(arguments.times) for e in (*_pressed(keys), ["wait", 60])]
                )
        except Interrupted:
            raise
        except ToolError as e:
            problem = f" {e}"
        told: list[str] = []
        if not problem and before.get(name):

            def has_new_value() -> bool:
                told[:] = changes(before, measured(name))
                return bool(told)

            wait_until(has_new_value, MEASURE_SECONDS, self._stops)
        elif not problem and (wanted.triggers == "own" or wanted.runs):
            # A program needs a moment until its window is there.
            wait_until(lambda: differs(picture, self._picture()[0]), SWITCH_SECONDS, self._stops)
        elif not problem:
            _sleep(SETTLE_SECONDS, self._stops)
        if told:
            return ToolOutput(f"{action.title}: erledigt. Gemessen: {told[0]}.")
        value = before.get(name, "")
        ends = (keys.endswith("up"), "100 %"), (keys.endswith("down"), "0 %")
        if not problem and any(is_way and value == end for is_way, end in ends):
            return ToolOutput(
                f"{action.title}: {name} steht schon bei {value}, mehr geht so nicht."
            )
        if not problem and not value and differs(picture, self._picture()[0]):
            return self._look(
                f"{action.title}: ausgeführt, der Bildschirm hat sich geändert. Messen lässt sich "
                "das nicht: Prüfe es am Bild."
            )
        self._tries["system", keys] += 1
        state = f"{name} ist unverändert {value}." if value else ""
        if name and not value:
            state = f"{name} ist auf diesem Computer nicht messbar."
        text = f"{action.title}: ohne messbare Wirkung.{problem} {state} [NO_STATE_CHANGE]"
        if name in (VOLUME, MICROPHONE, BRIGHTNESS):
            output = self._show_panel(
                f"{text} Deshalb jetzt mit der Maus: Zieh den Regler (drag mit x, y und to_x, "
                "to_y) oder klicke den Schalter an. Ist hier keiner, nimm open_settings mit sound "
                "oder display.\n"
            )
            return replace(output, code=output.code or "NO_STATE_CHANGE")
        return replace(self._look(text), code="NO_STATE_CHANGE")

    def _fine_tune(
        self,
        arguments: Steps,
        slide: tuple[Spot, Spot],
        before: Mapping[str, str],
        now: Mapping[str, str],
        front: Front,
    ) -> bool:
        """Bring a slider to the percentage that is wanted, by the values that were measured.

        Returns whether it was moved again. A place that is read off a picture is never exact.
        """
        goal = (
            re.search(r"(?<!\d)(\d{1,3})\s*(?:%|prozent|percent)", arguments.goal, re.I)
            if (isinstance(arguments, Drag))
            else None
        )
        names = [n for n in now if before.get(n) != now[n] and _percent(now[n]) is not None]
        if goal is None or len(names) != 1 or self._view is None or int(goal[1]) > 150:
            return False
        name, wanted, was_moved = names[0], int(goal[1]), False
        (x0, y, *_), (x1, *_) = slide
        old, new = _percent(before.get(name, "")), _percent(now[name])
        for _ in range(MOUSE_TRIES):
            if old is None or new is None or abs(new - wanted) <= 1 or old == new:
                break
            x2 = round(x1 + (wanted - new) * (x1 - x0) / (new - old))
            image, _found = self._picture()
            if not 0 < x2 < image.width or self._focus()[:2] != front[:2] or self._stops():
                break
            a, b, height = x1 / image.width, x2 / image.width, y / image.height
            self._play(
                [
                    ["move", a, height],
                    ["wait", 80],
                    ["button", LEFT, 1],
                    ["wait", 80],
                    ["move", b, height],
                    ["wait", 80],
                    ["button", LEFT, 0],
                ]
            )
            was_moved = True
            _sleep(SETTLE_SECONDS, self._stops)
            x0, x1, old, new = x1, x2, new, _percent(measured().get(name, ""))
        return was_moved

    def _show_panel(self, done: str) -> ToolOutput:
        """Open the quick settings. Only what is then read on them counts as open."""
        if reason := refusal(Control("look", self._focus().app)):
            raise ToolError(reason)
        with _step("Systempanel öffnen"):
            how = self._open_panel()
        self._has_panel = True
        output = self._look(f"{done}{how}")
        if not self._has_panel:
            return replace(output, code="PANEL_FAILED", is_failed=True)
        return output

    def _panel_is_open(self) -> bool:
        image, found = self._picture()
        left, bottom = _corner(found, image)
        items = read(image.crop((left, 0, image.width, bottom)), self._grant).items
        return shows_panel(i.text for i in items)

    def _open_panel(self) -> str:
        if self._panel_is_open():
            return "Das Systempanel ist offen."
        self._view = self._print = None
        known = (k for k, s in shortcuts().items() if s.action == PANEL_KEYS)
        keys = next(known, USUAL_PANEL_KEYS)
        self._play(_pressed(keys))
        if wait_until(self._panel_is_open, PANEL_SECONDS, self._stops):
            return f"Das Systempanel ist offen, geöffnet mit {shown(keys)}."
        tried = shown(keys)
        found = self._inventory()
        if found.region and found.is_complete and found.mode == "normal":
            _, top, width, height = found.region
            x, y = 1 - 24 / width, 12 / height
            # Only if there is a bar. Otherwise, the button that closes a window could be there.
            if found.work_area[1] > top + 12 and found.at(x, y) is None:
                tried += ", Klick oben rechts in der Leiste"
                button = [["button", LEFT, 1], ["wait", 40], ["button", LEFT, 0]]
                self._play([["move", x, y], ["wait", 80], *button])
                if wait_until(self._panel_is_open, PANEL_SECONDS, self._stops):
                    return "Das Systempanel ist offen, geöffnet mit einem Klick in der Leiste."
        raise ToolError(
            f"Das Systempanel ist nicht zu erkennen. Versucht: {tried}. Nimm stattdessen "
            "open_settings mit der passenden Seite, zum Beispiel sound oder wifi.",
            "PANEL_FAILED",
        )

    def _close_panel(self) -> None:
        """An open menu in it takes the first Escape."""
        for _ in range(2):
            self._play(_pressed("escape"))
            _sleep(SETTLE_SECONDS, self._stops)
            if not self._panel_is_open():
                break
        self._has_panel = False

    def _open_settings(self, page: str) -> ToolOutput:
        app = _settings()
        name = f"gnome-{PAGES[page]}-panel"
        entry = next((a for a in installed(name) if a.id == name), None)
        with _step("Einstellungen öffnen"):
            start(entry or app)  # an open window goes to the page
            if not self._comes_up(app, START_SECONDS):
                self._bring_up(app)
        self._wait_until_still()
        done = f"Einstellungen geöffnet, Seite {page}."
        if entry is None:
            done = (
                f"Einstellungen geöffnet. Die Seite {page} gibt es nicht einzeln: Wähle sie dort."
            )
        output = self._look(done)
        if page != "shortcuts":
            return output
        for _ in range(MOUSE_TRIES):
            view, front = self._view, self._focus()
            if view is None:
                return output
            row = next((i for i in view.items if SHORTCUTS.search(i.text)), None)
            if row is None or not self._click_item(front, view, row):
                break
            self._wait_until_still()
            output = self._look("Einstellungen geöffnet, Liste der Tastenkürzel.")
            if not self._sees(SHORTCUTS):
                return output
        hint = (
            "Scrolle zu „View and Customize Shortcuts“ oder „Tastenkürzel anzeigen“ und klicke es "
            "an."
        )
        return replace(output, text=f"{hint}\n{output.text}")

    def _sees(self, what: re.Pattern[str]) -> bool:
        return self._view is not None and any(what.search(i.text) for i in self._view.items)

    # Several programs at once

    def prepare_launch(self, call: ToolCall, arguments: OpenApps) -> Action:
        title = f"Gleichzeitig öffnen: {', '.join(each.name for each in self._resolved(arguments))}"
        control = Control("launch", needs_input=False)
        return Action(call, Risk.REVERSIBLE, title, control=control)

    def _resolved(self, arguments: OpenApps) -> list[Launch]:
        """What is meant by each name. One that cannot be opened does not stop the others."""
        found: list[Launch] = []
        for name in arguments.names:
            launch = Launch(name.strip())
            try:
                if service := missing_web_app(name):
                    launch.name, launch.service = service.name, service
                else:
                    launch.app = find(name)
                    launch.name = launch.app.name
            except ToolError as e:
                launch.fail(f"{e}")
            if launch.name not in [other.name for other in found]:
                found.append(launch)
        return found

    def launch(
        self,
        action: Action,
        arguments: OpenApps,
        open_page: Callable[[str, App | None], str],
        cancelled: Callable[[], bool],
    ) -> ToolOutput:
        """Start everything that is not open yet, side by side and without any input."""
        with self._lock:
            self._begin_turn(action)
        launches = self._resolved(arguments)
        browser, is_browser_open = self._browser()
        if browser and is_browser_open and self._plugins.is_on(CONTROL):
            self._note_visible(browser)
        for launch in launches:
            self._judge_launch(launch, browser, is_browser_open=is_browser_open)
        if cancelled():
            raise ToolError("Abgebrochen, geöffnet wurde nichts.")
        pages = [launch for launch in launches if not launch.state and launch.service]
        programs = [launch for launch in launches if not launch.state and launch.app]
        usual = usual_browser()
        is_cold = len(pages) > 1 and not is_browser_open

        def open_pages() -> None:
            for number, launch in enumerate(pages):
                if cancelled():
                    return
                assert launch.service
                open_page(launch.service.url, browser if browser != usual else None)
                if browser:
                    self._note_tab(launch.service, browser)
                if browser and is_cold and not number:
                    # A browser that is just starting does not take a second page yet.
                    wait_until(partial(self._is_open, browser), START_SECONDS, cancelled)

        def starter(app: App) -> Callable[[], None]:
            return lambda: None if cancelled() else start(app)

        jobs = [([launch], starter(launch.app)) for launch in programs if launch.app]
        begin = time.monotonic()
        longest = LAUNCH_SECONDS + (START_SECONDS if is_cold else 0)
        start_all([*([(pages, open_pages)] if pages else []), *jobs], longest)
        if cancelled():
            raise ToolError("Abgebrochen. Was schon gestartet war, bleibt offen.")
        for launch in programs:
            if not launch.is_failed:
                self._launched.add(launch.name)
                self._opened.add(launch.name)
        left = max(0.0, LAUNCH_SECONDS - (time.monotonic() - begin))
        # Windows that appear later would take the focus away from the first one that is read.
        waiting = [each.app for each in programs if each.app and not each.is_failed]
        waiting += [browser] if browser and any(not each.is_failed for each in pages) else []
        wait_until(lambda: all(map(self._is_open, waiting)), left, cancelled)
        for launch in launches:
            if not launch.state:
                host = launch.app or browser
                is_up = host is not None and self._is_open(host)
                where = (
                    f" in {browser.name}, in einem eigenen Tab"
                    if launch.service and browser
                    else ""
                )
                launch.state = f"{'lädt' if is_up else 'startet noch'}{where}."
            outcome = "fehlgeschlagen" if launch.is_failed else "erledigt"
            self._log.add(f"Gleichzeitig öffnen: {launch.name}", launch.name, outcome)
        lines = [f"- {launch.name}: {launch.state}" for launch in launches]
        is_failed = all(launch.is_failed for launch in launches)
        rest = (
            "Eingegeben und gelesen wurde noch nichts. Arbeite sie jetzt nacheinander ab. Nach "
            "vorn holt sie das Werkzeug selbst: check_messages für WhatsApp, read_all mit app für "
            "den Rest, sonst open_app mit demselben Namen. Was nicht geöffnet ist, versuch einmal "
            "mit open_app."
        )
        return ToolOutput(
            "\n".join([f"{action.title}", *lines, rest]),
            code="LAUNCH_FAILED" if is_failed else "",
            is_failed=is_failed,
        )

    def _judge_launch(self, launch: Launch, browser: App | None, *, is_browser_open: bool) -> None:
        """Whether it is open already, or must not be started together with others."""
        if launch.state:
            return
        app = launch.app or browser
        if app and not self._plugins.is_on(app.plugin):
            name = self._plugins.state(app.plugin).name
            return launch.fail(f"Das Plugin „{name}“ ist aus. open_app fragt den Nutzer danach.")
        if launch.app:
            if "PackageManager" in launch.app.kinds:
                return launch.fail("Das Software-Center bleibt zu. [STORE_BLOCKED]")
            if refusal(Control("switch", launch.app.name)):
                return launch.fail("Ein Programm mit Zugangsdaten öffnet nur open_app, einzeln.")
            if self._is_open(launch.app):
                launch.state = "war schon offen."
            elif launch.app.name in self._launched:
                launch.state = "startet noch."
        elif launch.service and is_browser_open and self._plugins.is_on(CONTROL):
            is_known = bool(browser and self._known_tabs.get(launch.service.name) == browser.name)
            if self._tab_of(launch.service) or is_known:
                launch.state = "war schon offen, als Tab im Browser."

    def _browser(self) -> tuple[App | None, bool]:
        """The one for a web application, and whether it is open. An open one comes first."""
        usual = usual_browser()
        others = [a for a in installed() if "WebBrowser" in a.kinds and a != usual]
        for app in ([usual] if usual else []) + others:
            if self._is_open(app):
                return app, True
        return usual, False

    def _named_browser(self, name: str) -> App | None:
        browsers = (a for a in installed() if "WebBrowser" in a.kinds)
        return next((a for a in browsers if a.name == name), None)

    def _tab_of(self, service: WebApp) -> Window | None:
        """A window whose visible tab shows it. Nobody tells what is in the other tabs."""
        for window in self._inventory().windows:
            app = self._named_browser(window.app)
            if app is None or self._hides(window) or is_secluded(app, window.title):
                continue
            title = _without_browser(window.title, app)
            if service.is_in(title) and service.page(title) != "broken":
                return window
        return None

    def _switch(
        self, action: Action, app: App, wanted: Control, cancelled: Callable[[], bool]
    ) -> str:
        """Bring a browser to the front. Returns why it did not work, or an empty text."""
        if action.turn_id is not None and action.turn_id == self._interrupted_turn:
            return "Der Nutzer hat selbst eingegriffen."
        title = f"Wechseln zu: {app.name}"
        switch = replace(action, title=title, url="", app=None, control=wanted, plugin=app.plugin)
        try:
            self.execute(switch, OpenApp(name=app.name, new="current"), cancelled)
        except Interrupted:
            raise
        except ToolError as e:
            return str(e)
        return ""

    def _check_page(
        self,
        service: WebApp,
        browser: App | None,
        done: str,
        problem: str,
        before: set[str],
        cancelled: Callable[[], bool],
    ) -> ToolOutput:
        """Wait for the title of the page. Its text was written by others, so it is not told."""
        end = time.monotonic() + LOAD_SECONDS
        page, is_front, title = "other", False, ""
        while not problem and browser:
            front = self._focus()
            is_front, title = front.app == browser.name, ""
            if is_front:
                title = _without_browser(front.title, browser)
                # At first, the browser still tells the title of the tab that was open before.
                page = "other" if front.title in before else service.page(title)
            if page != "other" or cancelled() or time.monotonic() > end:
                break
            time.sleep(0.1)
        match page:
            case "shown":
                return ToolOutput(f"{done} Die Seite ist geladen und im Vordergrund.")
            case "login":
                return ToolOutput(
                    f"{done} Im Vordergrund ist die Anmeldung. Der Nutzer meldet sich selbst an; "
                    "CGD gibt keine Zugangsdaten ein. Sag ihm das und warte, bis er fertig ist."
                )
            case "broken":
                text = f"{done} Der Browser zeigt aber eine Fehlerseite. [PAGE_NOT_LOADED]"
                return ToolOutput(text, code="PAGE_NOT_LOADED", is_failed=True)
            case _:
                pass
        if problem:
            why = f"Nach vorn holen ging nicht: {problem}"
        elif not is_front:
            why = "Der Browser ist nicht erkennbar im Vordergrund."
        elif not title:
            why = "Der Browser verrät den Titel der Seite nicht."
        else:
            why = f"Der Titel der Seite nennt {service.name} nicht."
        return ToolOutput(
            f"{done} {why} Ob die Seite geladen ist, ist nicht bestätigt: Prüfe es mit "
            "look_at_screen und öffne sie nicht noch einmal. [UNCONFIRMED]",
            code="UNCONFIRMED",
        )

    def _is_open(self, app: App) -> bool:
        """Without the plugin for the control, not even the windows are looked at."""
        return self._has_window(app) if self._plugins.is_on(CONTROL) else is_running(app)

    def _has_window(self, app: App) -> bool:
        """Without the extension, a program that runs is taken for one with a window."""
        found = self._inventory()
        return bool(found.of(app.name)) if found.is_complete else is_running(app)

    def _bring_up(
        self, app: App, *, new_window: bool = False, window: Window | None = None
    ) -> bool:
        """Bring the window of a program to the front, or start it. Returns whether it was open.

        An open window is always used again, unless a new one is wanted. If GNOME does not tell the
        windows, its search does the same: it brings an open program to the front, and starts any
        other.
        """
        self._is_unmoved = False
        self._minimized.pop(app.name, None)
        found = self._inventory()
        if not (new_window or found.is_complete or self._own_focus):
            name = self._focus().app
            if name == app.name:
                return True
            if not name and self._chosen == app and self._steering.is_untouched():
                return True  # CGD has put it there itself, and nobody has done anything since
        was_open = self._has_window(app)
        if not was_open and app.name in self._launched:  # not a second time
            was_open = wait_until(lambda: self._has_window(app), START_SECONDS, self._stops)
            self._launched.discard(app.name)
            if not was_open:
                raise ToolError(
                    f"{app.name} ist gestartet, zeigt aber noch kein Fenster. Mach erst mit den "
                    "anderen Programmen weiter und versuch es danach noch einmal.",
                    "STILL_LOADING",
                )
            found = self._inventory()
        if was_open and found.is_complete and not new_window:
            self._raise((window or found.of(app.name)[0]).id, app.name)
            return True
        with _step(f"{app.name} {'in den Vordergrund holen' if was_open else 'starten'}"):
            # Only if nobody tells what is in front, the picture has to show that something changed.
            is_silent = was_open and not found.is_complete and not self._focus().app
            before = decode(self._steering.frame()) if is_silent else None
            try:
                self._search(app, new_window=new_window and was_open)
            except ToolError as e:
                if e.code not in SEARCH_FAILED or self._stops():
                    raise
                if was_open:
                    is_up, tried = (False, "") if new_window else self._reach(app.name, app)
                    if not is_up:
                        raise ToolError(f"{e}{tried}", e.code, e.cause) from e
                else:
                    start(app)  # nothing is open that this could open a second time
            is_up = self._comes_up(app, SWITCH_SECONDS if was_open else START_SECONDS)
            if new_window and was_open and found.is_complete:
                self._wait_for_window(app, {w.id for w in found.of(app.name)})
            if not is_up:
                self._check_front(app, was_open=was_open)
            if before and not self._focus().app:
                after = decode(self._steering.frame())
                self._is_unmoved = not is_other_screen(before, after)
        self._searches[app.id] = 0
        self._last_app = app
        return was_open

    def _wait_for_window(self, app: App, before: set[int]) -> None:
        """Only the new one may be in front afterwards, not one that was open before."""
        end = time.monotonic() + SWITCH_SECONDS
        while not (new := [w for w in self._inventory().of(app.name) if w.id not in before]):
            if time.monotonic() > end or self._stops():
                message = f"{app.name} hat kein neues Fenster geöffnet."
                raise ToolError(message, "NO_STATE_CHANGE")
            time.sleep(0.1)
        self._raise(new[0].id, app.name)

    def _check_front(self, app: App, *, was_open: bool) -> None:
        """GNOME sometimes only announces a window instead of showing it."""
        found = self._inventory()
        if found.is_complete:
            if not (windows := found.of(app.name)):
                message = f"{app.name} hat kein Fenster geöffnet. Eingegeben wurde nichts."
                raise ToolError(message, "WINDOW_MISSING")
            return self._raise(windows[0].id, app.name)
        if name := self._focus().app:
            is_up, tried = self._reach(app.name, app)
            if is_up:
                return None
            state = "geöffnet" if was_open else "gestartet"
            raise ToolError(
                f"{app.name} ist {state}, aber im Vordergrund ist noch {name}. Eingegeben "
                f"wurde nichts.{tried} Der Nutzer kann kurz in das Fenster von {app.name} klicken.",
                "FOCUS_FAILED",
            )
        self._chosen = app
        return None

    def _search(self, app: App, *, new_window: bool) -> None:
        """Choose a program in the search of GNOME, which opens with the Super key."""
        if self._searches[app.id] >= SEARCHES:
            raise ToolError(
                f"In der Suche von GNOME wurde {app.name} schon {SEARCHES}-mal ohne Erfolg "
                "gesucht. Versuch es in dieser Antwort nicht noch einmal, sondern sag dem Nutzer, "
                "woran es lag.",
                "SEARCH_LIMIT",
            )
        # GNOME only searches in the language of the desktop. For a name in another one, it would
        # show nothing but suggestions of the software center.
        known = self._steering.look_up(app.id, [app.name, *sorted(app.titles), app.command])
        if not known["term"]:
            raise ToolError(
                f"{app.name} läuft, steht aber nicht in der Suche von GNOME. Neu gestartet wurde "
                "nichts.",
                "SEARCH_NO_MATCH",
            )
        self._searches[app.id] += 1
        try:
            self._play([["overview", True], ["wait", 300], *_typed(known["term"]), ["wait", 900]])
            place = self._find_result(app, known["name"], known["term"], known["is_first"])
            if place:
                button = [["button", LEFT, 1], ["wait", 40], ["button", LEFT, 0]]
                choose = [["move", *place], ["wait", 80], *button]
            else:
                choose = _pressed("enter")
            if new_window:  # both ways, this key asks GNOME for another window
                ctrl = MODIFIERS["ctrl"]
                choose = [["key", ctrl, 1], *choose, ["key", ctrl, 0]]
            self._play([["overview", "stays"], *choose, ["overview", False], ["wait", 300]])
        except Interrupted:
            raise  # what is on the screen now is up to the user
        except ToolError:
            self._leave_overview()
            raise

    def _find_result(
        self, app: App, name: str, term: str, is_first: bool
    ) -> tuple[float, float] | None:
        """Where to click in the search, or None if Enter chooses the program.

        Programs come first there. Below them, others add their results, also the software center,
        which offers programs with the same names. Those are never chosen.

        The picture may show names of files. It is only compared here, never kept or passed on.
        """
        for is_last in (False, True):
            image = decode(self._steering.frame())
            top = image.crop((0, 0, image.width, int(image.height * RESULTS_END)))
            items = read(top).items
            border = image.height * RESULTS_BEGIN
            is_readable = any(i.centre[1] < border and _names(i.text, term) != "" for i in items)
            below = _without_store([i for i in items if i.centre[1] >= border], app)
            hits = [i for i in below if _names(i.text, name) == "exact"] or [
                i for i in below if _names(i.text, name)
            ]
            if hits:
                break
            if not is_readable and is_first:
                return None  # on another screen, for example; what comes up is checked later
            if is_last:
                raise ToolError(
                    f"Die Suche von GNOME zeigt {app.name} nicht an. Ausgewählt wurde nichts.",
                    "SEARCH_NO_MATCH",
                )
            _sleep(SEARCH_SECONDS, self._stops)
        hit = min(hits, key=lambda i: i.top)
        row = [i for i in below if abs(i.centre[1] - hit.centre[1]) <= hit.bottom - hit.top]
        if sum(i in hits for i in row) > 1:
            raise ToolError(
                f"Die Suche von GNOME zeigt {app.name} mehrmals an. Ausgewählt wurde nichts. Der "
                "Nutzer muss sagen oder selbst anklicken, welches gemeint ist.",
                "SEARCH_AMBIGUOUS",
            )
        if min(row, key=lambda i: i.left) == hit:
            return None  # the first one is what Enter chooses
        return hit.centre[0] / image.width, hit.centre[1] / image.height

    def _leave_overview(self) -> None:
        """Also after "Stopp", so that the next key of the user goes where they expect it."""
        if self._plugins.is_on(CONTROL):
            with suppress(ToolError):
                self._steering.play(
                    [["overview", "close"]], lambda: False, quiet=self._pause, goes_on=True
                )

    def _comes_up(self, app: App, seconds: float) -> bool:
        """Wait for the window. Ends early if GNOME cannot tell which one is active."""
        begin = time.monotonic()
        while (waited := time.monotonic() - begin) < seconds and not self._stops():
            name = self._focus().app
            if name == app.name:
                return not self._own_focus
            if not name and waited > seconds / 2:
                break
            time.sleep(0.1)
        return False

    def _look(self, done: str) -> ToolOutput:
        """What the screen shows now, unless something confidential is in front."""
        app, window, plugin, _, window_id, workspace = self._focus()
        self._view = self._print = None
        if reason := self._hidden(app, window, plugin):
            return ToolOutput(f"{done}\n{reason}", Origin.SCREEN)
        image, found = self._picture()
        view = read(image, self._grant)
        if self._has_panel and not shows_panel(_at_corner(view.items, found, image)):
            self._has_panel = False
            app, window, plugin, _, window_id, workspace = self._focus()
            if reason := self._hidden(app, window, plugin):
                return ToolOutput(f"{done}\n{reason}", Origin.SCREEN)
        if self._focus()[:2] != (app, window):
            return ToolOutput(f"{done}\nDas Fenster wechselt gerade. Sieh neu hin.", Origin.SCREEN)
        if not self._has_panel and (note := self._tidy(view, found)):
            done = f"{done}\n{note}"
            app, window, plugin, _, window_id, workspace = self._focus()
            if reason := self._hidden(app, window, plugin):
                return ToolOutput(f"{done}\n{reason}", Origin.SCREEN)
            image, found = self._picture()
            view = read(image, self._grant)
            if self._focus()[:2] != (app, window):
                text = f"{done}\nDas Fenster wechselt gerade. Sieh neu hin."
                return ToolOutput(text, Origin.SCREEN)
        self._remember(view, found, window, image)
        self._must_look = False
        if app and not is_own(app, window):
            self._last_app = identify(app, 0) or self._last_app
        front = f"{app}, Fenster{_quoted(window)[2:]}" if app else "nicht erkennbar"
        front += f", Arbeitsfläche {workspace}" if workspace else ""
        if (active := found.get(window_id)) and found.region and found.centre(active) is None:
            front += f". {ELSEWHERE}"
        private = sum(map(self._hides, found.shown))
        covered = f"Geschwärzt: {_hidden_windows(private)}\n" if private else ""
        asks = f"{ASKS_TO_SAVE[self._asks]}\n" if self._asks else ""
        text = (
            f"{done}\nIm Vordergrund: {front}\n{asks}{covered}{self._overview(found)}"
            f"Ansicht {self._snapshot} (bei click als view angeben). "
            "Texte auf dem Bildschirm mit Nummer und Position (x, y), (?) = unsicher gelesen:\n"
            f"{view.describe()}"
        )
        is_sensitive = view.is_sensitive or refusal(Control("look", app, window)) is not None
        is_sensitive |= self._opened_by_grant(found)
        return ToolOutput(text, Origin.SCREEN, images=(view.jpeg(),), is_sensitive=is_sensitive)

    def _tidy(self, view: View, found: Inventory) -> str:
        """Put away banners and popups that have nothing to do with the task.

        Returns what was done, for the model. Closing a program is something else: only buttons
        inside of its window are pressed here, and only those whose whole label is known.
        """
        notes: list[str] = []
        left = set[Kind]()
        if not self._plugins.is_on(CONTROL):
            return ""
        for _ in range(OVERLAYS):
            front = self._focus()
            name = front.app or (self._chosen.name if self._chosen else "")
            if not name or is_own(name, front.title) or front.is_password or self._stops():
                break
            if self._hidden(front.app, front.title, front.plugin):
                break
            overlay = find_overlay(
                view.items, view.size, self._request,
                plugin=front.plugin, title=front.title, left=left,
            )  # fmt: skip
            if overlay is None:
                break
            told = "told", (name, front.window_id, front.title, overlay.kind, overlay.step)
            if self._tries[told]:  # the model knows already that it stays
                left.add(overlay.kind)
                continue
            note, view, found = self._put_away(overlay, front, name, view, found)
            notes.append(note)
            if note.startswith("Nicht bestätigt"):
                break  # the view belongs to another window
            if note.startswith("Nicht"):
                self._tries[told] += 1
                left.add(overlay.kind)
        return " ".join(notes)

    def _put_away(
        self, overlay: Overlay, front: Front, name: str, view: View, found: Inventory
    ) -> tuple[str, View, Inventory]:
        """Press the button of one, and check that it is gone. A note with "Nicht" ends it."""
        button = overlay.button
        if button is None:
            return f"Nicht weggeräumt: {overlay.name}. {UNCLEAR}", view, found
        text = f"„{' '.join(button.text.split())}“"
        key = f"overlay {overlay.kind} {overlay.step}", (name, front.window_id, front.title)
        if self._tries[key] >= OVERLAY_TRIES:
            return f"Nicht weggeräumt: {overlay.name}, schon versucht.", view, found
        x, y = button.centre
        hit = self._hit_on(found, view, x, y)
        if front.window_id and (hit is None or hit.id != front.window_id):
            return (
                f"Nicht weggeräumt: {overlay.name}, es gehört zu einem anderen Fenster.",
                view,
                found,
            )
        now, _ = self._picture()
        if has_changed(view, now, x, y):
            now, found = self._picture()  # something has just moved, so look once more
            return "Die Ansicht hat sich bewegt.", read(now, self._grant), found
        is_gone, later = False, view
        with _step(f"{overlay.name} wegräumen"):
            for is_again in (False, True):
                self._tries[key] += 1
                if is_again and overlay.kind != "cookies":
                    events = _pressed("escape")
                else:
                    click = [["button", LEFT, 1], ["wait", 40], ["button", LEFT, 0]]
                    place = ["move", x / view.size[0], y / view.size[1]]
                    events = [place, ["wait", 80], *click]
                self._play(events)
                _sleep(SETTLE_SECONDS, self._stops)
                after = self._focus()
                if self._hidden(after.app, after.title, after.plugin) or after.app != front.app:
                    self._log.add(f"{overlay.name}: {text}", name, "ausgeführt, nicht bestätigt")
                    return (
                        f"Nicht bestätigt: {overlay.name}, das Fenster hat gewechselt.",
                        view,
                        found,
                    )
                for _ in range(2):  # it may be fading out, and a click would go through it
                    image, found = self._picture()
                    later = read(image, self._grant)
                    if not is_there(later.items, overlay):
                        break
                    _sleep(SETTLE_SECONDS, self._stops)
                if is_gone := not is_there(later.items, overlay):
                    view = later
                    break
                if self._stops() or self._tries[key] >= OVERLAY_TRIES:
                    break
        outcome = "erledigt" if is_gone else "ohne Wirkung"
        self._log.add(f"{overlay.name}: {text}", name, outcome)
        if not is_gone:
            return f"Nicht weggeräumt: {overlay.name}, {text} blieb ohne Wirkung.", view, found
        if overlay.step == "settings":
            rest = find_overlay(
                view.items, view.size, self._request, plugin=front.plugin, title=front.title
            )
            if rest is None or rest.kind != "cookies" or rest.step != "away":
                return (
                    f"Nicht weggeräumt: {overlay.name}, {text} ist offen. {IN_SETTINGS}",
                    view,
                    found,
                )
            return f"Geöffnet: {text}.", view, found
        moved_on = "" if _same_title(after.title, front.title) else " Der Titel hat sich geändert."
        return f"Weggeräumt: {overlay.name} mit {text}.{moved_on}", view, found

    def _hit_on(self, found: Inventory, view: View, x: int, y: int) -> Window | None:
        width, height = view.size
        return found.at((x + 0.5) / width, (y + 0.5) / height)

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

    def checks(self) -> list[Check]:
        """What mouse and keyboard control needs, and what to do if it is missing."""
        try:
            found = self._steering.status()
        except ToolError as e:
            hint = f"{e} Installieren: sudo dnf install python3-gobject"
            return [Check("Verbindung zu GNOME", False, hint)]
        has_portal = found.get("portal", 0) >= 1 and found.get("has_devices", False)
        return [
            Check(
                "RemoteDesktop-Portal für Maus und Tastatur",
                has_portal,
                "GNOME bietet die Fernsteuerung an. ydotool, udev-Regeln oder Adminrechte sind "
                "nicht nötig."
                if has_portal
                else "Installieren: sudo dnf install xdg-desktop-portal-gnome, dann neu anmelden.",
            ),
            Check(
                "Bildschirm lesen",
                bool(found.get("has_screen") and found.get("has_frames")) and has_ocr(),
                "Bildschirmaufnahme und Texterkennung sind da."
                if found.get("has_screen") and found.get("has_frames") and has_ocr()
                else "Installieren: sudo dnf install pipewire-gstreamer tesseract "
                "tesseract-langpack-deu",
            ),
            Check(
                "Freigabe durch dich",
                bool(found.get("has_permission")),
                "Erteilt. GNOME zeigt während der Steuerung oben ein Symbol, mit dem du sie "
                "sofort beendest."
                if found.get("has_permission")
                else "Fehlt noch. Bei der ersten Aktion fragt GNOME: Wähle den Bildschirm und "
                "schalte „Fernzugriff zulassen“ ein, am besten auch „Zugriff auf die "
                "Zwischenablage erlauben“.",
            ),
            Check(
                "Eingabewächter",
                bool(found.get("sees_user")),
                "Bemerkt, dass du Maus oder Tastatur benutzt, aber nicht, was du tippst."
                if found.get("sees_user")
                else "GNOME meldet keine Aktivität. Ohne den Wächter steuert CGD nichts.",
            ),
            Check(
                WINDOWS,
                bool(found.get("sees_windows")),
                "Die Schnittstelle für Bedienungshilfen ist an."
                if found.get("sees_windows")
                else "Aus: Browser und viele andere Programme verraten CGD nicht, welches Fenster "
                "vorn ist. CGD erkennt dann keine Passwortfelder und schließt manche Programme "
                "nicht. "
                "Nach dem Einschalten musst du die Programme neu starten.",
                "" if found.get("sees_windows") else "windows",
            ),
            self._check_windows(bool(found.get("lists_windows"))),
        ]

    def _check_windows(self, is_met: bool) -> Check:
        if is_met:
            hint = "CGD kennt alle offenen Fenster, auch auf anderen Arbeitsflächen."
            return Check(SEVERAL, True, hint)
        if window_extension.is_installed():
            hint = "Eingerichtet. Melde dich einmal ab und wieder an, dann lädt GNOME es."
            return Check(SEVERAL, False, hint)
        hint = (
            "Aus: CGD kann nur zu Programmen wechseln, nicht zu einzelnen Fenstern. Einschalten "
            "fügt GNOME eine kleine Erweiterung hinzu. Danach musst du dich einmal ab- und wieder "
            "anmelden. Auch andere Programme von dir können dann Fenstertitel lesen."
        )
        return Check(SEVERAL, False, hint, "extension")


def _without_browser(title: str, app: App) -> str:
    """Browsers add their own name at the end."""
    text = re.sub(r"\s+[-–—]\s+[^-–—]*$", "", title)
    last = title[len(text) :].strip(" -–—").casefold()
    own = {*app.names, app.command.casefold(), "mozilla firefox", "google chrome", "chromium"}
    if any(last == name or (name and last.startswith(name)) for name in own):
        return text
    return "" if title.strip().casefold() in own else title


def not_entered(app: str) -> str:
    """What the model has to know after a program was opened."""
    return f"Eingegeben wurde noch nichts. Das geht mit type_text oder press_keys, app={app}."


def _without_store(items: Sequence[Item], app: App) -> list[Item]:
    """What the search shows above the section of the software center."""
    if "PackageManager" in app.kinds:
        return list(items)
    names = [title for a in installed() if "PackageManager" in a.kinds for title in a.titles]
    # Its name stands at the left edge of its section, beside the first suggestion.
    begins = [i.top - (i.bottom - i.top) for i in items if any(_names(i.text, n) for n in names)]
    return [i for i in items if i.top < min(begins, default=float("inf"))]


def _names(text: str, app: str) -> Literal["", "part", "exact"]:
    """Whether a text in the search is the name of a program, which GNOME may cut off."""
    found, name = letters(text), letters(app)
    if found == name:
        return "exact"
    is_cut = len(found) > 4 and name.startswith(found)
    is_alike = len(found) > 4 and SequenceMatcher(None, found, name).ratio() >= ALIKE
    return "part" if is_cut or is_alike else ""


def _settings() -> App:
    if app := next((a for a in installed() if a.id == SETTINGS), None):
        return app
    raise ToolError("Die Einstellungen von GNOME sind nicht installiert.", "WINDOW_MISSING")


def _only_opens(command: str) -> bool:
    """Whether it is nothing but the name of a program that CGD may open itself."""
    found = [a for a in installed() if command in (a.command, a.id)]
    return bool(found) and not any(
        "PackageManager" in a.kinds or refusal(Control("switch", a.name)) for a in found
    )


def _percent(value: str) -> int | None:
    found = re.match(r"(\d{1,3}) %", value)
    return int(found[1]) if found else None


def _can_run(text: str) -> bool:
    """Whether a shell would find something to start. The name of a shortcut usually is none."""
    words = text.split()
    is_plain = all(re.fullmatch(r"[\w.,:!?()&-]+", word) for word in words) and "&&" not in text
    return bool(words) and (not is_plain or shutil.which(words[0]) is not None)


def _corner(found: Inventory, image: Image.Image) -> tuple[int, int]:
    """Left and lower edge of where the quick settings open."""
    scale = found.scale(image.width)
    return max(0, image.width - round(PANEL_SIZE[0] * scale)), min(
        image.height, round(PANEL_SIZE[1] * scale)
    )


def _at_corner(items: Sequence[Item], found: Inventory, image: Image.Image) -> list[str]:
    left, bottom = _corner(found, image)
    return [i.text for i in items if i.left >= left and i.top <= bottom]


def _moves(arguments: PressKeys) -> bool:
    """Whether something must change on the screen if the keys arrive."""
    return canonical(arguments.keys) in MOVING_KEYS


def _is_silent(keys: str) -> bool:
    """Whether nothing can be seen even if it has worked."""
    return keys in ("ctrl+c", "ctrl+shift+c", "ctrl+s", "ctrl+a", "tab", "shift+tab", "escape")


def _writes_over(arguments: Steps, app: App) -> bool:
    """Whether an input would end up in what is open, or replace it by another page."""
    if getattr(arguments, "window", None) is not None:
        return False  # one certain window, which the model knows from the list
    is_address = isinstance(arguments, PressKeys) and canonical(arguments.keys) == "ctrl+l"
    return isinstance(arguments, TypeText) or (is_address and "WebBrowser" in app.kinds)


def _check_click(arguments: Target) -> None:
    """Before anything else, so that a click never leads just anywhere."""
    has_x, has_y = arguments.x is not None, arguments.y is not None
    ways = "number, x und y zusammen, oder target mit dem Text, der dort steht"
    if has_x != has_y:
        problem = "x und y gehören zusammen, eins davon fehlt."
    elif arguments.number is not None and has_x:
        problem = f"Gib nur eins an: {ways}."
    elif arguments.number is None and not has_x and not can_be_found(arguments.target):
        problem = f"Es fehlt, wohin. Gib genau eins an: {ways}."
    else:
        return
    raise ToolError(f"Nicht geklickt: {problem} [INVALID_ARGUMENTS]", "INVALID_ARGUMENTS")


def _overlap(a: Item, b: Item) -> bool:
    x, y = a.centre
    return b.left <= x <= b.right and b.top <= y <= b.bottom and letters(a.text) in letters(b.text)


def _numbered(view: View, items: Sequence[Item]) -> str:
    return ", ".join(f"[{view.items.index(i) + 1}] {i.text}" for i in items[:6])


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


def _quoted(title: str) -> str:
    """The title of a window, which a web page can choose, so that it cannot pretend anything."""
    title = without_secrets(title)
    title = "".join(c if c.isprintable() and c not in '„“”"' else " " for c in title)
    title = " ".join(title.split())
    if len(title) > TITLE:
        title = f"{title[: TITLE - 1].rstrip()}…"
    return f" – „{title}“" if title else ""


def _hidden_windows(number: int) -> str:
    return f"{number} Fenster (vertraulich oder das Plugin dafür ist aus)"


def _same_title(now: str, before: str) -> bool:
    """Apart from counters of new messages and the sign for unsaved changes."""
    return MARKS.sub("", now) == MARKS.sub("", before)


def shown(keys: str) -> str:
    german = {
        **SHOWN_MEDIA,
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


def is_running(app: App) -> bool:
    if any(application_of(unit) == app.id for unit in _units()):
        return True
    if app.command not in GENERIC and app.command in _processes():
        return True
    return (folder := app.folder) is not None and folder in _program_folders()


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


def _program_folders() -> set[Path]:
    """A browser may have been started under another name than that of its entry in the menu."""
    folders: set[Path] = set()
    for link in Path("/proc").glob("[0-9]*/exe"):
        with suppress(OSError):  # belongs to somebody else, or has just ended
            folders.add(link.readlink().parent)
    return folders


def _bus(app: App, *call: str) -> str:
    """Speaks to a running program, and never starts one."""
    path = "/" + app.id.replace(".", "/").replace("-", "_")
    command = ["busctl", "--user", "--auto-start=no", "--timeout=3", "call", app.id, path]
    return _output(*command, "org.gtk.Actions", *call)


def _show(app: App) -> None:
    """As a click on its icon does it."""
    path = "/" + app.id.replace(".", "/").replace("-", "_")
    command = ["busctl", "--user", "--auto-start=no", "--timeout=3", "call", app.id, path]
    _output(*command, "org.freedesktop.Application", "Activate", "a{sv}", "0")


def _can_quit(app: App) -> bool:
    """Whether the program understands the message with which its own menu ends it."""
    return "." in app.id and '"quit"' in _bus(app, "List")


def _quit(app: App) -> None:
    _bus(app, "Activate", "sava{sv}", "quit", "0", "0")


def _has_ended(app: App) -> bool:
    deadline = time.monotonic() + CLOSE_SECONDS
    while time.monotonic() < deadline:
        time.sleep(0.25)
        if not is_running(app):
            return True
    return False


def _closed(app: App) -> str:
    if _has_ended(app):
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
