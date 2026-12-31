"""Several windows at once: knowing them, operating a certain one, and hiding confidential ones."""

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from clicking import complete
from PIL import Image

from cgd.domain.errors import Interrupted, ToolError
from cgd.domain.grants import Grant
from cgd.domain.models import Action, Decision, Exposure, Origin, Step, StepState, ToolCall
from cgd.orchestrator.context import step_messages
from cgd.orchestrator.service import _was_interrupted  # pyright: ignore[reportPrivateUsage]
from cgd.policy.engine import AssistantPolicy
from cgd.policy.files import FileScope
from cgd.policy.plugins import CONTROL, Plugins
from cgd.tools import control, desktop, window_extension
from cgd.tools.action_log import ActionLog
from cgd.tools.control import SEVERAL, ControlTools
from cgd.tools.desktop import App
from cgd.tools.fake_desktop import FakeDesktop
from cgd.tools.registry import TOOLS
from cgd.tools.windows import Inventory, Window, arranged, inventory


def app(file: str, name: str, kind: str) -> App:
    names, kinds = frozenset({name.lower()}), frozenset({kind})
    return App(Path(f"/a/{file}.desktop"), name, names, kinds, file)


APPS = [
    app("firefox", "Firefox", "WebBrowser"),
    app("org.gnome.TextEditor", "Texteditor", "TextEditor"),
    app("org.gnome.Ptyxis", "Terminal", "TerminalEmulator"),
    app("thunderbird", "Thunderbird", "Email"),
]
EDITOR, TERMINAL = "org.gnome.TextEditor", "org.gnome.Ptyxis"


class Desk:
    def __init__(self, root: Path):
        self.desktop = FakeDesktop(["Neuer Beitrag", "Jetzt kaufen"])
        self.plugins = Plugins(root / "plugins.json")
        self.plugins.turn(CONTROL, True)
        self.log = ActionLog(root / "actions.jsonl")
        self.tools = ControlTools(self.desktop, self.plugins, self.log, 3)
        self.policy = AssistantPolicy(FileScope([], root, root / "data"), self.plugins)
        self.grant: Grant | None = None

    def prepare(self, tool: str, /, **arguments: Any) -> Action:
        arguments = complete(self.tools, tool, arguments)
        call = ToolCall(tool, arguments)
        parsed = TOOLS[tool].model_validate(arguments)
        return replace(self.tools.prepare(call, parsed), grant=self.grant)  # type: ignore[arg-type]

    def decide(self, tool: str, /, **arguments: Any) -> Decision:
        return self.policy.decide(self.prepare(tool, **arguments), Exposure(grant=self.grant))

    def execute(self, action: Action) -> str:
        arguments = TOOLS[action.call.name].model_validate(dict(action.call.arguments))
        return self.tools.execute(action, arguments, lambda: False).text  # type: ignore[arg-type]

    def run(self, tool: str, /, **arguments: Any) -> str:
        return self.execute(self.prepare(tool, **arguments))

    def typed(self) -> str:
        events = self.desktop.played
        return "".join(chr(e[1]) for e in events if e[0] == "key" and e[2] and e[1] < 0x100)

    def in_front(self) -> str:
        return self.desktop.focus()["title"]


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Desk:
    def installed(hidden: str = "") -> Any:
        return iter(APPS)

    def start(app: App) -> None:
        pytest.fail(f"{app.name} would really be started.")

    def runs(app: App) -> bool:
        return True

    monkeypatch.setattr(desktop, "installed", installed)
    monkeypatch.setattr(control, "installed", installed)
    monkeypatch.setattr(control, "start", start)
    monkeypatch.setattr(control, "is_running", runs)
    monkeypatch.setattr(control, "_can_quit", lambda app: False)  # pyright: ignore
    for name in ("SETTLE_SECONDS", "REACT_SECONDS", "HOVER_SECONDS"):
        monkeypatch.setattr(control, name, 0)
    for name, seconds in (("CLOSE_SECONDS", 0.2), ("SWITCH_SECONDS", 0.1)):
        monkeypatch.setattr(control, name, seconds)
    return Desk(tmp_path)


def test_all_windows_are_listed_with_their_state(desk: Desk):
    desk.desktop.add("firefox", "Wetter", box=[0, 0, 400, 400])
    desk.desktop.add("firefox", "Karte", workspace=2)
    desk.desktop.windows_open[0]["is_shown"] = False  # type: ignore[index]
    desk.desktop.add(TERMINAL, "make", is_minimized=False)
    desk.desktop.add(EDITOR, "notiz.txt")
    text = desk.run("list_windows")
    assert text.startswith("4 Fenster erkannt (multi_window_supported: true)")
    assert "Texteditor – „notiz.txt“, Arbeitsfläche 1, Bildschirm 1, im Vordergrund" in text
    assert "Firefox – „Karte“, Arbeitsfläche 2, Bildschirm 1, auf einer anderen" in text
    assert "Firefox – „Wetter“, Arbeitsfläche 1, Bildschirm 1, verdeckt, 400×400" in text
    assert not desk.desktop.is_started, "needs no remote control"
    assert text == desk.run("list_windows"), "the numbers stay"


def test_without_the_extension_the_status_is_clear(desk: Desk, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(control, "_units", lambda: ["app-gnome-firefox-1.scope"])
    desk.desktop.app, desk.desktop.title = EDITOR, "notiz.txt"
    text = desk.run("list_windows")
    assert "multi_window_supported: false" in text and "Texteditor – „notiz.txt“" in text
    assert "Laufen auch, sagen aber nichts über ihre Fenster: Firefox" in text
    with pytest.raises(ToolError, match="Einschalten") as failed:
        desk.prepare("focus_window", window=1)
    assert failed.value.code == "MULTI_WINDOW_UNSUPPORTED"


def test_a_workflow_over_three_windows(desk: Desk):
    for name, title in ((TERMINAL, "make"), ("firefox", "Formular"), (EDITOR, "notiz.txt")):
        desk.desktop.add(name, title)
    desk.run("list_windows")  # editor 1, browser 2, terminal 3 by last use
    numbers = {w: n for n, w in enumerate(["notiz.txt", "Formular", "make"], 1)}
    text = desk.run("list_windows")
    numbers = {
        t: int(text.split(f" – „{t}“")[0].rpartition("[")[2].partition("]")[0]) for t in numbers
    }
    assert desk.decide("press_keys", keys="ctrl+c", window=numbers["notiz.txt"]).outcome == "allow"
    desk.run("press_keys", keys="ctrl+c", window=numbers["notiz.txt"])
    desk.run("press_keys", keys="ctrl+v", window=numbers["Formular"])
    assert desk.in_front() == "Formular"
    command = {"text": "make", "window": numbers["make"]}
    assert desk.decide("type_text", **command).outcome == "ask", "it could run there"
    desk.desktop.is_touched = True
    text = desk.execute(replace(desk.prepare("type_text", **command), approved=True))
    assert "Text eingeben (4 Zeichen) in Terminal – „make“ (Arbeitsfläche 1)" in text
    assert desk.in_front() == "make" and desk.typed().endswith("make")
    assert ["overview", True] not in desk.desktop.played


def test_going_back_to_the_window_before(desk: Desk):
    desk.desktop.add("firefox", "Formular")
    desk.desktop.add(EDITOR, "notiz.txt")
    text = desk.run("press_keys", keys="f5", app="Firefox", go_back=True)
    assert "wieder Texteditor im Vordergrund" in text and desk.in_front() == "notiz.txt"
    with pytest.raises(ToolError, match="look_at_screen"):
        desk.prepare("click", number=1)


def number_of(desk: Desk, title: str) -> int:
    text = desk.run("list_windows")
    return int(text.split(f" – „{title}“")[0].rpartition("[")[2].partition("]")[0])


def test_one_of_two_windows_of_the_same_program(desk: Desk):
    desk.desktop.add("firefox", "Alpha", workspace=2)
    desk.desktop.add("firefox", "Beta")
    alpha = number_of(desk, "Alpha")
    action = desk.prepare("type_text", text="x", window=alpha)
    assert action.title.endswith("in Firefox – „Alpha“ (Arbeitsfläche 2)")
    desk.execute(action)
    assert desk.in_front() == "Alpha"
    entry = desk.log.latest(1)[0]
    assert entry["app"] == "Firefox – „Alpha“ (Arbeitsfläche 2)"
    # By its name, the one that was used last is meant.
    assert "Alpha" in desk.prepare("press_keys", keys="f5", app="Firefox").title
    with pytest.raises(ToolError, match="gehört zu Firefox"):
        desk.prepare("press_keys", keys="f5", app="Terminal", window=alpha)


def test_a_click_belongs_to_the_window_under_it(desk: Desk):
    """The one in front does not matter: a terminal beside it would run something."""
    right = {"box": [450, 0, 450, 500]}
    desk.desktop.add("CGD", "CGD", **right)
    desk.desktop.add("firefox", "Beitrag", box=[0, 0, 450, 500])
    desk.run("look_at_screen")
    assert "Firefox" in desk.prepare("click", number=1).title
    assert desk.decide("click", x=900, y=900, target="Erlauben").outcome == "deny", "CGD itself"
    other = desk.prepare("click", number=1, window=number_of(desk, "Beitrag"))
    assert other.control and other.control.window == "Beitrag"
    with pytest.raises(ToolError, match="look_at_screen mit window"):
        desk.prepare("click", number=1, window=number_of(desk, "CGD"))


def test_no_click_if_another_window_lies_there_now(desk: Desk):
    desk.desktop.add("firefox", "Beitrag")
    desk.run("look_at_screen")
    action = desk.prepare("click", number=1)
    desk.desktop.add(TERMINAL, "make")
    with pytest.raises(ToolError, match="gewechselt"):
        desk.execute(action)
    assert not desk.desktop.played


def test_what_was_approved_does_not_reach_another_page(desk: Desk):
    desk.desktop.add("firefox", "(1) Nachrichten")
    action = replace(desk.prepare("press_keys", keys="f5", app="Firefox"), approved=True)
    desk.desktop.windows_open[0]["title"] = "(2) Nachrichten"  # type: ignore[index]
    desk.execute(action)
    desk.desktop.played.clear()
    desk.desktop.windows_open[0]["title"] = "Überweisung"  # type: ignore[index]
    with pytest.raises(ToolError, match="gewechselt"):
        desk.execute(action)
    assert not desk.desktop.played


# Confidential windows


def test_confidential_windows_are_neither_named_nor_seen(desk: Desk):
    desk.desktop.add("KeePassXC", "Meine Datenbank", box=[450, 0, 450, 500])
    desk.desktop.add("thunderbird", "Kündigung", box=[0, 250, 450, 250])  # its plugin is off
    desk.desktop.add("firefox", "Wetter", box=[0, 0, 450, 250])
    listed, seen = desk.run("list_windows"), desk.run("look_at_screen")
    for text in (listed, seen):
        assert "Wetter" in text and "2 Fenster (vertraulich" in text
        assert not any(word in text for word in ("KeePass", "Datenbank", "Kündigung"))
    view = desk.tools._view  # pyright: ignore[reportPrivateUsage]
    assert view and view.image.getpixel((700, 250)) == view.image.getpixel((100, 400)) == (0, 0, 0)
    assert view.image.getpixel((300, 10)) == (255, 255, 255)
    # Even with a number from before it became confidential.
    number = number_of(desk, "Wetter")
    desk.desktop.windows_open[0]["title"] = "Sparkasse Online-Banking"  # type: ignore[index]
    assert desk.decide("focus_window", window=number).outcome == "deny"
    assert desk.decide("arrange_windows", windows=[number], layout="left").outcome == "deny"
    action = desk.prepare("press_keys", keys="f5", window=number)
    assert "Sparkasse" not in action.title
    assert desk.policy.decide(action, Exposure()).outcome == "deny"


def test_a_grant_shows_them_but_nothing_is_kept(desk: Desk):
    desk.desktop.add("firefox", "Sparkasse Online-Banking")
    desk.desktop.add(EDITOR, "notiz.txt")
    desk.grant = Grant()
    action = desk.prepare("list_windows")
    arguments = TOOLS["list_windows"]()
    output = desk.tools.execute(action, arguments, lambda: False)  # type: ignore[arg-type]
    assert "Sparkasse" in output.text and output.is_sensitive
    assert "Sparkasse" not in desk.prepare("press_keys", keys="f5", app="Firefox").title
    assert "Sparkasse" not in json.dumps(desk.log.latest(9))


def test_what_lies_on_top_of_a_private_window_stays_visible():
    windows = (
        Window(1, "Bank", "", box=(100, 0, 100, 100), layer=1, is_shown=True),
        Window(2, "Editor", "", box=(100, 0, 50, 100), layer=2, is_shown=True),
    )

    def pixels(found: Inventory) -> list[Any]:
        image = Image.new("RGB", (400, 200), "white")  # twice as fine as the desktop
        found.cover(image, lambda w: w.app == "Bank")
        return [image.getpixel((x, 100)) != (0, 0, 0) for x in (100, 250, 350)]

    found = Inventory(windows, True, region=(0, 0, 200, 100))
    assert pixels(found) == [True, True, False]
    assert pixels(replace(found, mode="overview")) == [False] * 3
    assert pixels(replace(found, region=None)) == [False] * 3, "it could be anywhere"
    assert pixels(replace(found, region=(-200, 0, 200, 100))) == [True] * 3, "another screen"


def test_the_place_of_the_shared_screen_is_only_used_if_it_is_certain():
    def region(position: Any, *sizes: int) -> Any:
        monitors = [
            {"box": (n * 9, 0, s, 5), "work_area": (0, 0, 1, 1)} for n, s in enumerate(sizes)
        ]
        found = {
            "multi_window_supported": True, "windows": [], "mode": "normal", "workspace": 1,
            "workspaces": 1, "monitors": monitors, "stream": {"position": position, "size": [8, 5]},
        }  # fmt: skip
        return inventory(found, lambda _: Window(0, "", "")).region

    assert region([9, 0], 8, 8) == (9, 0, 8, 5)
    assert region(None, 8) == (0, 0, 8, 5) and region(None, 4, 8) == (9, 0, 8, 5)
    assert region(None, 8, 8) is None


# Arranging, closing, giving way


def test_windows_are_arranged(desk: Desk):
    desk.desktop.add("firefox", "Wetter")
    desk.desktop.add(EDITOR, "notiz.txt")
    numbers = [number_of(desk, "Wetter"), number_of(desk, "notiz.txt")]
    assert desk.decide("arrange_windows", windows=numbers, layout="side_by_side").outcome == "allow"
    text = desk.run("arrange_windows", windows=numbers, layout="side_by_side")
    boxes = {w["title"]: w["box"] for w in desk.desktop.windows()["windows"]}
    assert boxes == {"Wetter": [0, 20, 450, 480], "notiz.txt": [450, 20, 450, 480]}
    assert text.startswith("Nebeneinander anordnen: Firefox – „Wetter“ (Arbeitsfläche 1), Text")
    with pytest.raises(ToolError, match="side_by_side"):
        desk.prepare("arrange_windows", windows=numbers, layout="left")


def test_layouts_fill_the_area_without_gaps():
    for layout, count in (("side_by_side", 3), ("stacked", 2), ("grid", 3), ("grid", 4)):
        places = arranged(layout, count, (0, 32, 1001, 701))  # type: ignore[arg-type]
        assert sum(w * h for _, (_, _, w, h) in places) == 1001 * 701
    assert arranged("maximize", 1, (0, 0, 9, 9))[0][0] == "maximized"


def test_closing_one_window_in_the_background(desk: Desk):
    desk.desktop.add("firefox", "Alpha")
    desk.desktop.add("firefox", "Beta")
    desk.desktop.add(EDITOR, "notiz.txt")
    alpha = number_of(desk, "Alpha")
    decision = desk.decide("close_app", window=alpha)
    assert decision.outcome == "allow"
    action = desk.prepare("close_app", window=alpha)
    assert action.title == "Fenster schließen: Firefox – „Alpha“ (Arbeitsfläche 1)"
    assert "wurde geschlossen" in desk.execute(replace(action, approved=True))
    assert desk.in_front() == "notiz.txt" and not desk.desktop.played
    with pytest.raises(ToolError, match="schon geschlossen"):
        desk.execute(action)
    with pytest.raises(ToolError, match="nicht mehr"):
        desk.prepare("focus_window", window=alpha)
    desk.desktop.add("firefox", "Gamma")
    assert desk.prepare("close_app", name="Firefox").title.endswith("(alle 2 Fenster)")
    desk.desktop.keeps_open = True
    text = desk.run("close_app", name="Firefox")
    assert "noch offen" in text and "STILL_OPEN" in text and "Neuer Beitrag" in text
    assert "noch offen" in desk.run("close_app", name="Firefox")
    with pytest.raises(ToolError, match="schon zweimal") as failed:
        desk.run("close_app", name="Firefox")
    assert failed.value.code == "RETRY_LIMIT"


def test_the_user_stops_everything(desk: Desk):
    desk.desktop.add("firefox", "Wetter")
    desk.desktop.add(EDITOR, "notiz.txt")
    number = number_of(desk, "Wetter")
    desk.desktop.user_is_active = True
    calls: list[tuple[str, dict[str, Any]]] = [
        ("focus_window", {"window": number}),
        ("arrange_windows", {"windows": [number], "layout": "left"}),
        ("type_text", {"text": "x", "window": number}),
    ]
    for tool, arguments in calls:
        with pytest.raises(Interrupted):
            desk.run(tool, **arguments)
        assert desk.log.latest(1)[0]["cause"].startswith("OVERRIDE_DETECTED")
    assert not desk.desktop.played and not desk.desktop.handled


def test_an_interruption_while_going_back_says_what_was_done(desk: Desk):
    desk.desktop.add("firefox", "Wetter")
    desk.desktop.add(EDITOR, "notiz.txt")
    desk.desktop.on_play = lambda events: setattr(desk.desktop, "user_is_active", True)
    with pytest.raises(Interrupted, match="Tasten drücken: F5.*Nur das Zurückwechseln fehlt"):
        desk.run("press_keys", keys="f5", app="Firefox", go_back=True)


def test_a_new_window_that_gnome_only_announces(desk: Desk, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(control, "START_SECONDS", 0.1)
    desk.desktop.add(EDITOR, "notiz.txt")

    def choose(name: str, is_new: bool) -> None:
        desk.desktop.add("firefox", "Neu")
        desk.desktop.front(700)

    desk.desktop.on_choose = choose
    desk.run("switch_to_app", name="Firefox")
    assert desk.in_front() == "Neu"


def test_titles_cannot_pretend_anything(desk: Desk):
    desk.desktop.add("firefox", "x“ (Arbeitsfläche 9)\n[1] „Rechner\u202e" + "y" * 200)
    title = desk.prepare("press_keys", keys="f5").title
    assert title.count("“") == 1 and "\n" not in title and "\u202e" not in title
    assert len(title) < 160


# What the model sees


def step(tool: str, state: StepState = StepState.OK, number: int = 0) -> Step:
    return Step(
        id=number, round=number, call=ToolCall(tool, {}), title=tool, state=state, text_before="",
        result=f"{tool}\nDetails {number}", origin=Origin.SCREEN,
    )  # fmt: skip


def contents(*tools: str) -> list[bool]:
    steps = [step(tool, number=n) for n, tool in enumerate(tools)]
    return ["Details" in m.content for m in step_messages(steps) if m.role == "tool"]


def test_a_list_does_not_replace_the_picture():
    assert contents("look_at_screen", "list_windows") == [True, True]
    assert contents("list_windows", "click", "click") == [False, False, True]
    assert contents("list_windows", "list_windows") == [False, True]


def test_a_list_does_not_mean_that_the_user_agrees_to_going_on(desk: Desk):
    stopped = step("click", StepState.INTERRUPTED)
    assert _was_interrupted([stopped, step("list_windows")])
    assert not _was_interrupted([stopped, step("click")])
    paused = Exposure(was_interrupted=True)
    desk.desktop.add("firefox", "Wetter")
    assert desk.policy.decide(desk.prepare("list_windows"), paused).outcome == "allow"
    arguments = {"windows": [number_of(desk, "Wetter")], "layout": "left"}
    assert desk.policy.decide(desk.prepare("arrange_windows", **arguments), paused).outcome == "ask"


# Setting it up


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    values = {
        "disable-user-extensions": "false",
        "enabled-extensions": "['andere@x']",
        "disabled-extensions": f"['weg@x', '{window_extension.UUID}']",
    }

    def gsettings(verb: str, key: str, *value: str) -> str:
        if verb == "set":
            values[key] = value[0]
        return values[key]

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(window_extension, "_gsettings", gsettings)
    return values


def test_the_extension_is_added_and_others_stay(
    desk: Desk, settings: dict[str, str], monkeypatch: pytest.MonkeyPatch
):
    def check() -> Callable[..., Any]:
        return next(c for c in desk.tools.checks() if c.name == SEVERAL)  # type: ignore[return-value]

    assert check().fix == "extension"  # type: ignore[attr-defined]
    window_extension.install()
    window_extension.install()
    assert settings["enabled-extensions"] == f"['andere@x', '{window_extension.UUID}']"
    assert settings["disabled-extensions"] == "['weg@x']"
    about = json.loads((window_extension.folder() / "metadata.json").read_text())
    assert about["uuid"] == window_extension.folder().name and "51" in about["shell-version"]
    assert "Melde dich" in check().hint and not check().fix  # type: ignore[attr-defined]


@pytest.mark.parametrize("text", ["kaputt", "@as [", "5"])
def test_an_unreadable_list_of_extensions_is_not_overwritten(settings: dict[str, str], text: str):
    settings["enabled-extensions"] = text
    with pytest.raises(ToolError, match="nicht lesbar"):
        window_extension.install()
    assert settings["enabled-extensions"] == text


def test_an_empty_list_of_extensions(settings: dict[str, str]):
    settings["enabled-extensions"] = "@as []"
    window_extension.install()
    assert settings["enabled-extensions"] == f"['{window_extension.UUID}']"
