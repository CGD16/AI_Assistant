import json
import stat
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from clicking import complete

from cgd.domain.errors import Interrupted, ToolError
from cgd.domain.models import Action, Control, Decision, Exposure, Origin, Risk, ToolCall
from cgd.policy.engine import AssistantPolicy
from cgd.policy.files import FileScope
from cgd.policy.plugins import CONTROL, PLUGINS, Plugins
from cgd.policy.secrets import REMOVED, is_secret_text, without_keys, without_secrets
from cgd.tools import action_log, control, desktop
from cgd.tools.action_log import ActionLog
from cgd.tools.control import ControlTools, canonical
from cgd.tools.desktop import App
from cgd.tools.fake_desktop import FakeDesktop
from cgd.tools.registry import TOOLS


def app(file: str, name: str, kind: str, command: str) -> App:
    return App(
        Path(f"/a/{file}.desktop"), name, frozenset({name.lower()}), frozenset({kind}), command
    )


APPS = [
    app("firefox", "Firefox", "WebBrowser", "firefox"),
    app("org.gnome.TextEditor", "Texteditor", "TextEditor", "gnome-text-editor"),
    app("org.gnome.Ptyxis", "Terminal", "TerminalEmulator", "ptyxis"),
    app("thunderbird", "Thunderbird", "Email", "thunderbird"),
    app("org.gnome.Calculator", "Rechner", "Calculator", "gnome-calculator"),
]


class Bench:
    def __init__(self, root: Path, texts: list[str], app: str):
        self.desktop = FakeDesktop(texts, app, "Seite")
        self.plugins = Plugins(root / "plugins.json")
        self.plugins.turn(CONTROL, True)
        self.log = ActionLog(root / "actions.jsonl")
        self.tools = ControlTools(self.desktop, self.plugins, self.log, 3)
        self.policy = AssistantPolicy(FileScope([], root, root / "data"), self.plugins)
        self.exposure = Exposure()

    def prepare(self, tool: str, /, **arguments: Any) -> Action:
        arguments = complete(self.tools, tool, arguments)
        call = ToolCall(tool, arguments)
        return self.tools.prepare(call, TOOLS[tool].model_validate(arguments))  # type: ignore[arg-type]

    def decide(self, tool: str, /, **arguments: Any) -> Decision:
        return self.policy.decide(self.prepare(tool, **arguments), self.exposure)

    def execute(self, action: Action, cancelled: Callable[[], bool] = lambda: False) -> str:
        arguments = TOOLS[action.call.name].model_validate(dict(action.call.arguments))
        output = self.tools.execute(action, arguments, cancelled)  # type: ignore[arg-type]
        assert output.origin in (Origin.SCREEN, Origin.NONE)
        return output.text

    def run(self, tool: str, /, **arguments: Any) -> str:
        return self.execute(self.prepare(tool, **arguments))

    def knows(self, *apps: str) -> None:
        """What is open there belongs to the task."""
        for name in apps:
            self.tools._tabs[name] = ""  # pyright: ignore[reportPrivateUsage]

    def pressed(self) -> list[int]:
        return [event[1] for event in self.desktop.played if event[0] == "key" and event[2] == 1]


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Bench:
    def installed(hidden: str = "") -> Any:
        return iter(APPS)

    monkeypatch.setattr(desktop, "installed", installed)
    for name in ("SETTLE_SECONDS", "REACT_SECONDS", "HOVER_SECONDS"):
        monkeypatch.setattr(control, name, 0)
    monkeypatch.setattr(control, "CLOSE_SECONDS", 0.3)
    monkeypatch.setattr(control, "SWITCH_SECONDS", 0.2)

    def start(app: App) -> None:
        pytest.fail(f"{app.name} would really be started.")

    monkeypatch.setattr(control, "start", start)
    return Bench(tmp_path, ["Neuer Beitrag", "Jetzt kaufen"], "firefox")


# Plugins


def test_plugins_are_remembered_and_closed_when_the_file_is_damaged(tmp_path: Path):
    file = tmp_path / "plugins.json"
    plugins = Plugins(file)
    off = {p for p in PLUGINS if not plugins.is_on(p)}
    assert off == {"mail", "calendar", CONTROL}
    assert "Steuern" not in plugins.state("browser").rights
    plugins.turn(CONTROL, True)
    plugins.turn("web", False)
    again = Plugins(file)
    assert again.is_on(CONTROL) and not again.is_on("web")
    assert "Steuern" in again.state("browser").rights and again.state("web").rights == ()
    file.write_text("{kaputt")
    assert not any(state.is_on for state in Plugins(file).states())


def test_what_is_turned_off_offers_to_turn_it_on(bench: Bench):
    bench.plugins.turn(CONTROL, False)
    bench.desktop.focus = lambda: pytest.fail("Nothing may be looked at.")
    calls: list[tuple[str, dict[str, str]]] = [("look_at_screen", {}), ("type_text", {"text": "x"})]
    for tool, arguments in calls:
        decision = bench.decide(tool, **arguments)
        assert (decision.outcome, decision.plugin, decision.grantable) == ("ask", CONTROL, False)
    assert not bench.desktop.played


def test_every_kind_of_action_belongs_to_a_plugin(bench: Bench, tmp_path: Path):
    call = ToolCall("x", {})
    path = (tmp_path / "a.txt",)
    kinds = {
        "files": Action(call, Risk.READ, "", reads=path),
        "terminal": Action(call, Risk.DESTRUCTIVE, "", command="ls"),
        "web": Action(call, Risk.READ, "", query="x"),
        "browser": Action(call, Risk.REVERSIBLE, "", url="https://a.example", app=Path("open")),
        "apps": Action(call, Risk.REVERSIBLE, "", app=Path("x.desktop"), plugin="apps"),
    }
    for plugin, action in kinds.items():
        bench.plugins.turn(plugin, False)
        assert bench.policy.decide(action, Exposure()).plugin == plugin
        bench.plugins.turn(plugin, True)
        assert not bench.policy.decide(action, Exposure()).plugin


def test_an_application_needs_its_own_plugin_too(bench: Bench):
    bench.desktop.app = "thunderbird"
    assert bench.decide("scroll", direction="down").plugin == "mail"
    bench.plugins.turn("mail", True)
    assert bench.decide("scroll", direction="down").outcome == "allow"


def test_turning_control_off_stops_it_and_forgets_the_permission(bench: Bench):
    action = bench.prepare("press_keys", keys="ctrl+t")
    seen: list[bool] = []
    play = bench.desktop.play

    def turned_off(events: Any, cancelled: Callable[[], bool], **how: Any) -> list[str]:
        bench.plugins.turn(CONTROL, False)
        seen.append(cancelled())
        return play(events, cancelled, **how)

    bench.desktop.play = turned_off
    bench.execute(action)
    assert seen == [True] and bench.desktop.was_forgotten


# What asks and what never happens


DECISIONS: list[tuple[str, tuple[str, dict[str, str]], str]] = [
    ("firefox", ("press_keys", {"keys": "Strg + T"}), "allow"),
    ("firefox", ("press_keys", {"keys": "ctrl+w"}), "allow"),
    ("firefox", ("press_keys", {"keys": "alt+f4"}), "allow"),
    ("firefox", ("press_keys", {"keys": "alt+f2"}), "deny"),
    ("firefox", ("press_keys", {"keys": "super+l"}), "deny"),
    ("firefox", ("press_keys", {"keys": "alt+ctrl+delete"}), "deny"),
    ("firefox", ("type_text", {"text": "Wetter Leipzig"}), "allow"),
    ("org.gnome.Ptyxis", ("press_keys", {"keys": "enter"}), "ask"),
    ("org.gnome.Ptyxis", ("type_text", {"text": "ls"}), "ask"),
    ("", ("type_text", {"text": "Hallo"}), "ask"),
    ("", ("look_at_screen", {}), "ask"),
    ("firefox", ("look_at_screen", {}), "allow"),
    ("KeePassXC", ("look_at_screen", {}), "deny"),
    ("Passwörter und Schlüssel", ("scroll", {"direction": "up"}), "deny"),
    ("gnome-shell", ("press_keys", {"keys": "enter"}), "deny"),
    ("firefox", ("type_text", {"text": "DE89 3704 0044 0532 0130 00"}), "deny"),
    ("firefox", ("type_text", {"text": "sk-ant-abcdefghijklmnopqrst"}), "deny"),
    ("firefox", ("close_app", {"name": "Firefox"}), "allow"),
]


@pytest.mark.parametrize(("app", "call", "expected"), DECISIONS)
def test_decisions(
    bench: Bench,
    monkeypatch: pytest.MonkeyPatch,
    app: str,
    call: tuple[str, dict[str, str]],
    expected: str,
):
    def yes(_: App) -> bool:
        return True

    def no(_: App) -> bool:
        return False

    monkeypatch.setattr(control, "is_running", yes)
    monkeypatch.setattr(control, "_can_quit", no)
    bench.desktop.app = app
    assert bench.decide(call[0], **call[1]).outcome == expected


@pytest.mark.parametrize("title", ["Sparkasse – Online-Banking", "about:logins", ".env - projekt"])
def test_confidential_windows_are_neither_seen_nor_operated(bench: Bench, title: str):
    bench.desktop.title = title
    assert bench.decide("look_at_screen").outcome == "deny"
    assert bench.decide("press_keys", keys="ctrl+c").outcome == "deny"


def test_a_password_field_is_only_for_the_user(bench: Bench):
    bench.desktop.is_password = True
    assert bench.decide("type_text", text="Hallo").outcome == "deny"
    assert bench.decide("press_keys", keys="a").outcome == "deny"
    decision = bench.decide("enter_password")
    assert decision.outcome == "ask" and not decision.grantable
    action = bench.prepare("enter_password")
    text = bench.execute(replace(action, approved=True, secret="gEheim!9"))
    assert bench.pressed() == [ord(c) for c in "gEheim!9"]
    saved = (text, repr(action), json.dumps(bench.log.latest(9)))
    assert "gEheim" not in "".join(saved)
    bench.desktop.is_password = False
    with pytest.raises(ToolError, match="kein Passwortfeld"):
        bench.prepare("enter_password")


def test_a_secret_is_recognised_even_before_the_plugin_is_on(bench: Bench):
    bench.plugins.turn(CONTROL, False)
    decision = bench.decide("type_text", text="Passwort: hunter2hunter2")
    assert decision.outcome == "deny" and decision.hides


def test_the_screen_makes_only_commands_more_careful(bench: Bench, tmp_path: Path):
    write = Action(ToolCall("x", {}), Risk.REVERSIBLE, "", writes=(tmp_path / "a.sh",))
    seen = Exposure(screen=True)
    assert bench.policy.decide(write, seen).outcome == "allow"
    search = Action(ToolCall("x", {}), Risk.READ, "", query="x")
    assert bench.policy.decide(search, seen).outcome == "allow"
    command = Action(ToolCall("x", {}), Risk.DESTRUCTIVE, "", command="make")
    assert bench.policy.decide(command, Exposure()).grantable
    assert not bench.policy.decide(command, seen).grantable


def test_going_on_after_the_user_took_over_asks_and_still_names_the_risk(bench: Bench):
    bench.exposure = Exposure(was_interrupted=True)
    assert "weitermachen" in bench.decide("scroll", direction="down").reason
    bench.desktop.app = "org.gnome.Ptyxis"
    reason = bench.decide("press_keys", keys="enter").reason
    assert "weitermachen" in reason and "Terminal" in reason
    bench.desktop.app = "KeePassXC"
    assert bench.decide("scroll", direction="down").outcome == "deny"


def test_the_window_of_cgd_is_never_operated(bench: Bench):
    window = object()
    bench.tools.set_own_focus(window, True)
    assert bench.decide("press_keys", keys="enter").outcome == "deny"
    assert bench.decide("type_text", text="ja").outcome == "deny"
    bench.tools.set_own_focus(window, False)
    assert bench.decide("press_keys", keys="f5").outcome == "allow"
    assert not bench.tools.could_be_own_click
    bench.run("press_keys", keys="f5")
    assert bench.tools.could_be_own_click


def test_a_click_in_the_window_of_cgd_goes_back_to_the_program(bench: Bench, running: list[str]):
    """No click there, but the program that was seen last comes to the front, with a new view."""
    chooses(bench)
    bench.run("look_at_screen")
    window = object()
    bench.tools.set_own_focus(window, True)
    bench.desktop.app = "cgd"
    action = bench.prepare("click", number=1)
    assert action.control and (action.control.kind, action.control.app) == ("switch", "Firefox")
    assert bench.policy.decide(action, bench.exposure).outcome == "allow"

    def comes(name: str, is_new: bool) -> None:
        bench.tools.set_own_focus(window, False)
        bench.desktop.app = "firefox"

    bench.desktop.on_choose = comes
    text = bench.execute(action)
    assert "SELF_WINDOW" in text and "[1] Neuer Beitrag" in text and "Ansicht 2" in text
    assert ["button", control.LEFT, 1] not in bench.desktop.played
    assert "Klick auf" in bench.prepare("click", number=1).title


# Carrying out


def test_look_then_click_on_what_was_seen(bench: Bench):
    with pytest.raises(ToolError, match="look_at_screen"):
        bench.prepare("click", target="Beitrag", number=1)
    text = bench.run("look_at_screen")
    assert "[1] Neuer Beitrag" in text and "Firefox" in text
    assert bench.decide("click", target="Beitrag", number=1).outcome == "allow"
    decision = bench.decide("click", number=2)
    assert (decision.outcome, decision.grantable) == ("ask", False)  # "Jetzt kaufen"
    bench.run("click", target="Beitrag", number=1)
    move, _, down, _, up = bench.desktop.played
    assert 60 / 900 < move[1] < 260 / 900 and 40 / 500 < move[2] < 80 / 500
    assert down[2] == 1 and up[2] == 0
    # Also if the text was not recognised, but the model says what it is.
    assert bench.decide("click", target="Konto löschen", x=900, y=900).outcome == "ask"
    # By position, the label still counts.
    action = bench.prepare("click", target="Kaufen", x=150, y=290)
    assert action.control and action.control.text == "Jetzt kaufen\nKaufen"


def test_no_click_where_something_else_has_appeared(bench: Bench):
    bench.run("look_at_screen")
    action = bench.prepare("click", target="Beitrag", number=1)
    bench.desktop.texts = ["██████████", "Jetzt kaufen"]
    text = bench.execute(action)
    assert "nicht ausgeführt" in text and "SCREEN_CHANGED" in text and "[1]" not in text
    with pytest.raises(ToolError, match="look_at_screen"):
        bench.prepare("click", target="Jetzt kaufen")
    assert bench.log.latest(1)[0]["outcome"] == "nicht ausgeführt"
    assert not bench.desktop.played


def test_nothing_is_typed_into_another_window(bench: Bench):
    action = bench.prepare("type_text", text="Hallo")
    bench.desktop.app = "org.gnome.Ptyxis"
    with pytest.raises(ToolError, match="im Vordergrund"):
        bench.execute(action)
    assert not bench.desktop.played


def test_text_and_shortcuts_become_keys(bench: Bench):
    bench.run("type_text", text="Ä€5", then_press="enter")
    assert bench.pressed() == [0xC4, 0x20AC, ord("5"), 0xFF0D]
    bench.desktop.played.clear()
    bench.run("press_keys", keys="Umschalt+Strg+T")
    held = [(e[1], e[2]) for e in bench.desktop.played if e[0] == "key"]
    ctrl, shift = 0xFFE3, 0xFFE1
    assert held == [(ctrl, 1), (shift, 1), (116, 1), (116, 0), (shift, 0), (ctrl, 0)]


@pytest.mark.parametrize("keys", ["", "ctrl+", "a+b", "quatsch", "ctrl+quatsch"])
def test_unknown_keys(keys: str):
    if keys == "ctrl+":
        assert canonical(keys) == "ctrl"
    else:
        with pytest.raises(ToolError):
            canonical(keys)


def test_the_user_interrupts_and_it_is_recorded(bench: Bench):
    bench.desktop.user_is_active = True
    with pytest.raises(Interrupted, match="Durch Nutzer unterbrochen"):
        bench.run("type_text", text="Ein privater Satz")
    entry = bench.log.latest(1)[0]
    assert entry["outcome"] == "durch Nutzer unterbrochen"
    assert entry["app"] == "Firefox – „Seite“"
    assert entry["cause"] == "OVERRIDE_DETECTED source=test"
    assert "privater" not in json.dumps(entry)


def test_the_first_step_waits_for_the_user_and_later_ones_do_not(bench: Bench):
    for turn, approved in ((1, False), (1, False), (1, True), (2, False)):
        action = bench.prepare("press_keys", keys="f5")
        bench.execute(replace(action, turn_id=turn, approved=approved))
    assert bench.desktop.went_on == [False, True, False, False]


@pytest.fixture
def running(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Names of the programs that are running."""
    names = ["Firefox", "Terminal"]

    def is_running(app: App) -> bool:
        return app.name in names

    monkeypatch.setattr(control, "is_running", is_running)
    monkeypatch.setattr(control, "SWITCH_SECONDS", 0.2)
    monkeypatch.setattr(control, "START_SECONDS", 0.3)
    return names


def chooses(bench: Bench) -> list[str]:
    """Lets the search of the overview bring up programs, and notes them."""
    chosen: list[str] = []

    def choose(name: str, is_new: bool) -> None:
        chosen.append(name)
        bench.desktop.app = next(a.id for a in APPS if a.name == name)
        bench.tools.set_own_focus("window", False)

    bench.desktop.on_choose = choose
    return chosen


def test_after_an_approval_the_program_comes_back_to_the_front(bench: Bench, running: list[str]):
    chosen = chooses(bench)
    action = replace(bench.prepare("press_keys", keys="ctrl+w"), approved=True)
    bench.tools.set_own_focus("window", True)  # where the user has clicked
    bench.execute(action)
    assert chosen == ["Firefox"] and bench.pressed()[-2:] == [0xFFE3, ord("w")]


# The whole chain: to the front, input, check


def test_a_question_in_the_window_of_cgd_does_not_forget_the_program(
    bench: Bench, running: list[str]
):
    bench.desktop.app = ""
    bench.run("switch_to_app", name="Firefox")
    click = bench.prepare("click", number=1)
    bench.desktop.app = "cgd"  # the user has clicked there to permit it
    bench.desktop.on_play = lambda events: setattr(bench.desktop, "app", "")
    assert "Klick auf" in bench.execute(replace(click, approved=True))


def test_a_calculation_starts_the_calculator_and_is_really_entered(
    bench: Bench, running: list[str]
):
    chosen = chooses(bench)
    decision = bench.decide("type_text", text="3+5", app="Rechner", then_press="enter")
    assert decision.outcome == "allow"  # Enter only calculates there

    def calculate(events: list[list[Any]]) -> None:
        if ["key", ord("3"), 1] in events:
            bench.desktop.texts = ["3+5 = 8", "8"]

    bench.desktop.on_play = calculate
    text = bench.run("type_text", text="3+5", app="Rechner", then_press="enter")
    assert chosen == ["Rechner"]
    assert bench.pressed()[-5:] == [0xFF1B, ord("3"), ord("+"), ord("5"), 0xFF0D]  # emptied first
    assert "Prüfe am Bild" in text and "8" in text


def test_a_running_program_is_brought_up_first(bench: Bench, running: list[str]):
    chosen = chooses(bench)
    bench.desktop.app = "cgd"
    running.append("Texteditor")
    bench.knows("Texteditor")
    bench.run("type_text", text="Hallo", app="Texteditor")
    assert chosen == ["Texteditor"] and bench.pressed()[-5:] == [ord(c) for c in "Hallo"]


def test_nothing_is_entered_if_the_program_does_not_come_up(bench: Bench, running: list[str]):
    bench.desktop.app = "org.gnome.Ptyxis"
    bench.knows("Firefox")
    action = bench.prepare("type_text", text="xyz", app="Firefox")
    with pytest.raises(ToolError, match="Firefox ist geöffnet, aber im Vordergrund ist noch Term"):
        bench.execute(action)
    assert ord("z") not in bench.pressed()


def test_a_program_that_does_not_tell_its_window_works_at_the_second_attempt(
    bench: Bench, running: list[str]
):
    bench.desktop.app = ""
    bench.knows("Firefox")
    action = bench.prepare("type_text", text="xyz", app="Firefox")
    with pytest.raises(ToolError, match="verrät aber nicht.*Einschalten") as failed:
        bench.execute(action)
    assert failed.value.code == "FOCUS_UNKNOWN"
    assert ord("z") not in bench.pressed()
    again = bench.prepare("type_text", text="xyz", app="Firefox")
    assert bench.policy.decide(again, Exposure()).outcome == "allow"
    assert "Firefox" in again.title
    bench.execute(replace(again, approved=True))
    assert bench.pressed()[-3:] == [ord(c) for c in "xyz"]


@pytest.mark.parametrize("text", ["a\nb", "2^3", "„Zitat“", "🎉", "x" * 200])
def test_what_keys_cannot_do_is_pasted(bench: Bench, text: str):
    bench.run("type_text", text=text)
    assert bench.desktop.played[0] == ["paste", text, [0xFFE3, ord("v")]]


def test_without_the_clipboard_nothing_is_lost_silently(bench: Bench):
    bench.desktop.has_clipboard = False
    with pytest.raises(ToolError, match="Zwischenablage erlauben"):
        bench.run("type_text", text="2^3")
    assert not bench.desktop.played
    bench.run("type_text", text="a\nb")  # a new line that sends nothing
    assert bench.pressed() == [ord("a"), 0xFFE1, 0xFF0D, ord("b")]


def test_no_effect_is_reported(bench: Bench):
    bench.run("look_at_screen")
    assert "nichts geändert" in bench.run("press_keys", keys="f5")
    bench.desktop.on_play = lambda events: setattr(bench.desktop, "texts", ["Lieber Garten"])
    assert "ist auf dem Bildschirm zu sehen" in bench.run("type_text", text="Lieber Garten")


def test_enter_after_a_text_asks_only_where_it_runs_something(bench: Bench):
    bench.exposure = Exposure(private=True)
    for app, expected in (("Rechner", "allow"), ("Firefox", "allow"), ("Terminal", "ask")):
        decision = bench.decide("type_text", text="3+5", app=app, then_press="enter")
        assert decision.outcome == expected


def test_what_the_user_did_before_the_first_input_is_no_interruption(bench: Bench):
    """After only looking, activity since the last question counted as an interruption."""
    for name, arguments in (("look_at_screen", {}), ("press_keys", {"keys": "f5"})):
        bench.execute(replace(bench.prepare(name, **arguments), turn_id=7))
    assert bench.desktop.went_on == [False]
    bench.tools.user_answered()  # a click on an approval in between
    bench.execute(replace(bench.prepare("press_keys", keys="f5"), turn_id=7))
    assert bench.desktop.went_on == [False, False]


def test_the_failed_step_is_named(bench: Bench):
    bench.desktop.user_is_active = True
    with pytest.raises(Interrupted, match="Schritt „Eingabe in Firefox“: Durch Nutzer"):
        bench.run("type_text", text="Hallo", app="Firefox")


def test_names_come_before_descriptions(monkeypatch: pytest.MonkeyPatch):
    code = app("code", "Visual Studio Code", "TextEditor", "code")
    code = replace(code, names=frozenset({"visual studio code", "text editor"}))
    plain = replace(APPS[1], titles=frozenset({"texteditor", "text editor"}))

    def installed(hidden: str = "") -> Any:
        return iter([code, plain])

    monkeypatch.setattr(desktop, "installed", installed)
    assert desktop.find("Text Editor").name == "Texteditor"


def test_what_is_confidential_is_not_shown_after_an_action(bench: Bench):
    def opened(events: Any) -> None:
        bench.desktop.title = "about:logins"

    bench.desktop.on_play = opened
    text = bench.run("press_keys", keys="f5")
    assert "Neuer Beitrag" not in text and "Zugangsdaten" in text


def test_secrets_on_the_screen_are_blacked_out(bench: Bench):
    bench.desktop.texts = ["Hallo Welt", "Passwort: hunter2xyz", "Bestellung 17"]
    assert "hunter2" not in bench.run("look_at_screen")


# Closing


def test_closing_uses_the_message_of_the_program_itself(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
):
    calls: list[tuple[str, ...]] = []
    running = [True]

    def output(*command: str) -> str:
        calls.append(command)
        if command[0] == "systemctl":
            unit = "app-gnome-org.gnome.TextEditor-12.scope loaded active running x"
            return unit if running[0] else ""
        if "Activate" in command:
            running[0] = False
        return 'as 2 "quit" "new"'

    monkeypatch.setattr(control, "_output", output)
    monkeypatch.setattr(control, "_processes", lambda: set[str]())
    bench.plugins.turn(CONTROL, False)  # not needed for this
    action = bench.prepare("close_app", name="Texteditor")
    decision = bench.policy.decide(action, Exposure())
    assert (decision.outcome, decision.plugin, decision.grantable) == ("ask", "", False)
    assert bench.execute(action) == "Texteditor wurde geschlossen."
    assert not bench.desktop.played
    assert all("--auto-start=no" in c for c in calls if c[0] == "busctl")
    with pytest.raises(ToolError, match="läuft gerade nicht"):
        bench.prepare("close_app", name="Texteditor")


def test_closing_by_keys_only_if_the_right_program_is_in_front(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
):
    def output(*command: str) -> str:
        return ""

    monkeypatch.setattr(control, "_output", output)
    monkeypatch.setattr(control, "_processes", lambda: {"firefox"})
    action = bench.prepare("close_app", name="Firefox")
    assert "läuft aber noch" in bench.execute(action)  # it asks whether to save
    assert bench.pressed() == [0xFFE9, 0xFFC1]
    bench.desktop.played.clear()
    bench.desktop.app = "org.gnome.Ptyxis"
    with pytest.raises(ToolError, match="im Vordergrund ist noch Terminal"):
        bench.execute(action)
    assert 0xFFC1 not in bench.pressed()


def test_programs_that_are_running_belong_to_their_desktop_file():
    names = {
        "app-gnome-org.gnome.Calculator-4711.scope": "org.gnome.Calculator",
        "app-gnome-firefox\\x2dnightly-1.scope": "firefox-nightly",
        "dbus-:1.2-org.gnome.TextEditor@0.service": "org.gnome.TextEditor",
        "user@1000.service": "",
    }
    assert {unit: desktop.application_of(unit) for unit in names} == names


# Secrets and records


def test_credentials_are_found():
    key = "sk-ant-api03-abcdefghijklmnop"
    assert without_keys(f"KEY={key}\nx") == f"KEY={REMOVED}\nx"
    assert without_keys("password = input()") == "password = input()"  # source code stays usable
    assert "hunter2" not in without_secrets("Passwort: hunter2")
    assert "3704" not in without_secrets("IBAN DE89 3704 0044 0532 0130 00")
    assert "4111" not in without_secrets("Karte 4111 1111 1111 1111")
    assert is_secret_text(key) and not is_secret_text("Einkaufsliste: Milch, Brot")


def test_records_are_private_and_limited(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(action_log, "MAX_BYTES", 500)
    log = ActionLog(tmp_path / "actions.jsonl")
    for number in range(20):
        log.add(f"Klick {number}", "Firefox", "erledigt")
    assert log.latest(1)[0]["action"] == "Klick 19"
    assert (tmp_path / "actions.jsonl").stat().st_size < 800
    assert stat.S_IMODE((tmp_path / "actions.jsonl").stat().st_mode) == 0o600


def test_a_control_action_cannot_be_combined_with_something_else(bench: Bench):
    action = Action(
        ToolCall("x", {}), Risk.READ, "", command="ls", control=Control("look", "Firefox")
    )
    assert bench.policy.decide(action, Exposure()).outcome == "deny"


def test_a_new_calculation_does_not_continue_the_old_one(bench: Bench):
    bench.desktop.app = "org.gnome.Calculator"
    bench.run("type_text", text="12*11", app="Rechner")
    assert bench.pressed()[0] == 0xFF1B
    bench.desktop.played.clear()
    bench.run("type_text", text="*2", app="Rechner")
    assert bench.pressed() == [ord("*"), ord("2")]
    bench.desktop.app = "firefox"
    bench.desktop.played.clear()
    bench.run("type_text", text="12", app="Firefox")
    assert bench.pressed() == [ord("1"), ord("2")]


def test_inputs_without_any_effect_come_to_an_end(bench: Bench):
    bench.run("look_at_screen")
    for keys in ("down", "up", "tab")[: control.FUTILE_AT_MOST]:
        assert "NO_STATE_CHANGE" in bench.run("press_keys", keys=keys)
    bench.desktop.played.clear()
    with pytest.raises(ToolError, match="Nimm jetzt die Maus"):
        bench.run("press_keys", keys="left")
    assert not bench.desktop.played
    for number in (1, 2, 1):  # the mouse has not been tried yet
        assert "NO_STATE_CHANGE" in bench.run("click", number=number, goal=f"Versuch {number}")
    bench.desktop.played.clear()
    with pytest.raises(ToolError, match="Weder Maus noch Tastatur"):
        bench.run("click", number=2)
    assert not bench.desktop.played
    bench.execute(replace(bench.prepare("click", number=1), turn_id=99))  # the next request


def test_only_editors_that_can_contain_a_terminal_ask(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
):
    apps = [*APPS, app("code", "VS Code", "TextEditor", "code")]

    def installed(hidden: str = "") -> Any:
        return iter(apps)

    monkeypatch.setattr(desktop, "installed", installed)
    bench.knows("Texteditor", "VS Code")
    assert bench.decide("type_text", text="Hallo", app="Texteditor").outcome == "allow"
    assert bench.decide("type_text", text="Hallo", app="VS Code").outcome == "allow"
    assert bench.decide("type_text", text="rm -r x", app="Texteditor").outcome == "allow"
    assert bench.decide("type_text", text="rm -r x", app="VS Code").outcome == "ask"


def test_a_program_that_does_not_tell_is_brought_up_only_once(bench: Bench, running: list[str]):
    """Each time, the overview opens, which looked like an input of the user before."""
    bench.desktop.app = ""
    bench.knows("Firefox")
    with pytest.raises(ToolError):
        bench.run("type_text", text="a", app="Firefox")
    bench.desktop.played.clear()
    bench.desktop.is_touched = False  # the user has answered by voice
    action = bench.prepare("type_text", text="xyz", app="Firefox")
    assert action.control and action.control.assumed == "Firefox"
    bench.execute(replace(action, approved=True))
    assert bench.pressed() == [ord(c) for c in "xyz"]
    bench.desktop.is_touched = True  # with a click in the window of CGD
    bench.run("type_text", text="b", app="Firefox")
    assert ["overview", True] in bench.desktop.played


def test_a_program_that_was_brought_up_works_without_questions(bench: Bench, running: list[str]):
    bench.desktop.app = ""
    bench.knows("Firefox")
    with pytest.raises(ToolError):
        bench.run("press_keys", keys="ctrl+l", app="Firefox")
    bench.exposure = Exposure(private=True, web=True)
    text = {"text": "wetter", "app": "Firefox", "then_press": "enter"}
    assert bench.decide("type_text", **text).outcome == "allow"
    assert bench.decide("press_keys", keys="alt+f4", app="Firefox").outcome == "allow"
