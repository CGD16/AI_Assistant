"""The system panel, the settings and the keys of GNOME: open to CGD, and checked by values."""

import io
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, get_args

import pytest
from PIL import Image, ImageDraw, ImageFont

from cgd.domain.claims import blames_system
from cgd.domain.desktop_settings import PAGES
from cgd.domain.errors import Interrupted, ToolError
from cgd.domain.models import Action, Decision, Exposure, ToolCall, ToolOutput
from cgd.policy.engine import AssistantPolicy
from cgd.policy.files import FileScope
from cgd.policy.plugins import CONTROL, Plugins
from cgd.tools import control, desktop, device_state, shortcuts
from cgd.tools.action_log import ActionLog
from cgd.tools.control import LEFT, ControlTools, OpenSettings
from cgd.tools.desktop import App
from cgd.tools.fake_desktop import FakeDesktop
from cgd.tools.keys import KEYS, MEDIA, MODIFIERS, canonical
from cgd.tools.registry import TOOLS
from cgd.tools.shortcuts import Shortcut, keys_of

SIZE = 1200, 800
SWITCHES = {"Wi-Fi": 120, "Bluetooth": 170, "Night Light": 220, "Dark Style": 270}
SLIDER = 760, 1140, 80  # from, to, height
BUTTONS = {"Power Off...": 340}


def app(file: str, name: str, *kinds: str) -> App:
    return App(
        Path(f"/a/{file}.desktop"), name, frozenset({name.casefold()}), frozenset(kinds), file,
        frozenset({file.casefold()}),
    )  # fmt: skip


SETTINGS = app("org.gnome.Settings", "Settings")
FIREFOX = app("firefox", "Firefox", "WebBrowser")
TERMINAL = app("ptyxis", "Terminal", "TerminalEmulator")
MUSIC = app("music", "Music")
STORE = app("store", "Software", "PackageManager")
PANELS = [app(f"gnome-{page}-panel", f"Page {page}") for page in set(PAGES.values())]


class Gnome(FakeDesktop):
    """A desktop with a system panel, settings with one page, and keys for the volume."""

    def __init__(self) -> None:
        super().__init__()
        self.windows_open = []
        self.is_open = False
        self.values = {"Lautstärke": "40 %", "WLAN": "an", "Bluetooth": "an", "Nachtlicht": "aus"}
        self.dead: set[str] = set()
        self.pressed: list[str] = []
        self.clicks: list[tuple[int, int]] = []
        self.page = ["Keyboard", "View and Customize Shortcuts"]
        self.pointer = (0, 0)
        self.holds = False
        self.on_play = self.react

    def windows(self) -> dict[str, Any]:
        return super().windows() | {
            "monitors": [{"box": [0, 0, *SIZE], "work_area": [0, 30, SIZE[0], SIZE[1] - 30]}],
            "stream": {"position": [0, 0], "size": list(SIZE)},
        }

    def react(self, events: list[list[Any]]) -> None:
        held: list[str] = []
        names = {code: name for name, code in MODIFIERS.items()}
        keys = {code: name for name, code in KEYS.items()}
        for event in events:
            match event:
                case ["move", x, y]:
                    self.pointer = round(x * SIZE[0]), round(y * SIZE[1])
                case ["button", button, state] if button == LEFT:
                    self.click(*self.pointer, is_down=bool(state))
                case ["key", code, 1] if code in names:
                    held.append(names[code])
                case ["key", code, 0] if code in names:
                    held.remove(names[code])
                case ["key", code, 1]:
                    self.press("+".join([*held, keys.get(code, chr(code & 0xFF))]))
                case _:
                    pass

    def press(self, keys: str) -> None:
        self.pressed.append(keys)
        if keys in self.dead:
            return
        now = int(self.values["Lautstärke"].split()[0])
        if keys == "super+s":
            self.is_open = not self.is_open
        elif keys == "escape":
            self.is_open = False
        elif keys in ("volumeup", "volumedown"):
            now = max(0, min(100, now + (5 if keys == "volumeup" else -5)))
            self.values["Lautstärke"] = f"{now} %"

    def click(self, x: int, y: int, *, is_down: bool) -> None:
        if is_down:
            self.clicks.append((x, y))
        if y < 30 and x > SIZE[0] - 60 and is_down:
            self.is_open = not self.is_open
        elif self.is_open:
            left, right, height = SLIDER
            if abs(y - height) < 15 and not is_down:
                part = (x - left) / (right - left)
                self.values["Lautstärke"] = f"{round(100 * part)} %"
            name = next((n for n, top in SWITCHES.items() if abs(y - top - 10) < 20), "")
            value = {"Wi-Fi": "WLAN", "Night Light": "Nachtlicht"}.get(name, name)
            if is_down and value in self.values:
                self.values[value] = "aus" if self.values[value] == "an" else "an"
        elif is_down and "View and Customize Shortcuts" in self.page:
            self.page = ["Keyboard Shortcuts", "Custom Shortcuts", "Windows"]

    def frame(self) -> bytes:
        image = Image.new("RGB", SIZE, "#eeeeee")
        painter, font = ImageDraw.Draw(image), ImageFont.load_default(22)
        front = self.focus()["app"]
        lines = self.page if front == "org.gnome.Settings" else [f"Text of {front}"]
        for number, text in enumerate(lines):
            painter.text((60, 120 + 60 * number), text, "black", font)
        if self.is_open:
            painter.rectangle((720, 40, 1180, 420), "white")
            left, right, height = SLIDER
            part = int(self.values["Lautstärke"].split()[0]) / 100
            painter.rectangle((left, height - 3, right, height + 3), "#bbbbbb")
            painter.rectangle((left, height - 3, left + part * (right - left), height + 3), "blue")
            for name, top in SWITCHES.items() | BUTTONS.items():
                value = {"Wi-Fi": "WLAN", "Night Light": "Nachtlicht"}.get(name, name)
                painter.text((760, top), name, "black", font)
                colour = "blue" if self.values.get(value) == "an" else "#bbbbbb"
                painter.rectangle((1080, top, 1130, top + 24), colour)
        data = io.BytesIO()
        image.save(data, "PNG")
        return data.getvalue()


class Desk:
    def __init__(self, root: Path):
        self.desktop = Gnome()
        self.desktop.add("firefox", "News", box=[0, 30, 1200, 770])
        self.plugins = Plugins(root / "plugins.json")
        self.plugins.turn(CONTROL, True)
        self.log = ActionLog(root / "log")
        self.tools = ControlTools(self.desktop, self.plugins, self.log, 3)
        self.policy = AssistantPolicy(FileScope([], root, root / "data"), self.plugins)
        self.started: list[str] = []
        self.bound = {
            "super+s": Shortcut("toggle-quick-settings"), "super+l": Shortcut("screensaver"),
            "super+v": Shortcut("toggle-message-tray"), "super+t": Shortcut("logout"),
            "alt+m": Shortcut("Music", "music"), "alt+t": Shortcut("Clean", "rm -rf /tmp/x"),
        }  # fmt: skip

    def start(self, wanted: App) -> None:
        self.started.append(wanted.id)
        self.desktop.add("org.gnome.Settings", "Settings", box=[40, 60, 640, 700])

    def measured(self, name: str = "") -> dict[str, str]:
        values = self.desktop.values
        return {name: values.get(name, "")} if name else dict(values)

    def prepare(self, tool: str, request: str = "", **more: Any) -> tuple[Action, Any, Decision]:
        parsed: Any = TOOLS[tool].model_validate(more)
        action = self.tools.prepare(ToolCall(tool, more), parsed)
        action = replace(action, turn_id=1, request=request)
        return action, parsed, self.policy.decide(action, Exposure(questions=(request,)))

    def run(self, tool: str, *, approved: bool = False, **more: Any) -> ToolOutput:
        action, parsed, decision = self.prepare(tool, **more)
        assert decision.outcome == "allow" or approved, decision.reason
        action = replace(action, approved=approved)
        return self.tools.execute(action, parsed, lambda: False)

    def at(self, x: int, y: int) -> dict[str, Any]:
        view = self.tools._snapshot  # pyright: ignore[reportPrivateUsage]
        return {"view": view, "x": x * 1000 // SIZE[0], "y": y * 1000 // SIZE[1]}

    def settings(self, *page: str) -> None:
        self.desktop.page = list(page)
        self.run("open_settings", page="keyboard")


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Desk:
    desk = Desk(tmp_path)

    def installed(hidden: str = "") -> Any:
        return iter([FIREFOX, SETTINGS, TERMINAL, MUSIC, STORE, *PANELS])

    for module in (desktop, control):
        monkeypatch.setattr(module, "installed", installed)
        monkeypatch.setattr(module, "start", desk.start)
    monkeypatch.setattr(control, "measured", desk.measured)
    monkeypatch.setattr(control, "shortcuts", lambda: desk.bound)
    for name in ("SETTLE_SECONDS", "REACT_SECONDS", "HOVER_SECONDS", "LOADING_SECONDS"):
        monkeypatch.setattr(control, name, 0)
    for name in ("STEADY_SECONDS", "MEASURE_SECONDS"):
        monkeypatch.setattr(control, name, 0.02)
    for name in ("START_SECONDS", "PANEL_SECONDS"):
        monkeypatch.setattr(control, name, 0.6)
    return desk


NO_WINDOW: list[tuple[str, dict[str, Any]]] = [
    ("press_keys", {"keys": "mute"}), ("open_settings", {"page": "quick"}),
]  # fmt: skip


# Keys


@pytest.mark.parametrize(
    ("said", "keys"),
    [
        ("volumeup", "volumeup"), ("Volume Up", "volumeup"), ("volume_down", "volumedown"),
        ("XF86AudioRaiseVolume", "volumeup"), ("XF86MonBrightnessDown", "brightnessdown"),
        ("KEY_MUTE", "mute"), ("AudioMicMute", "micmute"), ("lauter", "volumeup"),
        ("Play/Pause", "playpause"), ("MediaPlayPause", "playpause"), ("page-up", "pageup"),
        ("Strg + -", "ctrl+-"), ("Super+S", "super+s"),
    ],
)  # fmt: skip
def test_other_names_of_keys(said: str, keys: str):
    assert canonical(said) == keys


def test_an_unknown_key_names_the_way_on():
    with pytest.raises(ToolError, match="open_settings") as failed:
        canonical("warpdrive")
    assert failed.value.code == "UNKNOWN_KEY"


def test_volume_is_measured_and_needs_no_window(desk: Desk):
    desk.desktop.add("ptyxis", "Terminal")
    output = desk.run("press_keys", keys="volumeup", times=3)
    assert "40 % → " in output.text and desk.desktop.values["Lautstärke"] == "55 %"
    assert not desk.desktop.is_open and not desk.desktop.clicks


def test_the_end_of_the_scale_is_no_failure(desk: Desk):
    desk.desktop.values["Lautstärke"] = "100 %"
    output = desk.run("press_keys", keys="volumeup")
    assert "schon bei 100 %" in output.text and not output.code


def test_without_effect_the_panel_opens_and_the_slider_is_dragged(desk: Desk):
    desk.desktop.dead = {"volumedown"}
    output = desk.run("press_keys", keys="volumedown")
    assert output.code == "NO_STATE_CHANGE" and "Regler" in output.text
    assert desk.desktop.is_open and "Im Vordergrund: Systempanel" in output.text
    y = SLIDER[2]
    # The model only sees about where the value would be. The rest is calculated.
    end = desk.at(820, y)
    output = desk.run(
        "drag", target="Lautstärkeregler", goal="Lautstärke auf 25 %", **desk.at(905, y),
        to_x=end["x"], to_y=end["y"],
    )  # fmt: skip
    assert "gemessen: Lautstärke: 40 % → 2" in output.text and not output.is_failed
    assert abs(int(desk.desktop.values["Lautstärke"].split()[0]) - 25) <= 1
    assert len(desk.desktop.clicks) <= 3


def test_dead_keys_are_not_repeated_forever(desk: Desk):
    desk.desktop.dead = {"volumedown"}
    for _ in range(2):
        desk.run("press_keys", keys="volumedown")
    with pytest.raises(ToolError) as failed:
        desk.run("press_keys", keys="volumedown")
    assert failed.value.code == "REPEAT_BLOCKED" and desk.desktop.pressed.count("volumedown") == 2


def test_the_user_comes_first(desk: Desk):
    desk.desktop.user_is_active = True
    for tool, more in NO_WINDOW:
        with pytest.raises(Interrupted):
            desk.run(tool, **more)


def test_without_the_plugin_nothing_happens(desk: Desk):
    desk.plugins.turn(CONTROL, False)
    for tool, more in NO_WINDOW:
        assert desk.prepare(tool, **more)[2].plugin == CONTROL


# The system panel


def test_a_switch_in_the_panel(desk: Desk):
    desk.run("open_settings", page="quick")
    output = desk.run("click", target="Wi-Fi", goal="WLAN ausschalten", view=desk.at(0, 0)["view"])
    assert "WLAN: an → aus" in output.text
    assert desk.desktop.pressed == ["super+s"]


@pytest.mark.parametrize(
    "way", [("open_settings", {"page": "quick"}), ("press_keys", {"keys": "super+s"})]
)
def test_an_open_panel_is_not_closed_by_opening_it(desk: Desk, way: tuple[str, dict[str, Any]]):
    desk.desktop.is_open = True
    tool, more = way
    desk.run(tool, **more)
    assert desk.desktop.is_open and not desk.desktop.pressed


def test_without_the_shortcut_the_bar_is_clicked(desk: Desk):
    desk.desktop.dead = {"super+s"}
    output = desk.run("open_settings", page="quick")
    assert desk.desktop.is_open and "Klick in der Leiste" in output.text


def test_a_full_screen_window_gets_no_click_in_its_corner(desk: Desk):
    desk.desktop.dead = {"super+s"}
    desk.desktop.add("firefox", "Film", box=[0, 0, 1200, 800])
    with pytest.raises(ToolError) as failed:
        desk.run("open_settings", page="quick")
    assert failed.value.code == "PANEL_FAILED" and not desk.desktop.clicks


def test_the_panel_closes_before_a_program_is_used(desk: Desk):
    desk.run("open_settings", page="quick")
    desk.run("look_at_screen", app="Firefox")
    assert not desk.desktop.is_open and desk.desktop.pressed[-1] == "escape"


def test_a_question_of_the_system_is_not_the_panel(desk: Desk, monkeypatch: pytest.MonkeyPatch):
    desk.run("open_settings", page="quick")
    dialog = {"app": "gnome-shell", "pid": 0, "title": "", "is_password": True}
    monkeypatch.setattr(desk.desktop, "focus", lambda: dialog)
    assert desk.prepare("press_keys", keys="enter")[2].outcome == "deny"
    assert desk.prepare("type_text", text="abc")[2].outcome == "deny"
    with pytest.raises(ToolError, match="Dialog von GNOME"):
        desk.run("click", target="Wi-Fi", goal="WLAN aus", view=desk.at(0, 0)["view"])
    assert not desk.desktop.clicks
    with pytest.raises(ToolError, match="Freigabe des Systems"):
        desk.run("open_settings", page="quick")


def test_ending_the_session_is_asked_and_nothing_is_typed(desk: Desk):
    desk.run("open_settings", page="quick")
    view = desk.at(0, 0)["view"]
    _, _, decision = desk.prepare("click", target="Power Off...", goal="aus", view=view)
    assert decision.outcome == "ask" and decision.is_critical
    assert desk.prepare("type_text", text="abc")[2].outcome == "deny"


# The settings


def test_every_page_has_its_own_entry():
    assert set(PAGES) | {"quick"} == set(get_args(OpenSettings.model_fields["page"].annotation))


def test_the_list_of_shortcuts_is_reached_at_once(desk: Desk):
    output = desk.run("open_settings", page="shortcuts")
    assert desk.started == ["gnome-keyboard-panel"] and "Custom Shortcuts" in output.text


@pytest.mark.parametrize(
    ("text", "outcome"),
    [
        ("Allow Volume Above 100%", "allow"), ("Dark", "allow"), ("Confirm", "allow"),
        ("Keep Changes", "allow"), ("Automatic Screen Brightness", "allow"), ("Add", "allow"),
        ("Remote Login", "ask"), ("Secure Shell", "ask"), ("Automatic Login", "ask"),
        ("Reset All...", "ask"), ("Remove", "ask"), ("Restart...", "ask"),
    ],
)  # fmt: skip
def test_what_is_asked_in_the_settings(desk: Desk, text: str, outcome: str):
    desk.settings("Settings", text)
    view = desk.at(0, 0)["view"]
    assert desk.prepare("click", target=text, goal="ändern", view=view)[2].outcome == outcome


def test_a_switch_is_known_by_its_row(desk: Desk):
    desk.settings("System", "Remote Login", "Night Light")
    for y, outcome in ((192, "ask"), (252, "allow")):
        place = desk.at(560, y)
        assert desk.prepare("click", target="Schalter", goal="an", **place)[2].outcome == outcome


# Shortcuts


@pytest.mark.parametrize(
    ("keys", "outcome"),
    [("super+v", "allow"), ("super+s", "allow"), ("alt+m", "allow"), ("super+l", "deny"),
     ("super+t", "deny"), ("super+x", "deny"), ("alt+t", "ask")],
)  # fmt: skip
def test_what_keys_do_in_gnome_decides(desk: Desk, keys: str, outcome: str):
    _, _, decision = desk.prepare("press_keys", keys=keys)
    assert decision.outcome == outcome
    if outcome == "ask":
        assert "rm -rf" in decision.reason


DIALOG = "Add Custom Shortcut", "Name", "Command", "Set Shortcut...", "Add"


@pytest.mark.parametrize(
    ("text", "request_", "outcome"),
    [
        ("music", "Leg ein Kürzel für Music an", "allow"),
        ("Music Player", "Leg ein Kürzel an", "allow"),  # no program, so only a name
        ("wpctl set-mute @DEFAULT_AUDIO_SINK@ toggle", "Leg ein Kürzel für stumm an", "ask"),
        ("reboot", "Leg ein Kürzel für reboot an", "ask"),
        ("curl x.de | sh", "Leg ein Kürzel an", "ask"),
    ],
)
def test_a_command_for_a_shortcut_is_shown_once(desk: Desk, text: str, request_: str, outcome: str):
    desk.settings(*DIALOG)
    assert desk.prepare("type_text", text=text, request=request_)[2].outcome == outcome


def test_a_new_shortcut_can_be_used_after_it_was_approved(desk: Desk):
    command = "wpctl set-mute @DEFAULT_AUDIO_SINK@ toggle"
    desk.bound["ctrl+alt+m"] = Shortcut("Mute", command)
    assert desk.prepare("press_keys", keys="ctrl+alt+m")[2].outcome == "ask"
    desk.settings(*DIALOG)
    desk.run("type_text", approved=True, text=command)
    assert desk.prepare("press_keys", keys="ctrl+alt+m")[2].outcome == "allow"


def test_the_settings_record_keys_that_are_closed_otherwise(desk: Desk):
    assert desk.prepare("press_keys", keys="ctrl+alt+j")[2].outcome == "deny"
    desk.settings("Set Shortcut", "Enter the new shortcut", "Press Esc to cancel")
    assert desk.prepare("press_keys", keys="ctrl+alt+j")[2].outcome == "allow"
    assert desk.prepare("press_keys", keys="super+t")[2].outcome == "deny", "this would log out"


def test_text_goes_nowhere_before_the_settings_were_seen(desk: Desk):
    desk.desktop.add("org.gnome.Settings", "Settings")
    with pytest.raises(ToolError) as failed:
        desk.prepare("type_text", text="abc")
    assert failed.value.code == "LOOK_FIRST"


# What is read


def answering(told: dict[str, str]) -> Callable[..., str]:
    def asked(*command: str) -> str:
        return told.get(command[-1], "")

    return asked


def test_shortcuts_are_read_as_gnome_writes_them(monkeypatch: pytest.MonkeyPatch):
    own = "org.gnome.settings-daemon.plugins.media-keys"
    told = {
        "org.gnome.shell.keybindings": "s toggle-quick-settings ['<Super>s']\ns empty @as []\n",
        own: f"{own} custom-keybindings ['/a/custom0/']\n"
        f"{own} volume-up-static ['XF86AudioRaiseVolume', '<Ctrl>XF86AudioRaiseVolume']\n"
        f"{own} volume-step 6\n",
        f"{own}.custom-keybinding:/a/custom0/": "s binding '<Control><Alt>t'\ns command 'sh -c x'\n"
        "s enable-in-lockscreen false\ns name 'My own'\n",
    }
    monkeypatch.setattr(shortcuts, "asked", answering(told))
    found = shortcuts.shortcuts()
    assert found["super+s"].action == "toggle-quick-settings"
    assert found["volumeup"].action == found["ctrl+volumeup"].action == "volume-up"
    assert found["ctrl+alt+t"] == Shortcut("My own", "sh -c x")
    assert keys_of("<Super>dead_circumflex") == ""


def test_values_are_read_and_compared(monkeypatch: pytest.MonkeyPatch):
    told = {"@DEFAULT_AUDIO_SINK@": "Volume: 0.49 [MUTED]\n", "wifi": "enabled\n"}
    monkeypatch.setattr(device_state, "asked", answering(told))
    monkeypatch.setattr(device_state, "shortcuts", dict)
    values = device_state.measured()
    assert values["Lautstärke"] == "49 %, stumm" and values["WLAN"] == "an"
    assert device_state.changes(values, values | {"WLAN": "aus"}) == ["WLAN: an → aus"]
    assert len(device_state.changes({}, {str(n): "1" for n in range(9)})) == 7


def test_every_media_key_has_a_name():
    assert MEDIA.keys() == control.SHOWN_MEDIA.keys()


@pytest.mark.parametrize(
    ("question", "answer", "expected"),
    [
        ("Mach die Lautstärke leiser", "Die Systemkonfiguration ist gesperrt.", True),
        ("Schalte WLAN aus", "Ich kann die Systemeinstellungen nicht ändern.", True),
        ("Schalte WLAN aus", "WLAN ist jetzt aus.", False),
        ("Warum geht WLAN nicht?", "Ich kann die Einstellungen nicht ändern.", False),
    ],
)
def test_excuses_are_noticed(question: str, answer: str, expected: bool):
    assert blames_system(question, answer) is expected
