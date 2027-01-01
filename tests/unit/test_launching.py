"""Several programs at once: started together without any input, then read one after the other."""

import io
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageDraw, ImageFont

from cgd.domain.errors import Interrupted, ToolError
from cgd.domain.models import (
    Action,
    Exposure,
    Origin,
    Step,
    StepState,
    ToolCall,
    ToolOutput,
)  # fmt: skip
from cgd.orchestrator.context import step_messages
from cgd.policy.engine import AssistantPolicy
from cgd.policy.files import FileScope
from cgd.policy.plugins import CONTROL, Plugins
from cgd.tools import control, desktop
from cgd.tools.action_log import ActionLog
from cgd.tools.control import KEYS, LEFT, MODIFIERS, ControlTools
from cgd.tools.desktop import App
from cgd.tools.fake_desktop import FakeDesktop
from cgd.tools.launching import OpenApps
from cgd.tools.registry import TOOLS

END = " — Mozilla Firefox"
NEW = "New Tab"
ADDRESSES = {"web.whatsapp.com": "WhatsApp", "calendar.google.com": "Google Calendar",
             "mail.google.com": "Gmail"}  # fmt: skip


def app(file: str, name: str, *kinds: str) -> App:
    return App(
        Path(f"/a/{file}.desktop"), name, frozenset({name.casefold()}), frozenset(kinds), file,
        frozenset({file.casefold()}),
    )  # fmt: skip


FIREFOX = app("firefox", "Firefox", "WebBrowser")
TELEGRAM = app("telegram", "Telegram")
FILES = app("files", "Files")
STORE = app("store", "Software", "PackageManager")
VAULT = app("keepassxc", "KeePassXC")


class Browser(FakeDesktop):
    """A browser with tabs, of which only the title of the visible one is known."""

    def __init__(self, *tabs: str):
        super().__init__()
        self.windows_open = []
        self.tabs = list(tabs)
        self.now = 0
        self.used = list(range(len(tabs)))  # the last one is the visible one
        self.by_last_use = False  # what Ctrl+Tab does in new profiles of Firefox
        self.dead: set[str] = set()  # shortcuts without effect
        self.pressed: list[str] = []
        self.clicks: list[tuple[int, int]] = []
        self.pointer = (0, 0)
        self.bookmark = ""
        self.contents: dict[str, str] = {}
        self.window = self.add("firefox", "") if tabs else 0
        if tabs:
            self.show(0)
        self.on_play = self.react

    def show(self, number: int) -> None:
        self.now = number
        self.used = [n for n in self.used if n != number] + [number]
        for window in self.windows_open or []:
            if window["id"] == self.window:
                window["title"] = self.tabs[number] + END

    def open(self, title: str) -> None:
        self.tabs.append(title)
        if not self.window:
            self.window = self.add("firefox", "")
        self.show(len(self.tabs) - 1)

    def react(self, events: list[list[Any]]) -> None:
        held: set[int] = set()
        for event in events:
            match event:
                case ["move", x, y]:
                    self.pointer = round(x * 900), round(y * 500)
                case ["button", button, 1] if button == LEFT:
                    self.clicks.append(self.pointer)
                    if self.pointer[1] < 40:
                        self.show(min(self.pointer[0] // 200, len(self.tabs) - 1))
                case ["key", code, state] if code in MODIFIERS.values():
                    held = held | {code} if state else held - {code}
                case ["key", code, 1] if MODIFIERS["ctrl"] in held:
                    self.change(code, is_back=MODIFIERS["shift"] in held)
                case _:
                    pass

    def change(self, code: int, *, is_back: bool) -> None:
        name = next(n for n, c in KEYS.items() if c == code)
        name = {"prior": "pageup", "next": "pagedown"}.get(name, name)
        keys = f"ctrl+{'shift+' if is_back else ''}{name}"
        self.pressed.append(keys)
        if keys in self.dead:
            return
        if name == "tab" and self.by_last_use:
            return self.show(self.used[-2])
        step = -1 if is_back or name == "pageup" else 1
        self.show((self.now + step) % len(self.tabs))

    def frame(self) -> bytes:
        image = Image.new("RGB", (900, 500), "white")
        painter, font = ImageDraw.Draw(image), ImageFont.load_default(20)
        for number, title in enumerate(self.tabs):
            painter.text((20 + 200 * number, 8), title, "black", font)
        painter.text((20, 90), self.bookmark, "black", font)
        if self.tabs:
            text = self.contents.get(self.tabs[self.now], self.tabs[self.now])
            painter.text((300, 250), text, "black", font)
        data = io.BytesIO()
        image.save(data, "PNG")
        return data.getvalue()


class Desk:
    def __init__(self, root: Path, *tabs: str):
        self.desktop = Browser(*tabs)
        self.plugins = Plugins(root / "plugins.json")
        for plugin in (CONTROL, "browser", "apps"):
            self.plugins.turn(plugin, True)
        self.log = ActionLog(root / "log")
        self.tools = ControlTools(self.desktop, self.plugins, self.log, 3)
        self.policy = AssistantPolicy(FileScope([], root, root / "data"), self.plugins)
        self.begun: list[str] = []
        self.pages: list[str] = []
        self.turn = 1

    def start(self, wanted: App) -> None:
        self.begun.append(wanted.name)
        self.desktop.add(wanted.command, wanted.name)

    def page(self, url: str, browser: App | None) -> str:
        host = url.split("/")[2]
        self.pages.append(host)
        self.desktop.open(ADDRESSES[host])
        return ""

    def launch(self, *names: str, cancelled: Any = lambda: False) -> ToolOutput:
        arguments = OpenApps(names=list(names))
        action = self.tools.prepare_launch(ToolCall("open_apps", {"names": list(names)}), arguments)
        action = replace(action, turn_id=self.turn)
        assert self.policy.decide(action, Exposure()).outcome == "allow"
        return self.tools.launch(action, arguments, self.page, cancelled)

    def run(self, tool: str, **more: Any) -> ToolOutput:
        parsed: Any = TOOLS[tool].model_validate(more)
        action: Action = self.tools.prepare(ToolCall(tool, more), parsed)
        action = replace(action, turn_id=self.turn)
        decision = self.policy.decide(action, Exposure())
        assert decision.outcome == "allow", decision.reason
        return self.tools.execute(action, parsed, lambda: False)

    def look(self, name: str) -> ToolOutput:
        return self.run("look_at_screen", app=name)

    @property
    def title(self) -> str:
        return self.desktop.focus()["title"].removesuffix(END)


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Desk:
    return prepared(Desk(tmp_path, NEW), monkeypatch)


def prepared(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> Desk:
    def installed(hidden: str = "") -> Any:
        return iter([FIREFOX, TELEGRAM, FILES, STORE, VAULT])

    for module in (desktop, control):
        monkeypatch.setattr(module, "installed", installed)
        monkeypatch.setattr(module, "start", desk.start)
    monkeypatch.setattr(control, "usual_browser", lambda: FIREFOX)
    for name in ("SETTLE_SECONDS", "REACT_SECONDS", "HOVER_SECONDS", "LOADING_SECONDS"):
        monkeypatch.setattr(control, name, 0)
    for name in ("STEADY_SECONDS", "TAB_SECONDS"):
        monkeypatch.setattr(control, name, 0.02)
    for name in ("LAUNCH_SECONDS", "START_SECONDS", "LOAD_SECONDS"):
        monkeypatch.setattr(control, name, 0.3)
    return desk


# Starting


def test_all_are_started_before_anything_is_read_and_without_input(desk: Desk):
    output = desk.launch("WhatsApp", "Google Kalender", "Telegram")
    assert desk.pages == ["web.whatsapp.com", "calendar.google.com"]
    assert desk.begun == ["Telegram"]
    assert not desk.desktop.played and not desk.desktop.handled and not desk.desktop.is_started
    assert not output.is_failed and output.text.count("lädt") == 3


def test_at_most_three():
    with pytest.raises(ValueError, match="at most 3"):
        OpenApps(names=["a", "b", "c", "d"])


def test_what_is_open_is_used_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    desk = prepared(Desk(tmp_path, "WhatsApp"), monkeypatch)
    desk.desktop.add("files", "Files")
    output = desk.launch("WhatsApp", "Files", "Gmail")
    assert desk.pages == ["mail.google.com"] and not desk.begun
    assert output.text.count("war schon offen") == 2
    desk.launch("WhatsApp", "Gmail")
    assert desk.pages == ["mail.google.com"], "both tabs are known now"


def test_the_same_program_twice_is_started_once(desk: Desk):
    desk.launch("Telegram", "telegram")
    assert desk.begun == ["Telegram"]


def test_a_slow_program_does_not_hold_up_the_others(desk: Desk, monkeypatch: pytest.MonkeyPatch):
    hangs = threading.Event()
    begun: list[str] = []

    def start(wanted: App) -> None:
        begun.append(wanted.name)
        if wanted == TELEGRAM:
            hangs.wait(5)
        else:
            desk.start(wanted)

    monkeypatch.setattr(control, "start", start)
    before = time.monotonic()
    output = desk.launch("Telegram", "Files", "WhatsApp")
    assert time.monotonic() - before < 2
    assert "Telegram: startet noch" in output.text and "Files: lädt" in output.text
    with pytest.raises(ToolError, match="noch kein Fenster") as failed:
        desk.run("switch_to_app", name="Telegram")
    assert failed.value.code == "STILL_LOADING"
    hangs.set()
    assert begun.count("Telegram") == 1


def test_one_that_cannot_be_opened_does_not_stop_the_others(desk: Desk):
    output = desk.launch("Nirgendwo", "Files")
    assert desk.begun == ["Files"] and not output.is_failed
    assert "Nirgendwo: nicht geöffnet" in output.text
    assert desk.launch("Nirgendwo", "Nirgends").is_failed


@pytest.mark.parametrize("name", ["Software", "KeePassXC"])
def test_store_and_vault_stay_closed(desk: Desk, name: str):
    output = desk.launch(name, "Files")
    assert desk.begun == ["Files"] and f"{name}: nicht geöffnet" in output.text


def test_a_plugin_that_is_off_is_respected(desk: Desk):
    desk.plugins.turn("browser", False)
    output = desk.launch("WhatsApp", "Files")
    assert not desk.pages and desk.begun == ["Files"] and "Plugin" in output.text


def test_a_browser_that_just_starts_gets_the_second_page_later(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    desk = prepared(Desk(tmp_path), monkeypatch)
    had_window: list[bool] = []
    page = desk.page

    def spy(url: str, browser: App | None) -> str:
        had_window.append(bool(desk.desktop.window))
        return page(url, browser)

    desk.page = spy  # type: ignore[method-assign]
    desk.launch("WhatsApp", "Gmail")
    assert had_window == [False, True]


def test_stopping_starts_nothing(desk: Desk):
    with pytest.raises(ToolError, match="Abgebrochen"):
        desk.launch("WhatsApp", "Files", cancelled=lambda: True)
    assert not desk.pages and not desk.begun


# One after the other


def test_a_hidden_tab_is_reached_with_the_shortcut(desk: Desk):
    desk.launch("WhatsApp", "Google Kalender", "Gmail")
    assert desk.title == "Gmail"
    desk.look("Google Kalender")
    assert desk.title == "Google Calendar" and desk.desktop.pressed == ["ctrl+shift+tab"]
    desk.look("Gmail")
    assert desk.title == "Gmail" and desk.desktop.pressed[1:] == ["ctrl+tab"]
    assert not desk.desktop.clicks and len(desk.pages) == 3


def test_tabs_in_the_order_of_their_use(desk: Desk):
    desk.desktop.by_last_use = True
    desk.launch("WhatsApp", "Google Kalender", "Gmail")
    desk.look("WhatsApp")
    assert desk.title == "WhatsApp"
    assert desk.desktop.pressed[-1] == "ctrl+pageup" and not desk.desktop.clicks


def test_without_shortcuts_the_mouse_clicks_the_tab(desk: Desk):
    desk.desktop.dead = {"ctrl+tab", "ctrl+shift+tab", "ctrl+pageup", "ctrl+pagedown"}
    desk.launch("WhatsApp", "Gmail")
    desk.look("WhatsApp")
    assert desk.title == "WhatsApp" and len(desk.desktop.clicks) == 1
    assert desk.desktop.pressed == ["ctrl+shift+tab"] * 2 + ["ctrl+pageup"] * 2


def test_a_bookmark_with_the_same_name_is_not_clicked(desk: Desk):
    desk.launch("WhatsApp", "Gmail")
    desk.desktop.tabs[1] = "Something"  # the user has opened another page there
    desk.desktop.bookmark = "WhatsApp"
    with pytest.raises(ToolError) as failed:
        desk.look("WhatsApp")
    assert failed.value.code == "TAB_NOT_FOUND" and not desk.desktop.clicks


def test_open_app_finds_the_tab_instead_of_a_second_one(desk: Desk):
    desk.launch("WhatsApp", "Gmail")
    service = desktop.missing_web_app("WhatsApp")
    assert service
    action = Action(
        ToolCall("open_app", {"name": "WhatsApp"}), desktop.Risk.REVERSIBLE, "WhatsApp",
        url=service.url, turn_id=1,
    )  # fmt: skip
    output = desk.tools.show_web_app(action, service, desk.page, lambda: False)
    assert "schon offen" in output.text and desk.title == "WhatsApp" and len(desk.pages) == 2


def test_no_key_goes_to_a_confidential_or_private_page(desk: Desk):
    desk.launch("WhatsApp", "Gmail")
    for title in ("about:logins", "Bank (Private Browsing)"):
        desk.desktop.open(title)
        before = len(desk.desktop.played)
        with pytest.raises(ToolError):
            desk.look("WhatsApp")
        assert len(desk.desktop.played) == before
        desk.tools._known_tabs["WhatsApp"] = "Firefox"  # pyright: ignore[reportPrivateUsage]


def test_the_user_comes_first(desk: Desk):
    desk.launch("WhatsApp", "Gmail")
    desk.desktop.user_is_active = True
    with pytest.raises(Interrupted):
        desk.look("WhatsApp")
    assert not desk.desktop.pressed


def test_a_window_that_pops_up_stops_the_search(desk: Desk):
    desk.launch("WhatsApp", "Google Kalender", "Gmail")
    react = desk.desktop.react

    def pops_up(events: list[list[Any]]) -> None:
        react(events)
        desk.desktop.add("telegram", "Telegram")

    desk.desktop.on_play = pops_up
    with pytest.raises(ToolError) as failed:
        desk.look("WhatsApp")
    assert failed.value.code == "WINDOW_CHANGED" and len(desk.desktop.pressed) == 1


@pytest.mark.parametrize(
    ("title", "code"),
    [("web.whatsapp.com", "STILL_LOADING"), ("Sign in - Google Accounts", "LOGIN_NEEDED")],
)
def test_a_page_that_is_not_ready_is_not_read(desk: Desk, title: str, code: str):
    desk.launch("WhatsApp", "Google Kalender", "Telegram")
    is_login = code == "LOGIN_NEEDED"
    desk.desktop.tabs[2 if is_login else 1] = title
    desk.desktop.show(desk.desktop.now)
    with pytest.raises(ToolError) as failed:
        desk.look("Google Kalender" if is_login else "WhatsApp")
    assert failed.value.code == code


def test_the_log_names_each_one(desk: Desk):
    desk.launch("WhatsApp", "Telegram")
    told = [entry["action"] for entry in desk.log.latest(10)]
    assert {"Gleichzeitig öffnen: WhatsApp", "Gleichzeitig öffnen: Telegram"} <= set(told)


def test_what_three_programs_showed_stays_until_the_answer():
    """Otherwise, the first one is told as empty."""
    steps = [
        Step(
            number, number, "", ToolCall(tool, {}), tool, state=StepState.OK,
            result=f"{tool}\ntext {number}", origin=Origin.SCREEN,
        )
        for number, tool in enumerate(["check_messages", "read_all", "read_all", "read_all"])
    ]  # fmt: skip
    told = [m.content for m in step_messages(steps) if m.role == "tool"]
    assert [f"text {n}" in text for n, text in enumerate(told)] == [True] * 4
