"""An open window is used again, but not a tab that already contains something else."""

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from cgd.domain.errors import ToolError
from cgd.domain.models import Exposure, ToolCall
from cgd.policy.engine import AssistantPolicy
from cgd.policy.files import FileScope
from cgd.policy.plugins import CONTROL, Plugins
from cgd.tools import control, desktop
from cgd.tools.action_log import ActionLog
from cgd.tools.control import ControlTools
from cgd.tools.desktop import App
from cgd.tools.fake_desktop import FakeDesktop
from cgd.tools.registry import TOOLS
from cgd.tools.tabs import is_blank, is_secluded, shortcut


def app(file: str, name: str, *kinds: str) -> App:
    names = frozenset({name.lower()})
    return App(Path(f"/a/{file}.desktop"), name, names, frozenset(kinds), file, names)


FIREFOX = app("firefox", "Firefox Nightly", "WebBrowser")
EDITOR = app("org.gnome.TextEditor", "Texteditor", "TextEditor")
CODE = app("code", "Visual Studio Code", "TextEditor", "IDE")
TERMINAL = app("org.gnome.Ptyxis", "Terminal", "TerminalEmulator")
FILES = app("org.gnome.Nautilus", "Dateien", "FileManager")
WRITER = app("libreoffice-writer", "LibreOffice Writer", "WordProcessor")
CALCULATOR = app("org.gnome.Calculator", "Rechner", "Calculator")
APPS = [FIREFOX, EDITOR, CODE, TERMINAL, FILES, WRITER, CALCULATOR]
NAMES = {0xFFE3: "ctrl", 0xFFE1: "shift"}


class Desk:
    """Programs that open a tab with their shortcut, and a window through the search."""

    def __init__(self, root: Path):
        self.desktop = FakeDesktop(["Seite"], "org.gnome.Calculator", "Rechner")
        self.desktop.on_play, self.desktop.on_choose = self.play, self.choose
        plugins = Plugins(root / "plugins.json")
        for plugin in (CONTROL, "terminal", "files"):
            plugins.turn(plugin, True)
        self.control = ControlTools(
            self.desktop, plugins, ActionLog(root / "actions.jsonl"), 3
        )  # fmt: skip
        self.policy = AssistantPolicy(FileScope([], root, root / "data"), plugins)
        self.titles = {a.id: f"Etwas anderes - {a.name}" for a in APPS}
        self.has_tabs = True
        self.shortcuts: list[str] = []
        self.new_windows = 0
        self.turn = 1

    def choose(self, name: str, is_new: bool) -> None:
        found = next(a for a in APPS if a.name == name)
        self.new_windows += is_new
        if self.desktop.windows_open is not None:
            self.desktop.add(found.id, "Neuer Tab")
        self.desktop.app = found.id
        self.desktop.title = "Neuer Tab" if is_new else self.titles[found.id]

    def play(self, events: list[list[Any]]) -> None:
        keys = [e[1] for e in events if e[0] == "key" and e[2] == 1]
        if len(keys) > 1 and keys[0] in NAMES and events[0][0] == "key":
            self.shortcuts.append("+".join(NAMES.get(k) or chr(k) for k in keys))
            if self.has_tabs:
                self.show("Unbenannt")

    def show(self, title: str) -> None:
        self.desktop.texts = [f"{title} {len(self.shortcuts)} ████"]
        self.desktop.title = title
        for window in self.desktop.windows_open or []:
            if window["is_active"]:
                window["title"] = title

    def run(self, tool: str, /, **arguments: Any) -> str:
        parsed: Any = TOOLS[tool].model_validate(arguments)
        action = self.control.prepare(ToolCall(tool, arguments), parsed)
        assert self.policy.decide(action, Exposure()).outcome == "allow"
        output = self.control.execute(replace(action, turn_id=self.turn), parsed, lambda: False)
        return f"{output.text} {output.code}"

    def open(self, wanted: App, **how: str) -> str:
        return self.run("open_app", name=wanted.name, **how)

    def refusal(self, tool: str, /, **arguments: Any) -> str:
        with pytest.raises(ToolError) as failed:
            self.run(tool, **arguments)
        return failed.value.code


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
    for name in ("SETTLE_SECONDS", "REACT_SECONDS", "HOVER_SECONDS", "SEARCH_SECONDS"):
        monkeypatch.setattr(control, name, 0)
    monkeypatch.setattr(control, "SWITCH_SECONDS", 0.2)
    return Desk(tmp_path)


# A new tab, or the one that is open


@pytest.mark.parametrize(
    ("wanted", "keys"),
    [
        (FIREFOX, "ctrl+t"),
        (EDITOR, "ctrl+t"),
        (CODE, "ctrl+n"),
        (TERMINAL, "ctrl+shift+t"),
        (FILES, "ctrl+t"),
        (WRITER, "ctrl+n"),
    ],
)
def test_a_new_task_gets_a_new_tab_in_the_open_window(desk: Desk, wanted: App, keys: str):
    text = desk.open(wanted)
    assert desk.shortcuts == [keys] and not desk.new_windows
    assert "war schon offen" in text
    assert ("Dokument ist offen" if wanted is WRITER else "Ein neuer Tab ist offen") in text


def test_a_program_without_tabs_is_only_brought_to_the_front(desk: Desk):
    text = desk.open(CALCULATOR)
    assert not desk.shortcuts and not desk.new_windows and "war schon offen" in text


def test_an_empty_tab_is_used(desk: Desk):
    desk.titles["firefox"] = "Neuer Tab — Firefox Nightly"
    assert "ist leer und wird benutzt" in desk.open(FIREFOX) and not desk.shortcuts


def test_one_task_gets_one_tab(desk: Desk):
    desk.open(FIREFOX)
    desk.open(FIREFOX)
    assert desk.shortcuts == ["ctrl+t"], "it goes on in the tab of this task"
    desk.open(FIREFOX, new="tab")
    assert len(desk.shortcuts) == 2, "one more on request"
    desk.turn = 2
    desk.open(FIREFOX, new="current")
    assert len(desk.shortcuts) == 2
    desk.turn = 3
    desk.open(FIREFOX)
    assert len(desk.shortcuts) == 3, "the next task begins anew"


def test_a_moving_picture_in_the_old_tab_is_no_new_tab(desk: Desk):
    desk.has_tabs = False
    play = desk.desktop.on_play

    def moves(events: list[list[Any]]) -> None:
        play(events)
        desk.desktop.texts = [f"Video {len(desk.desktop.played)} ████"]

    desk.desktop.on_play = moves
    text = desk.open(FIREFOX)
    assert "NO_STATE_CHANGE" in text and "Gib dort nichts ein" in text and "Dialog" in text
    assert desk.refusal("type_text", text="Wetter", app=FIREFOX.name) == "TAB_IN_USE"


# A new window


def test_a_window_on_another_workspace_is_left_alone(desk: Desk):
    desk.desktop.add("firefox", "Arbeit", workspace=2)
    desk.desktop.add("org.gnome.Calculator", "Rechner")
    text = desk.open(FIREFOX)
    assert desk.new_windows == 1 and "anderen Arbeitsfläche" in text and not desk.shortcuts


def test_a_certain_tab_may_be_on_another_workspace(desk: Desk):
    desk.desktop.add("firefox", "Arbeit", workspace=2)
    desk.desktop.add("org.gnome.Calculator", "Rechner")
    assert "Ein neuer Tab ist offen" in desk.open(FIREFOX, new="tab") and not desk.new_windows


def test_the_window_on_this_workspace_is_preferred(desk: Desk):
    here = desk.desktop.add("firefox", "Hier")
    desk.desktop.add("firefox", "Dort", workspace=2)
    desk.desktop.add("org.gnome.Calculator", "Rechner")
    desk.open(FIREFOX)
    assert desk.desktop.focus()["id"] == here and desk.shortcuts == ["ctrl+t"]


def test_a_dialog_is_not_disturbed(desk: Desk):
    window = desk.desktop.add("org.gnome.TextEditor", "brief.txt")
    desk.desktop.add("org.gnome.TextEditor", "Speichern?", parent=window)
    text = desk.open(EDITOR)
    assert desk.new_windows == 1 and "Dialog" in text and not desk.shortcuts


@pytest.mark.parametrize("has_extension", [True, False])
def test_a_private_window_gets_no_other_task(desk: Desk, has_extension: bool):
    title = "Geschenke — Firefox Nightly Privater Modus"
    desk.titles["firefox"] = title
    if has_extension:
        desk.desktop.add("firefox", title)
    text = desk.open(FIREFOX)
    assert desk.new_windows == 1 and "privates" in text and not desk.shortcuts


def test_the_new_window_is_the_one_in_front(desk: Desk):
    old = desk.desktop.add("firefox", "Alt")

    def behind(name: str, is_new: bool) -> None:
        desk.desktop.add("firefox", "Neu")
        desk.desktop.front(old)  # GNOME only announces it

    desk.desktop.on_choose = behind
    desk.open(FIREFOX, new="window")
    assert desk.desktop.focus()["title"] == "Neu"


# Nothing is written into what belongs to something else


@pytest.mark.parametrize("wanted", [EDITOR, FIREFOX, TERMINAL, WRITER])
def test_nothing_is_typed_into_an_unknown_tab(desk: Desk, wanted: App):
    assert desk.refusal("type_text", text="Einkaufsliste", app=wanted.name) == "TAB_IN_USE"
    assert not desk.desktop.played, "and nobody was asked or disturbed"


def test_an_address_does_not_replace_an_open_page(desk: Desk):
    assert desk.refusal("press_keys", keys="Strg+L", app=FIREFOX.name) == "TAB_IN_USE"
    desk.open(FIREFOX)
    desk.run("press_keys", keys="ctrl+l", app=FIREFOX.name)
    assert desk.shortcuts[-1] == "ctrl+l"


def test_after_looking_or_opening_the_text_goes_in(desk: Desk):
    desk.run("switch_to_app", name=EDITOR.name)
    desk.run("type_text", text="noch eine Zeile", app=EDITOR.name)
    assert not desk.shortcuts, "in the document that was seen"
    desk.turn = 2
    desk.open(CODE)
    desk.run("type_text", text="print", app=CODE.name)
    assert desk.shortcuts == ["ctrl+n"]


def test_looking_at_a_program_brings_it_to_the_front(desk: Desk):
    assert "Etwas anderes - Texteditor" in desk.run("look_at_screen", app=EDITOR.name)
    desk.run("type_text", text="noch eine Zeile", app=EDITOR.name)
    assert not desk.shortcuts


def test_another_document_than_the_one_that_was_seen(desk: Desk):
    desk.run("switch_to_app", name=EDITOR.name)
    desk.show("steuer.txt")
    assert desk.refusal("type_text", text="Hallo", app=EDITOR.name) == "TAB_IN_USE"


def test_a_calculator_needs_no_look(desk: Desk):
    desk.run("type_text", text="3+5", app=CALCULATOR.name, then_press="enter")
    assert ["key", ord("5"), 1] in desk.desktop.played


# Titles


@pytest.mark.parametrize(
    ("wanted", "title", "expected"),
    [
        (FIREFOX, "Neuer Tab — Firefox Nightly", True),
        (FIREFOX, "Firefox Nightly", True),
        (FIREFOX, "Gmail — Firefox Nightly", False),
        (FIREFOX, "", False),
        (EDITOR, "Neues Dokument - Texteditor", True),
        (EDITOR, "• Neues Dokument - Texteditor", False),
        (EDITOR, "notiz.txt - Texteditor", False),
        (CODE, "Untitled-1 - Visual Studio Code", False),
        (WRITER, "Unbenannt 1 - LibreOffice Writer", False),
    ],
)
def test_an_empty_tab_is_known_by_its_title(wanted: App, title: str, expected: bool):
    assert is_blank(wanted, title) == expected


def test_kinds_and_private_windows():
    assert not shortcut(CALCULATOR) and not shortcut(app("foot", "Foot", "TerminalEmulator"))
    assert is_secluded(FIREFOX, "YouTube - Incognito") and not is_secluded(EDITOR, "Inkognito.txt")
    assert not is_secluded(FIREFOX, "Gmail — Firefox Nightly")
