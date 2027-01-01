"""Opening programs: what is open is used again, everything else starts through the search."""

import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from PIL import Image, ImageDraw, ImageFont

from cgd.domain.errors import Interrupted, ToolError
from cgd.domain.models import Action, Exposure, Origin, ToolCall, ToolOutput
from cgd.policy.engine import AssistantPolicy
from cgd.policy.files import FileScope
from cgd.policy.plugins import CONTROL, Plugins
from cgd.tools import control, desktop
from cgd.tools.action_log import ActionLog
from cgd.tools.control import ControlTools
from cgd.tools.desktop import App, DesktopTools
from cgd.tools.fake_desktop import FakeDesktop
from cgd.tools.registry import ToolRegistry


def app(file: str, name: str, kind: str) -> App:
    names = frozenset({name.lower()})
    return App(Path(f"/a/{file}.desktop"), name, names, frozenset({kind}), file, names)


APPS = [
    app("firefox", "Firefox Nightly", "WebBrowser"),
    app("org.gnome.TextEditor", "Texteditor", "TextEditor"),
    app("org.gnome.Calculator", "Rechner", "Calculator"),
    app("org.keepassxc.KeePassXC", "KeePassXC", "Utility"),
]
CTRL, ENTER = 0xFFE3, 0xFF0D


class Desk:
    """The real chain of tools, on a desktop that only pretends."""

    def __init__(self, root: Path):
        self.desktop = FakeDesktop(["Startseite"], "org.gnome.TextEditor", "notiz.txt")
        self.plugins = Plugins(root / "plugins.json")
        self.plugins.turn(CONTROL, True)
        self.log = ActionLog(root / "actions.jsonl")
        self.control = ControlTools(self.desktop, self.plugins, self.log, 3)
        scope = FileScope([], root, root / "data")
        self.policy = AssistantPolicy(scope, self.plugins)
        none = cast(Any, None)
        self.tools = ToolRegistry(
            none, none, none, DesktopTools(scope), none, none, self.control, none, none
        )  # fmt: skip
        self.running = ["Texteditor"]
        self.launched: list[tuple[str, ...]] = []
        self.chosen: list[tuple[str, bool]] = []
        self.desktop.on_choose = self.choose
        self.is_silent = False  # programs do not tell that they are in front

    def choose(self, name: str, is_new: bool) -> None:
        self.chosen.append((name, is_new))
        self.running.append(name)
        self.desktop.app = "" if self.is_silent else next(a.id for a in APPS if a.name == name)

    def prepare(self, tool: str, /, **arguments: Any) -> Action:
        action = self.tools.prepare(ToolCall(tool, arguments))
        assert self.policy.decide(action, Exposure()).outcome == "allow"
        return replace(action, turn_id=1)

    def execute(self, action: Action, cancelled: Callable[[], bool] = lambda: False) -> ToolOutput:
        return self.tools.execute(action, lambda _: None, cancelled)

    def run(self, tool: str, /, **arguments: Any) -> str:
        return self.execute(self.prepare(tool, **arguments)).text

    def pressed(self) -> list[int]:
        return [e[1] for e in self.desktop.played if e[0] == "key" and e[2] == 1 and e[1] > 0xFF]

    def shortcut(self) -> str:
        codes = [e[1] for e in self.desktop.played if e[0] == "key" and e[2] == 1]
        return "+".join("ctrl" if code == CTRL else chr(code) for code in codes[-2:])


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Desk:
    desk = Desk(tmp_path)

    def installed(hidden: str = "") -> Any:
        return iter(APPS)

    def launch(*arguments: str) -> None:
        desk.launched.append(arguments)
        if arguments[0] == "launch":
            started = next(a for a in APPS if str(a.file) == arguments[1])
            desk.running.append(started.name)
            desk.desktop.app = started.id

    def runs(app: App) -> bool:
        return app.name in desk.running

    monkeypatch.setattr(desktop, "installed", installed)
    monkeypatch.setattr(control, "installed", installed)
    monkeypatch.setattr(desktop, "_gio", launch)
    monkeypatch.setattr(desktop, "_default_browser", lambda: "firefox")
    monkeypatch.setattr(control, "is_running", runs)
    for name in ("SETTLE_SECONDS", "REACT_SECONDS", "HOVER_SECONDS", "SEARCH_SECONDS"):
        monkeypatch.setattr(control, name, 0)
    monkeypatch.setattr(control, "SWITCH_SECONDS", 0.2)
    monkeypatch.setattr(control, "ROTATE_SECONDS", 0.02)
    monkeypatch.setattr(control, "START_SECONDS", 0.2)
    return desk


# Without the extension, the search of GNOME finds what is open


def test_what_is_not_open_starts_through_the_search(desk: Desk):
    text = desk.run("open_app", name="Rechner")
    assert "war nicht offen, wurde gestartet und ist jetzt im Vordergrund" in text
    assert desk.chosen == [("Rechner", False)] and not desk.launched
    assert desk.desktop.searched is None, "the overview is closed"
    entry = desk.log.latest(1)[0]
    assert (entry["action"], entry["outcome"]) == ("Programm öffnen: Rechner", "erledigt")


def test_what_is_open_is_not_started_again(desk: Desk):
    desk.running.append("Firefox Nightly")
    text = desk.run("open_app", name="Firefox Nightly")
    assert "war schon offen und ist jetzt im Vordergrund" in text
    assert desk.chosen == [("Firefox Nightly", False)] and not desk.launched
    desk.run("open_app", name="Firefox Nightly")
    assert len(desk.chosen) == 1, "it is already in front"


def test_only_text_is_returned_and_nothing_of_the_screen(desk: Desk):
    output = desk.execute(desk.prepare("open_app", name="Rechner"))
    assert output.origin is Origin.NONE and not output.images
    assert "Startseite" not in output.text


def test_a_new_tab_in_the_window_that_is_open(desk: Desk):
    desk.running.append("Firefox Nightly")

    def react(events: list[list[Any]]) -> None:
        if events[0][0] == "key":
            desk.desktop.texts, desk.desktop.title = ["Neuer Tab"], "Neuer Tab"

    desk.desktop.on_play = react
    text = desk.run("open_app", name="Firefox Nightly", new="tab")
    assert "Ein neuer Tab ist offen" in text and desk.shortcut() == "ctrl+t"
    assert desk.chosen == [("Firefox Nightly", False)]


def test_a_new_tab_that_does_not_appear_is_no_success(desk: Desk):
    desk.running.append("Firefox Nightly")
    output = desk.execute(desk.prepare("open_app", name="Firefox Nightly", new="tab"))
    assert output.is_failed and output.code == "NO_STATE_CHANGE"
    assert desk.log.latest(1)[0]["outcome"] == "ohne Wirkung"


def test_a_program_that_was_not_open_needs_no_new_tab(desk: Desk):
    text = desk.run("open_app", name="Firefox Nightly", new="tab")
    assert "wurde gestartet" in text and CTRL not in desk.pressed()


def test_a_new_window_only_on_request(desk: Desk):
    desk.running.append("Firefox Nightly")
    text = desk.run("open_app", name="Firefox Nightly", new="window")
    assert desk.chosen == [("Firefox Nightly", True)]
    assert "um ein neues Fenster gebeten" in text and "verrät GNOME nicht" in text


def test_a_program_that_does_not_tell_is_reported_as_such(desk: Desk):
    desk.is_silent = True
    text = desk.run("open_app", name="Firefox Nightly")
    assert "verrät aber nicht, ob es wirklich vorn ist" in text


def test_a_program_that_stays_behind_is_reported(desk: Desk):
    desk.running.append("Firefox Nightly")
    desk.desktop.on_choose = lambda name, is_new: None
    with pytest.raises(ToolError, match="im Vordergrund ist noch Texteditor") as failed:
        desk.run("open_app", name="Firefox Nightly")
    assert failed.value.code == "FOCUS_FAILED"


# The software center

STORE = app("org.gnome.Software", "Software", "PackageManager")


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys.modules[__name__], "APPS", [*APPS, STORE])


def test_the_name_of_the_desktop_is_searched_and_not_the_german_one(desk: Desk):
    desk.running.append("Rechner")
    desk.desktop.names["org.gnome.Calculator"] = "Calculator"

    def choose(name: str, is_new: bool) -> None:
        desk.chosen.append((name, is_new))
        desk.desktop.app = "org.gnome.Calculator"

    desk.desktop.on_choose = choose
    assert "war schon offen und ist jetzt im Vordergrund" in desk.run("open_app", name="Rechner")
    assert desk.chosen == [("Calculator", False)] and not desk.launched


def test_what_the_search_does_not_know_never_opens_the_overview(desk: Desk):
    desk.desktop.names["org.gnome.Calculator"] = desk.desktop.names["firefox"] = ""
    text = desk.run("open_app", name="Rechner")
    assert "wurde gestartet" in text and [c[0] for c in desk.launched] == ["launch"]
    desk.running.append("Firefox Nightly")
    with pytest.raises(ToolError, match="Neu gestartet wurde nichts") as failed:
        desk.run("open_app", name="Firefox Nightly")
    assert failed.value.code == "SEARCH_NO_MATCH"
    assert "Wayland zu" not in str(failed.value) and "Fensterwechsel mit Alt+Tab" in str(
        failed.value
    )
    assert len(desk.launched) == 1 and ["overview", True] not in desk.desktop.played


@pytest.mark.parametrize("is_first", [True, False])
def test_a_suggestion_of_the_store_is_never_chosen(desk: Desk, store: None, is_first: bool):
    desk.running.append("Firefox Nightly")
    desk.desktop.is_first = is_first
    desk.desktop.results = ["Software", "Firefox Nightly"]
    with pytest.raises(ToolError) as failed:
        desk.run("open_app", name="Firefox Nightly")
    assert failed.value.code == "SEARCH_NO_MATCH"
    assert not desk.chosen and not desk.launched and desk.desktop.searched is None


def test_an_unreadable_overview_is_only_trusted_if_nothing_else_can_be_first(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
):
    blank = Image.new("RGB", (900, 500), "white")
    monkeypatch.setattr(control, "decode", lambda _: blank)  # pyright: ignore
    find = desk.control._find_result  # pyright: ignore[reportPrivateUsage]
    assert find(APPS[0], "Firefox", "Firefox", True) is None
    with pytest.raises(ToolError, match="zeigt Firefox Nightly nicht an"):
        find(APPS[0], "Firefox", "Firefox", False)


def test_the_store_opens_only_on_request(desk: Desk, store: None):
    calls: list[tuple[str, dict[str, Any]]] = [
        ("open_app", {"name": "Software"}),
        ("open_app", {"name": "Software-Center"}),
        ("switch_to_app", {"name": "Software"}),
        ("look_at_screen", {"app": "Software"}),
        ("type_text", {"app": "Software", "text": "Firefox"}),
    ]
    for is_on in (True, False):
        desk.plugins.turn(CONTROL, is_on)
        for tool, arguments in calls if is_on else calls[:2]:
            action = desk.tools.prepare(ToolCall(tool, arguments))
            assert action.is_store, tool
            asked = desk.policy.decide(action, Exposure(questions=("Öffne den Texteditor",)))
            assert asked.outcome == "deny" and "STORE_BLOCKED" in asked.reason
            asked = desk.policy.decide(action, Exposure(questions=("Installiere GIMP",)))
            assert "STORE_BLOCKED" not in asked.reason
    assert not desk.tools.prepare(ToolCall("open_app", {"name": "Rechner"})).is_store


# With the extension, if GNOME does not obey


def disobedient(desk: Desk, **more: Any) -> int:
    number = desk.desktop.add("firefox", "Wetter", workspace=2)
    desk.desktop.add("org.gnome.TextEditor", "notiz.txt")
    next(w for w in desk.desktop.windows_open or [] if w["id"] == number).update(more)
    desk.desktop.disobeys = True
    return number


def test_the_search_is_the_second_way(desk: Desk):
    number = disobedient(desk)
    desk.desktop.on_choose = lambda name, is_new: desk.desktop.front(number)
    text = desk.run("open_app", name="Firefox Nightly", new="current")
    assert "war schon offen und ist jetzt im Vordergrund" in text and not desk.launched


@pytest.mark.parametrize(
    ("more", "code"),
    [({}, "FOCUS_FAILED"), ({"is_minimized": True, "is_shown": False}, "WINDOW_MINIMIZED")],
)
def test_a_window_that_stays_behind_has_a_code(desk: Desk, more: dict[str, Any], code: str):
    disobedient(desk, **more)
    desk.desktop.on_choose = lambda name, is_new: None
    for tool in ("open_app", "switch_to_app"):
        with pytest.raises(ToolError, match="neu gestartet wurde") as failed:
            desk.run(tool, name="Firefox Nightly", **({"new": "current"} if "open" in tool else {}))
        assert failed.value.code == code
    assert not desk.launched and desk.log.latest(1)[0]["outcome"] == "fehlgeschlagen"


def test_with_several_windows_the_search_does_not_guess(desk: Desk):
    disobedient(desk)
    desk.desktop.add("firefox", "Mail")
    desk.desktop.add("org.gnome.TextEditor", "liste.txt")
    with pytest.raises(ToolError) as failed:
        desk.run("open_app", name="Firefox Nightly", new="current")
    assert failed.value.code == "FOCUS_FAILED"
    assert ["overview", True] not in desk.desktop.played


def switcher(desk: Desk, *order: int) -> list[int]:
    """Alt+Tab as GNOME does it: the window that was used last comes first."""
    recent, visited = list(order), list[int]()

    def react(events: list[list[Any]]) -> None:
        if steps := events.count(["key", 0xFF09, 1]):
            recent.insert(0, recent.pop(steps % len(recent)))
            desk.desktop.front(recent[0])
            visited.append(recent[0])

    desk.desktop.on_play = react
    return visited


def test_the_switcher_is_the_third_way(desk: Desk):
    wanted = disobedient(desk)
    other = desk.desktop.add("firefox", "Mail")
    front = desk.desktop.add("org.gnome.TextEditor", "liste.txt")
    visited = switcher(desk, front, other, wanted)
    desk.run("focus_window", window=desk.control._number(  # pyright: ignore
        next(w for w in desk.control._inventory().windows if w.id == wanted)  # pyright: ignore
    ))  # fmt: skip
    assert visited == [other, wanted] and not desk.launched


def test_the_switcher_comes_back_and_has_a_limit(desk: Desk):
    disobedient(desk)
    desk.desktop.on_choose = lambda name, is_new: None
    others = [desk.desktop.add("org.gnome.Calculator", f"{n}") for n in range(6)]
    front = desk.desktop.add("org.gnome.TextEditor", "liste.txt")
    visited = switcher(desk, front, *others)
    for tries in (1, 2, 2):
        with pytest.raises(ToolError, match="Fensterwechsel mit|neu gestartet wurde"):
            desk.run("switch_to_app", name="Firefox Nightly")
        assert desk.desktop.focus()["title"] == "liste.txt", "as before"
        assert len(visited) == tries * 2 * 5, "two shortcuts, four windows and back"


def test_a_running_program_is_asked_to_show_its_window(desk: Desk, monkeypatch: pytest.MonkeyPatch):
    single = replace(APPS[0], is_single=True)
    monkeypatch.setattr(sys.modules[__name__], "APPS", [single, *APPS[1:]])
    desk.running.append("Firefox Nightly")
    desk.desktop.names["firefox"] = ""
    desk.run("open_app", name="Firefox Nightly", new="current")
    assert desk.launched == [("launch", str(single.file))], "which has one window only"
    shows: list[str] = []

    def show(app: App) -> None:
        shows.append(app.id)
        desk.desktop.app = app.id

    monkeypatch.setattr(control, "_bus", lambda *_: "quit")  # pyright: ignore
    monkeypatch.setattr(control, "_show", show)
    desk.running.append("Rechner")
    desk.desktop.names["org.gnome.Calculator"] = ""
    desk.run("open_app", name="Rechner")
    assert shows == ["org.gnome.Calculator"] and len(desk.launched) == 1


def test_a_silent_program_without_any_change_is_reported(desk: Desk):
    desk.is_silent = True
    desk.desktop.app = ""
    desk.running.append("Firefox Nightly")
    text = desk.run("open_app", name="Firefox Nightly", new="current")
    assert "fast nichts geändert" in text


# What the search shows


def test_another_result_than_the_first_is_clicked(desk: Desk):
    desk.running.append("Firefox Nightly")
    desk.desktop.results = ["Firefox", "Firefox Nightly"]
    desk.run("open_app", name="Firefox Nightly")
    assert desk.chosen == [("Firefox Nightly", False)] and ENTER not in desk.pressed()


@pytest.mark.parametrize(
    ("results", "code"),
    [
        (["Rechner"], "SEARCH_NO_MATCH"),
        (["Firefox Nightly", "Firefox Nightly"], "SEARCH_AMBIGUOUS"),
    ],
)
def test_nothing_is_chosen_unless_it_is_clear(desk: Desk, results: list[str], code: str):
    desk.running.append("Firefox Nightly")
    desk.desktop.results = results
    for expected in (code, code, "SEARCH_LIMIT"):
        with pytest.raises(ToolError) as failed:
            desk.run("open_app", name="Firefox Nightly")
        assert failed.value.code == expected
        assert desk.desktop.searched is None, "the overview is closed again"
    assert not desk.chosen and not desk.launched
    assert desk.desktop.played.count(["overview", True]) == 2
    # The next question of the user begins anew.
    desk.desktop.results = None
    desk.execute(replace(desk.prepare("open_app", name="Firefox Nightly"), turn_id=2))
    assert desk.chosen


def test_what_the_search_does_not_find_is_started_directly(desk: Desk):
    desk.desktop.results = ["Kalender"]
    text = desk.run("open_app", name="Rechner")
    assert desk.launched == [("launch", "/a/org.gnome.Calculator.desktop")]
    assert "wurde gestartet und ist jetzt im Vordergrund" in text and not desk.chosen


def test_switching_back_and_forth_is_no_loop(desk: Desk):
    desk.running.append("Firefox Nightly")
    for _ in range(4):
        desk.run("open_app", name="Firefox Nightly")
        desk.run("open_app", name="Texteditor")
    assert len(desk.chosen) == 8


def test_stopping_closes_the_overview_and_starts_nothing(desk: Desk):
    is_stopped = False

    def stop(events: list[list[Any]]) -> None:
        nonlocal is_stopped
        if events[0] == ["overview", "stays"]:
            is_stopped = True
            raise ToolError("Abgebrochen.")

    desk.desktop.on_play = stop
    with pytest.raises(ToolError, match="Abgebrochen"):
        desk.execute(desk.prepare("open_app", name="Rechner"), lambda: is_stopped)
    assert desk.desktop.searched is None and not desk.launched and not desk.chosen


def test_the_user_takes_over_in_the_overview(desk: Desk):
    def interrupt(events: list[list[Any]]) -> None:
        if events[0] == ["overview", "stays"]:
            raise Interrupted("Durch Nutzer unterbrochen", "OVERRIDE_DETECTED", "source=test")

    desk.desktop.on_play = interrupt
    with pytest.raises(Interrupted):
        desk.run("open_app", name="Rechner")
    assert ["overview", "close"] not in desk.desktop.played, "nothing is pressed any more"
    assert not desk.launched and not desk.chosen
    assert desk.log.latest(1)[0]["outcome"] == "durch Nutzer unterbrochen"
    # Afterwards, a page still opens, but without mouse and keyboard.
    count = len(desk.desktop.played)
    desk.running.append("Firefox Nightly")
    desk.run("open_url", url="https://a.example")
    assert len(desk.desktop.played) == count


# With the extension


def test_a_known_window_needs_no_search(desk: Desk):
    desk.desktop.add("firefox", "Wetter", workspace=2)
    desk.desktop.add("org.gnome.TextEditor", "notiz.txt")
    text = desk.run("open_app", name="Firefox Nightly", new="current")
    assert "war schon offen und ist jetzt im Vordergrund" in text
    assert desk.desktop.focus()["title"] == "Wetter" and not desk.desktop.played


def test_with_the_extension_a_new_window_is_verified(desk: Desk):
    desk.desktop.add("firefox", "Wetter")
    desk.desktop.on_choose = lambda name, is_new: None
    with pytest.raises(ToolError, match="kein neues Fenster") as failed:
        desk.run("open_app", name="Firefox Nightly", new="window")
    assert failed.value.code == "NO_STATE_CHANGE"
    desk.desktop.on_choose = lambda name, is_new: setattr(
        desk, "n", desk.desktop.add("firefox", "Neu")
    )
    text = desk.run("open_app", name="Firefox Nightly", new="window")
    assert "neues Fenster" in text and "verrät GNOME nicht" not in text


# Web pages


def test_a_page_opens_in_the_browser_that_is_open(desk: Desk):
    desk.running.append("Firefox Nightly")
    text = desk.run("open_url", url="https://a.example")
    assert desk.launched == [("open", "https://a.example")]
    assert "war schon offen" in text and "neuen Tab" in text
    assert desk.chosen == [("Firefox Nightly", False)]
    assert desk.log.latest(1)[0]["action"] == "Wechseln zu: Firefox Nightly"


def test_a_page_starts_the_browser_only_once(desk: Desk):
    desk.run("open_url", url="https://a.example")
    assert desk.launched == [("open", "https://a.example")] and not desk.chosen


def test_a_page_that_stays_behind_is_open_nevertheless(desk: Desk):
    desk.running.append("Firefox Nightly")
    desk.desktop.on_choose = lambda name, is_new: None
    text = desk.run("open_url", url="https://a.example")
    assert text.startswith("https://a.example wurde im Browser geöffnet")
    assert "Nach vorn holen ging nicht" in text


# Web applications, for what is not installed


def loads(desk: Desk, title: str) -> None:
    """The browser takes the page as a new tab, in the window that was used last."""

    def launch(*arguments: str) -> None:
        desk.launched.append(arguments)
        windows = desk.desktop.windows_open or []
        if found := next((w for w in windows if w["app"] == "firefox"), None):
            found["title"] = title
        else:
            desk.desktop.add("firefox", title)

    desktop._gio = launch  # pyright: ignore  # undone by the fixture


def test_what_is_not_installed_opens_in_the_browser_that_is_open(desk: Desk):
    desk.desktop.add("firefox", "Wetter")
    desk.desktop.add("org.gnome.TextEditor", "notiz.txt")
    loads(desk, "Notion – Dein Arbeitsbereich — Firefox Nightly")
    text = desk.run("open_app", name="Notion")
    assert desk.launched == [("open", "https://www.notion.so")]
    assert "nicht installiert" in text and "neuen Tab" in text
    assert "geladen und im Vordergrund" in text
    assert desk.desktop.focus()["app"] == "firefox"
    entry = desk.log.latest(1)[0]
    assert entry["action"].startswith("Web-App öffnen: Notion") and entry["outcome"] == "erledigt"


def test_a_browser_that_is_not_open_is_started(desk: Desk):
    desk.desktop.add("org.gnome.TextEditor", "notiz.txt")
    loads(desk, "Spotify – Web Player — Firefox Nightly")
    text = desk.run("open_app", name="Spotify")
    assert "der nicht offen war" in text and "geladen" in text
    assert len(desk.launched) == 1


def test_another_browser_that_is_open_is_used(desk: Desk, monkeypatch: pytest.MonkeyPatch):
    brave = app("com.brave.Browser", "Brave", "WebBrowser")
    monkeypatch.setattr(sys.modules[__name__], "APPS", [*APPS, brave])
    desk.desktop.add("com.brave.Browser", "Wetter")
    monkeypatch.setattr(control, "LOAD_SECONDS", 0)
    desk.run("open_app", name="Figma")
    assert desk.launched == [("launch", str(brave.file), "https://www.figma.com")]


def test_a_tab_that_shows_it_is_used_again(desk: Desk):
    desk.desktop.add("firefox", "Posteingang (3) - ich@gmail.com - Gmail — Firefox Nightly")
    desk.desktop.add("firefox", "Wetter — Firefox Nightly")
    text = desk.run("open_app", name="Google Mail")
    assert "schon offen" in text and not desk.launched
    assert "Gmail" in desk.desktop.focus()["title"]
    desk.desktop.disobeys = True
    desk.desktop.add("firefox", "Wetter — Firefox Nightly")
    output = desk.execute(desk.prepare("open_app", name="Gmail"))
    assert output.is_failed and output.code == "FOCUS_FAILED" and not desk.launched


def test_the_old_tab_is_not_taken_for_the_new_page(desk: Desk, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(control, "LOAD_SECONDS", 0)
    desk.desktop.add("firefox", "Anmelden — Firefox Nightly")
    for title in ("Anmelden — Firefox Nightly", "www.notion.so — Firefox Nightly", "Wetter"):
        loads(desk, title)
        output = desk.execute(desk.prepare("open_app", name="Notion"))
        assert output.code == "UNCONFIRMED" and "nicht bestätigt" in output.text, title
        assert "Wetter" not in output.text, "titles are written by strangers"


@pytest.mark.parametrize(
    ("title", "code", "says"),
    [
        ("Anmelden – Google Konten — Firefox Nightly", "", "meldet sich selbst an"),
        ("Problem loading page — Firefox Nightly", "PAGE_NOT_LOADED", "Fehlerseite"),
    ],
)
def test_a_login_and_an_error_are_told(desk: Desk, title: str, code: str, says: str):
    desk.desktop.add("firefox", "Wetter")
    loads(desk, title)
    output = desk.execute(desk.prepare("open_app", name="Google Kalender"))
    assert output.code == code and says in output.text and output.is_failed == bool(code)


def test_what_is_installed_comes_before_the_web(desk: Desk, monkeypatch: pytest.MonkeyPatch):
    spotify = app("com.spotify.Client", "Spotify", "Audio")
    monkeypatch.setattr(sys.modules[__name__], "APPS", [*APPS, spotify])
    assert desk.prepare("open_app", name="Spotify").control
    assert desk.prepare("open_app", name="Rechner").control
    assert desk.prepare("open_app", name="X").url == "https://x.com", "not the text editor"


def test_an_unknown_name_leads_to_a_search_and_never_to_the_store(desk: Desk, store: None):
    with pytest.raises(ToolError, match="web_search") as failed:
        desk.prepare("open_app", name="Habitica")
    assert failed.value.code == "NOT_INSTALLED"
    with pytest.raises(ToolError) as failed:
        desk.prepare("open_app", name="Bitwarden")
    assert "web_search" not in str(failed.value), "vaults are not looked for on the internet"
    with pytest.raises(ToolError, match="open_app holt sie"):
        desk.prepare("switch_to_app", name="Notion")


def test_a_page_with_the_name_of_its_service_is_checked_too(desk: Desk):
    desk.desktop.add("firefox", "Wetter")
    loads(desk, "Habitica | Dashboard — Firefox Nightly")
    text = desk.run("open_url", url="https://habitica.com", service="Habitica")
    assert "geladen" in text and "nicht installiert" not in text


def test_the_user_and_the_switches_come_first(desk: Desk):
    desk.desktop.add("firefox", "Wetter")
    action = desk.prepare("open_app", name="Notion")
    with pytest.raises(ToolError, match="Abgebrochen"):
        desk.execute(action, lambda: True)
    assert not desk.launched
    desk.desktop.add("org.gnome.TextEditor", "notiz.txt")
    desk.desktop.user_is_active = True
    with pytest.raises(Interrupted):
        desk.execute(action)
    desk.plugins.turn("browser", False)
    assert desk.policy.decide(action, Exposure()).plugin == "browser"


def test_without_mouse_and_keyboard_a_web_application_is_not_confirmed(desk: Desk):
    desk.plugins.turn(CONTROL, False)
    output = desk.execute(desk.prepare("open_app", name="Notion"))
    assert desk.launched == [("open", "https://www.notion.so")]
    assert output.code == "UNCONFIRMED" and not desk.desktop.is_started


def test_known_addresses_need_no_question(desk: Desk):
    action = desk.prepare("open_app", name="Google Docs")
    exposed = Exposure(web=True, private=True, sensitive=True)
    assert desk.policy.decide(action, exposed).outcome == "allow"
    other = replace(action, url="https://docs.google.com/document?d=geheim")
    assert desk.policy.decide(other, exposed).outcome == "ask"


# Limits


def test_without_mouse_and_keyboard_programs_only_start(desk: Desk):
    desk.plugins.turn(CONTROL, False)
    desk.run("open_app", name="Rechner")
    desk.running.append("Firefox Nightly")
    desk.run("open_url", url="https://a.example")
    assert [call[0] for call in desk.launched] == ["launch", "open"]
    assert not desk.desktop.played and not desk.desktop.is_started


def test_a_password_safe_is_started_but_never_operated(desk: Desk):
    desk.run("open_app", name="KeePassXC")
    assert desk.launched and not desk.desktop.played


def test_without_the_permission_of_gnome_the_program_still_starts(desk: Desk):
    def refused(*_: Any, **__: Any) -> bool:
        raise ToolError("GNOME hat das abgelehnt.", "PORTAL_DENIED")

    desk.desktop.start = refused
    text = desk.run("open_app", name="Rechner")
    assert desk.launched and "Bedienen lässt es sich nicht" in text
    desk.running.append("Firefox Nightly")
    with pytest.raises(ToolError, match="abgelehnt"):
        desk.run("open_app", name="Firefox Nightly")
    assert len(desk.launched) == 1, "an open program gets no second window"


# Reading the real overview, which is dark and large


@pytest.mark.parametrize("name", ["Firefox Nightly", "Texteditor", "Rechner"])
@pytest.mark.parametrize("size", [(3840, 2160), (1920, 1080)])
def test_results_are_read_from_a_dark_overview(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, name: str, size: tuple[int, int]
):
    width, height = size
    font = ImageFont.load_default(height // 90)
    image = Image.new("RGB", size, "#282828")
    painter = ImageDraw.Draw(image)

    def label(x: float, y: float, text: str) -> None:
        painter.text((int(x * width), int(y * height)), text, "#f0f0f0", font, anchor="mm")

    label(0.5, 0.065, name)
    label(0.44, 0.22, "Dateien")
    label(0.56, 0.22, name)
    label(0.5, 0.45, f"{name}.txt")
    monkeypatch.setattr(control, "decode", lambda _: image)  # pyright: ignore
    wanted = next(a for a in APPS if a.name == name)
    place = desk.control._find_result(wanted, name, name, False)  # pyright: ignore[reportPrivateUsage]
    assert place and abs(place[0] - 0.56) < 0.01 and abs(place[1] - 0.22) < 0.01
