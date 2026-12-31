"""Making windows larger, in every application and on every way."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from cgd.domain.claims import blames_system
from cgd.domain.errors import Interrupted, ToolError
from cgd.domain.models import Exposure, ToolCall, ToolOutput
from cgd.policy.engine import AssistantPolicy
from cgd.policy.files import FileScope
from cgd.policy.plugins import CONTROL, Plugins
from cgd.tools import control, desktop
from cgd.tools.action_log import ActionLog
from cgd.tools.control import KEYS, ControlTools, MaximizeWindow
from cgd.tools.desktop import App
from cgd.tools.fake_desktop import FakeDesktop
from cgd.tools.window_keys import first_shortcut

KINDS = {
    "firefox": "WebBrowser", "thunderbird": "Email", "code": "TextEditor",
    "ptyxis": "TerminalEmulator", "calc": "Spreadsheet", "showtime": "Player",
    "boxes": "Utility", "keepassxc": "Utility",
}  # fmt: skip
APPS = [
    App(Path(f"/a/{n}.desktop"), n.title(), frozenset({n}), frozenset({k}), n, frozenset({n}))
    for n, k in KINDS.items()
]
SMALL, AREA, SCREEN = [100, 100, 400, 300], [0, 20, 900, 480], [0, 0, 900, 500]
UP, F10, SPACE, F11, ESCAPE = KEYS["up"], KEYS["f10"], KEYS["space"], KEYS["f11"], KEYS["escape"]


class Desk:
    def __init__(self, root: Path):
        self.desktop = FakeDesktop(["Text"])
        self.plugins = Plugins(root / "plugins.json")
        for plugin in (CONTROL, "mail"):
            self.plugins.turn(plugin, True)
        self.log = ActionLog(root / "log")
        self.tools = ControlTools(self.desktop, self.plugins, self.log, 3)
        self.policy = AssistantPolicy(FileScope([], root, root / "data"), self.plugins)

    def run(self, **arguments: Any) -> ToolOutput:
        parsed = MaximizeWindow(**arguments)
        action = self.tools.prepare(ToolCall("maximize_window", arguments), parsed)
        assert self.policy.decide(action, Exposure()).outcome == "allow"
        return self.tools.execute(action, parsed, lambda: False)

    def on_key(self, react: Callable[[int], None]) -> None:
        def play(events: list[list[Any]]) -> None:
            for event in events:
                if event[0] == "key" and event[2] and event[1] in (UP, F10, SPACE, F11, ESCAPE):
                    react(event[1])

        self.desktop.on_play = play

    def pressed(self) -> list[int]:
        return [e[1] for e in self.desktop.played if e[0] == "key" and e[2]]


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Desk:
    def installed(hidden: str = "") -> Any:
        return iter(APPS)

    def start(app: App) -> None:
        pytest.fail("Nothing is started to maximize it.")

    monkeypatch.setattr(desktop, "installed", installed)
    monkeypatch.setattr(control, "installed", installed)
    monkeypatch.setattr(control, "start", start)
    monkeypatch.setattr(control, "is_running", lambda app: True)  # pyright: ignore
    for name in ("SETTLE_SECONDS", "REACT_SECONDS", "HOVER_SECONDS"):
        monkeypatch.setattr(control, name, 0)
    monkeypatch.setattr(control, "SWITCH_SECONDS", 0.1)
    return Desk(tmp_path)


def box(desk: Desk, value: list[int]) -> None:
    assert desk.desktop.windows_open
    desk.desktop.windows_open[0]["box"] = value


@pytest.mark.parametrize("name", [n for n in KINDS if n != "keepassxc"])
def test_every_kind_of_program_is_maximized(desk: Desk, name: str):
    number = desk.desktop.add(name, "Fenster", box=SMALL)
    desk.desktop.add("keepassxc", "davor", box=SMALL)
    output = desk.run(app=name)
    window = next(w for w in desk.desktop.windows_open or [] if w["id"] == number)
    assert "ist maximiert" in output.text and window["box"] == AREA and window["is_active"]
    assert not desk.desktop.played and desk.log.latest(1)[0]["outcome"] == "erledigt"
    assert "war schon maximiert" in desk.run(app=name).text


def stubborn(desk: Desk, monkeypatch: pytest.MonkeyPatch, app: str = "firefox") -> None:
    """GNOME places nothing for the extension."""
    desk.desktop.add(app, "Fenster", box=SMALL)
    real = desk.desktop.handle

    def handle(task: Any, *arguments: Any, **more: Any) -> list[str]:
        return [] if task == "place" else real(task, *arguments, **more)

    monkeypatch.setattr(desk.desktop, "handle", handle)


@pytest.mark.parametrize(
    ("key", "result", "says"),
    [(UP, AREA, "maximiert"), (F10, AREA, "maximiert"), (F11, SCREEN, "im Vollbild")],
)
def test_one_way_after_the_other(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, key: int, result: list[int], says: str
):
    stubborn(desk, monkeypatch)
    desk.on_key(lambda pressed: box(desk, result) if pressed == key else None)
    assert says in desk.run(app="firefox").text
    assert desk.pressed()[-1] == key, "nothing more afterwards"


def test_the_menu_of_the_window_works_as_well(desk: Desk, monkeypatch: pytest.MonkeyPatch):
    stubborn(desk, monkeypatch, "boxes")
    menu(desk, on_choose=lambda: box(desk, AREA))
    assert "ist maximiert" in desk.run(app="boxes").text


def test_when_nothing_helps_the_ways_are_named_and_limited(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
):
    stubborn(desk, monkeypatch, "boxes")
    for _ in range(2):
        output = desk.run(app="boxes")
        assert output.is_failed and output.code == "NO_STATE_CHANGE"
        assert "Versucht: Fensterliste, Super+" in output.text and "Quadrat" in output.text
    assert F11 not in desk.pressed(), "it could mean anything there"
    count = len(desk.desktop.played)
    with pytest.raises(ToolError, match="schon versucht") as failed:
        desk.run(app="boxes")
    assert failed.value.code == "RETRY_LIMIT" and len(desk.desktop.played) == count


def test_full_screen_on_request(desk: Desk):
    desk.desktop.add("showtime", "Film", box=AREA)
    desk.on_key(lambda pressed: box(desk, SCREEN) if pressed == F11 else None)
    assert "im Vollbild" in desk.run(app="showtime", fullscreen=True).text
    desk.desktop.add("boxes", "Fenster", box=SMALL)
    text = desk.run(app="boxes", fullscreen=True).text
    assert "ist maximiert" in text and "Vollbild ließ sich nicht" in text


# Without the list of windows


def menu(
    desk: Desk, *, is_large: bool = False, on_choose: Callable[[], None] = lambda: None
) -> None:
    """The window menu of GNOME, opened with Alt+Space."""
    state = {"large": is_large, "open": False}

    def play(events: list[list[Any]]) -> None:
        for event in events:
            if event[:2] == ["key", SPACE] and event[2]:
                state["open"] = True
            elif state["open"] and event == ["key", ESCAPE, 1]:
                state["open"] = False
            elif state["open"] and event == ["button", 0x110, 1]:
                state["open"], state["large"] = False, True
                on_choose()
        entry = "Wiederherstellen" if state["large"] else "Maximieren"
        closed = ["Text", "gross" if state["large"] else "klein"]
        entries = ["Verbergen", entry, "Verschieben", "Schließen"]
        desk.desktop.texts = entries if state["open"] else closed

    desk.desktop.on_play = play


def test_the_menu_confirms_without_a_list(desk: Desk):
    desk.desktop.app = "thunderbird"
    menu(desk)
    text = desk.run(app="thunderbird").text
    assert "ist maximiert, das sagt das Fenstermenü" in text
    assert "Verschieben" not in text, "the menu is closed again"
    assert F10 not in desk.pressed(), "this could make it smaller again"


def test_what_is_large_already_stays_so(desk: Desk):
    desk.desktop.app = "code"
    menu(desk, is_large=True)
    assert "ist maximiert" in desk.run(app="code").text
    assert F10 not in desk.pressed() and F11 not in desk.pressed()


def test_a_change_that_nobody_confirms_is_no_success(desk: Desk):
    desk.desktop.app = "firefox"

    def react(key: int) -> None:
        if key == UP:
            desk.desktop.texts = ["Viel mehr Text", "in einem", "grossen Fenster", "ist jetzt da"]

    desk.on_key(react)
    output = desk.run(app="firefox")
    assert output.code == "UNCONFIRMED" and not output.is_failed
    assert F10 not in desk.pressed() and F11 not in desk.pressed()


# Limits


def test_the_user_comes_first_and_vaults_stay_closed(desk: Desk):
    desk.desktop.add("keepassxc", "Tresor", box=SMALL)
    parsed = MaximizeWindow(app="keepassxc")
    action = desk.tools.prepare(ToolCall("maximize_window", {}), parsed)
    assert desk.policy.decide(action, Exposure()).outcome == "deny"
    desk.desktop.add("firefox", "Fenster", box=SMALL)
    desk.desktop.user_is_active = True
    with pytest.raises(Interrupted):
        desk.run(app="firefox")
    assert not desk.desktop.played
    desk.plugins.turn(CONTROL, False)
    action = desk.tools.prepare(ToolCall("maximize_window", {}), MaximizeWindow(app="firefox"))
    assert desk.policy.decide(action, Exposure()).plugin == CONTROL


def test_what_is_not_open_is_not_started(desk: Desk):
    desk.desktop.add("firefox", "Fenster", box=SMALL)
    with pytest.raises(ToolError, match="nicht offen"):
        desk.run(app="calc")
    assert "Firefox" in desk.run().text, "the one that was used last"


@pytest.mark.parametrize(
    ("setting", "keys"),
    [
        ("['<Ctrl><Super>Up']", "ctrl+super+up"), ("['<Alt>F10']", "alt+f10"),
        ("['<Super>dead_circumflex', '<Alt>Tab']", "alt+tab"), ("@as []", ""),
        ("['<Primary><Alt>space']", "ctrl+alt+space"), ("['<Super>Above_Tab']", ""),
    ],
)  # fmt: skip
def test_the_shortcuts_of_the_user_are_understood(setting: str, keys: str):
    assert first_shortcut(setting, tuple(KEYS)) == keys


@pytest.mark.parametrize(
    ("question", "answer", "is_excuse"),
    [
        ("Maximiere Firefox", "GNOME lässt das unter Wayland leider nicht zu.", True),
        ("Hol das Terminal nach vorn", "Das ist eine Systembeschränkung.", True),
        ("Mach das Fenster groß", "Ohne Fensterliste kann ich es nicht finden.", True),
        ("Warum geht das unter Wayland nicht?", "Wayland erlaubt das nicht.", False),
        ("Maximiere Firefox", "Firefox ist jetzt maximiert.", False),
        ("Was ist GNOME?", "GNOME ist kein Betriebssystem.", False),
    ],
)
def test_excuses_are_recognised(question: str, answer: str, is_excuse: bool):
    assert blames_system(question, answer) is is_excuse
