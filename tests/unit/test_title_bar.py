"""Buttons in the title bar, windows that are clicked to the front, and closing without loss."""

import io
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageDraw

from cgd.domain.errors import Interrupted, ToolError
from cgd.domain.models import Action, Decision, Exposure, ToolCall, ToolOutput
from cgd.domain.unsaved import loses, orders_discarding, question_in
from cgd.policy.engine import AssistantPolicy
from cgd.policy.files import FileScope
from cgd.policy.plugins import CONTROL, Plugins
from cgd.tools import control, desktop
from cgd.tools.action_log import ActionLog
from cgd.tools.control import CLOSINGS, KEYS, ControlTools
from cgd.tools.desktop import App
from cgd.tools.fake_desktop import FakeDesktop
from cgd.tools.registry import TOOLS
from cgd.tools.title_bar import find_button, free_spot

APPS = [
    App(Path(f"/a/{n}.desktop"), n.title(), frozenset({n}), frozenset({k}), n, frozenset({n}))
    for n, k in {"firefox": "WebBrowser", "editor": "Utility", "keepassxc": "Utility"}.items()
]
WHOLE, AREA, LEFT, RIGHT = (
    [0, 0, 900, 500],
    [0, 20, 900, 480],
    [0, 50, 500, 400],
    [300, 50, 580, 400],
)
PLACES = {"close": 24, "maximize": 61, "minimize": 98}  # from the right edge
QUESTION = ["Änderungen speichern?", "Abbrechen", "Verwerfen", "Speichern"]


def symbol(painter: ImageDraw.ImageDraw, name: str, x: int, y: int) -> None:
    if name == "close":
        painter.line((x - 5, y - 5, x + 5, y + 5), "black", 2)
        painter.line((x - 5, y + 5, x + 5, y - 5), "black", 2)
    elif name == "maximize":
        painter.rectangle((x - 5, y - 5, x + 5, y + 5), outline="black", width=2)
    else:
        painter.rectangle((x - 5, y + 3, x + 5, y + 4), "black")


class Framed(FakeDesktop):
    """Draws windows with title bars, and its buttons work."""

    buttons = tuple(PLACES)
    lifts = True  # a click brings a window to the front
    clicked: list[str]
    asks: list[str] | None = None  # shown instead of closing

    def frame(self) -> bytes:
        image = Image.new("RGB", (900, 500), "grey")
        painter = ImageDraw.Draw(image)
        for window in sorted(self.windows_open or [], key=lambda w: w["layer"]):
            if window["is_shown"]:
                x, y, w, h = window["box"]
                painter.rectangle((x, y, x + w - 1, y + h - 1), "white")
                painter.rectangle((x, y, x + w - 1, y + 46), "gainsboro")
                for name in self.buttons:
                    symbol(painter, name, x + w - PLACES[name], y + 23)
        if self.texts:
            shown = Image.open(io.BytesIO(super().frame()))
            image.paste(shown.crop((0, 100, 400, 500)), (0, 100))
        data = io.BytesIO()
        image.save(data, "PNG")
        return data.getvalue()

    def play(self, events: list[list[Any]], cancelled: Any, *, quiet: float, goes_on: bool) -> Any:
        done = super().play(events, cancelled, quiet=quiet, goes_on=goes_on)
        for event in events:
            if event[0] == "move":
                self.at = round(event[1] * 900), round(event[2] * 500)
            elif event == ["button", control.LEFT, 1]:
                self.click(*self.at)
        return done

    def click(self, x: int, y: int) -> None:
        for window in sorted(self.windows_open or [], key=lambda w: -w["layer"]):
            left, top, width, height = window["box"]
            if not (window["is_shown"] and left <= x < left + width and top <= y < top + height):
                continue
            hits = [n for n in self.buttons if abs(left + width - PLACES[n] - x) < 9]
            name = hits[0] if hits and abs(top + 23 - y) < 9 else ""
            self.clicked.append(name or window["title"])
            if name == "minimize":
                window |= {"is_minimized": True, "is_shown": False, "is_active": False}
            elif name == "maximize":
                window["box"] = AREA
            elif name == "close" and self.asks:
                self.texts = self.asks
            elif name == "close":
                self.windows_open = [w for w in self.windows_open or [] if w is not window]
            elif self.lifts:
                self.front(window["id"])
            return


class Desk:
    def __init__(self, root: Path):
        self.desktop = Framed()
        self.desktop.clicked = []
        self.plugins = Plugins(root / "plugins.json")
        self.plugins.turn(CONTROL, True)
        self.log = ActionLog(root / "log")
        self.tools = ControlTools(self.desktop, self.plugins, self.log, 3)
        self.policy = AssistantPolicy(FileScope([], root, root / "data"), self.plugins)
        self.turn = 1

    def prepare(self, tool: str, **more: Any) -> Action:
        parsed = TOOLS[tool].model_validate(more)
        action = self.tools.prepare(ToolCall(tool, more), parsed)  # type: ignore[arg-type]
        return replace(action, turn_id=self.turn)

    def decide(self, tool: str, question: str, **more: Any) -> Decision:
        action = replace(self.prepare(tool, **more), request=question)
        return self.policy.decide(action, Exposure())

    def run(self, tool: str, **more: Any) -> ToolOutput:
        action = self.prepare(tool, **more)
        assert self.policy.decide(action, Exposure()).outcome == "allow"
        parsed = TOOLS[tool].model_validate(more)
        return self.tools.execute(action, parsed, lambda: False)  # type: ignore[arg-type]

    def handled(self) -> list[str]:
        return [task for task, _ in self.desktop.handled]

    def titles(self) -> set[str]:
        return {w["title"] for w in self.desktop.windows_open or []}


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Desk:
    def installed(hidden: str = "") -> Any:
        return iter(APPS)

    def start(app: App) -> None:
        pytest.fail("Nothing is started here.")

    monkeypatch.setattr(desktop, "installed", installed)
    monkeypatch.setattr(control, "installed", installed)
    monkeypatch.setattr(control, "start", start)
    monkeypatch.setattr(control, "is_running", lambda app: True)  # pyright: ignore
    for name in ("SETTLE_SECONDS", "REACT_SECONDS", "HOVER_SECONDS"):
        monkeypatch.setattr(control, name, 0)
    for name in ("SWITCH_SECONDS", "CLOSE_SECONDS", "ROTATE_SECONDS"):
        monkeypatch.setattr(control, name, 0.1)
    return Desk(tmp_path)


def test_every_button_is_clicked_and_checked(desk: Desk):
    desk.desktop.add("firefox", "Wetter", box=LEFT)
    desk.desktop.add("editor", "Notiz", box=RIGHT)
    output = desk.run("window_button", app="firefox", button="maximize")
    assert "ist maximiert" in output.text and desk.desktop.clicked == ["maximize"]
    output = desk.run("window_button", app="firefox", button="minimize")
    assert "ist minimiert" in output.text and desk.desktop.clicked[-1] == "minimize"
    output = desk.run("window_button", app="editor", button="close")
    assert "wurde geschlossen" in output.text and desk.desktop.clicked[-1] == "close"
    assert desk.titles() == {"Wetter"} and "close" not in desk.handled()
    title = desk.log.latest(1)[0]["action"]
    assert title.startswith("Knopf „Schließen“ in der Titelleiste: Editor")


def test_the_application_may_be_called_name(desk: Desk):
    desk.desktop.add("firefox", "Wetter", box=LEFT)
    assert "ist minimiert" in desk.run("window_button", name="firefox", button="minimize").text
    properties = TOOLS["window_button"].model_json_schema()["properties"]
    assert "app" in properties and "name" not in properties


def test_a_maximized_window_is_not_made_smaller(desk: Desk):
    desk.desktop.add("firefox", "Wetter", box=AREA)
    assert "war schon maximiert" in desk.run("window_button", button="maximize").text
    assert not desk.desktop.clicked


def test_without_visible_buttons_another_way_does_the_same(desk: Desk):
    desk.desktop.buttons = ()
    desk.desktop.add("firefox", "Wetter", box=LEFT)
    assert "ist minimiert" in desk.run("window_button", app="firefox", button="minimize").text
    assert "ist maximiert" in desk.run("window_button", app="firefox", button="maximize").text
    assert "geschlossen" in desk.run("window_button", app="firefox", button="close").text
    assert not desk.desktop.clicked and not desk.titles()


def test_a_window_that_moves_under_the_pointer_is_not_clicked(desk: Desk):
    number = desk.desktop.add("firefox", "Wetter", box=LEFT)

    def move(events: list[list[Any]]) -> None:
        for window in desk.desktop.windows_open or []:
            if events[0][0] == "move" and window["id"] == number:
                window["box"] = RIGHT

    desk.desktop.on_play = move
    desk.run("window_button", app="firefox", button="minimize")
    assert not desk.desktop.clicked, "the button is somewhere else now"


def test_the_corner_must_be_on_the_screen(desk: Desk):
    desk.desktop.add("firefox", "Wetter", box=[500, 50, 480, 400])  # reaches beyond the edge
    desk.run("window_button", app="firefox", button="close")
    assert not desk.desktop.clicked and not desk.titles()


def test_a_window_in_the_back_is_clicked_to_the_front(desk: Desk):
    desk.desktop.add("firefox", "Wetter", box=LEFT)
    desk.desktop.add("editor", "Notiz", box=RIGHT)
    desk.desktop.disobeys = True
    assert "ist im Vordergrund" in desk.run("switch_to_app", name="firefox").text
    assert desk.desktop.clicked == ["Wetter"] and desk.desktop.focus()["title"] == "Wetter"
    x, y = desk.desktop.at
    assert 0 <= x < 300 and 50 < y < 97, "on the part of the title bar that can be seen"


def test_what_cannot_be_seen_is_not_clicked(desk: Desk):
    desk.desktop.add("firefox", "Wetter", box=LEFT)
    desk.desktop.add("editor", "Notiz", box=WHOLE)
    desk.desktop.disobeys = True
    with pytest.raises(ToolError) as failed:
        desk.run("switch_to_app", name="firefox")
    assert failed.value.code == "FOCUS_FAILED" and not desk.desktop.clicked


def test_a_click_without_effect_is_tried_twice_at_most_and_named(desk: Desk):
    desk.desktop.add("firefox", "Wetter", box=LEFT)
    desk.desktop.add("editor", "Notiz", box=RIGHT)
    desk.desktop.disobeys, desk.desktop.lifts = True, False
    for _ in range(3):
        with pytest.raises(ToolError, match="Klick auf das Fenster") as failed:
            desk.run("switch_to_app", name="firefox")
        assert failed.value.code == "FOCUS_FAILED"
    assert desk.desktop.clicked == ["Wetter"] * 2


def test_a_question_about_saving_is_shown_and_not_answered(desk: Desk):
    desk.desktop.add("editor", "Notiz", box=WHOLE)
    desk.desktop.asks = QUESTION
    output = desk.run("window_button", app="editor", button="close")
    assert output.code == "UNSAVED_CHANGES" and output.is_failed
    assert "Verwirf nichts" in output.text and "Verwerfen" in output.text
    assert desk.desktop.clicked == ["close"] and desk.titles() == {"Notiz"}
    assert desk.log.latest(1)[0]["outcome"] == "ohne Wirkung"
    view = int(output.text.partition("Ansicht ")[2].split()[0])
    discard = {"view": view, "target": "Verwerfen", "goal": "Dialog beantworten"}
    assert desk.decide("click", "Schließ den Editor", **discard).outcome == "ask"
    assert desk.decide("click", "Schließ ihn ohne zu speichern", **discard).outcome == "allow"
    save = {"view": view, "target": "Speichern", "goal": "Datei speichern"}
    assert desk.decide("click", "Schließ den Editor", **save).outcome == "allow"
    assert desk.decide("press_keys", "Schließ den Editor", keys="enter").outcome == "deny"
    assert desk.decide("press_keys", "Schließ den Editor", keys="escape").outcome == "allow"


def test_closing_is_limited(desk: Desk):
    for number in range(CLOSINGS + 1):
        desk.desktop.add("firefox", f"Seite {number}", box=LEFT)
    desk.run("list_windows")
    for number in range(1, CLOSINGS + 1):
        desk.run("close_app", window=number)
    with pytest.raises(ToolError) as failed:
        desk.run("close_app", window=CLOSINGS + 1)
    assert failed.value.code == "CLOSE_LIMIT" and len(desk.titles()) == 1
    with pytest.raises(ToolError, match="einzeln"):
        desk.prepare("press_keys", keys="alt+f4", times=5)
    desk.turn = 2
    desk.run("close_app", window=CLOSINGS + 1)
    assert not desk.titles()


def test_the_user_and_what_is_confidential_come_first(desk: Desk):
    desk.desktop.add("keepassxc", "Tresor", box=LEFT)
    more = {"app": "keepassxc", "button": "minimize"}
    assert desk.decide("window_button", "", **more).outcome == "deny"
    assert desk.decide("window_button", "", **more | {"button": "close"}).outcome == "ask"
    desk.desktop.add("CGD", "CGD", box=RIGHT)
    own = {"window": 1, "button": "minimize"}
    desk.tools._number(desk.tools._inventory().windows[0])  # pyright: ignore
    assert desk.decide("window_button", "", **own).outcome == "deny"
    assert desk.decide("close_app", "", window=1).outcome == "ask"
    desk.desktop.add("firefox", "Wetter", box=LEFT)
    desk.desktop.user_is_active = True
    with pytest.raises(Interrupted):
        desk.run("window_button", app="firefox", button="close")
    assert not desk.desktop.clicked and "Wetter" in desk.titles()
    desk.plugins.turn(CONTROL, False)
    assert desk.decide("window_button", "", app="firefox", button="close").plugin == CONTROL


def test_without_the_list_the_keyboard_does_it(desk: Desk):
    desk.desktop.app, desk.desktop.title = "firefox", "Wetter"

    def play(events: list[list[Any]]) -> None:
        if ["key", KEYS["h"] if "h" in KEYS else ord("h"), 1] in events:
            desk.desktop.app = "editor"

    desk.desktop.on_play = play
    assert "ist minimiert" in desk.run("window_button", app="firefox", button="minimize").text
    assert not desk.desktop.clicked


def bar(*symbols: tuple[str, int]) -> Image.Image:
    image = Image.new("RGB", (900, 500), "white")
    for name, x in symbols:
        symbol(ImageDraw.Draw(image), name, x, 23)
    return image


def test_only_what_is_there_without_doubt_is_a_button():
    window = 0, 0, 900, 500
    assert find_button(bar(("close", 876)), window, 1, "close") == (876, 23)
    assert find_button(bar(("close", 876)), window, 1, "maximize") is None
    # The cross of a tab, or two of them near the corner.
    assert find_button(bar(("close", 700)), window, 1, "close") is None
    assert find_button(bar(("close", 860), ("close", 885)), window, 1, "close") is None
    # A square without a cross beside it, and one that is too far away.
    assert find_button(bar(("maximize", 876)), window, 1, "maximize") is None
    assert find_button(bar(("maximize", 760), ("close", 876)), window, 1, "maximize") is None
    menu = bar(("close", 876))
    for y in (18, 23, 28):
        ImageDraw.Draw(menu).rectangle((834, y, 844, y + 1), "black")
    assert find_button(menu, window, 1, "minimize") is None, "a menu has three lines"
    for text in ("O", "D", "+", "A"):
        image = Image.new("RGB", (900, 500), "white")
        ImageDraw.Draw(image).text((868, 14), text, "black", font_size=18)
        assert find_button(image, window, 1, "close") is None, text


def test_an_empty_place_is_empty():
    image = Image.effect_noise((900, 500), 90).convert("RGB")
    assert free_spot(image, (0, 0, 900, 500), 1, lambda x, y: True) is None
    image.paste("white", (400, 200, 520, 300))
    spot = free_spot(image, (0, 0, 900, 500), 1, lambda x, y: True)
    assert spot and 400 < spot[0] < 520 and 200 < spot[1] < 300


@pytest.mark.parametrize(
    ("texts", "question"),
    [
        (QUESTION, "unsaved"),
        (["Save changes to document?", "Don't Save", "Cancel", "Save"], "unsaved"),
        (["Dokument „a“ vor dem Schließen speichern?", "Nicht speichern"], "unsaved"),
        (["Diese Seite verlassen?", "Seite verlassen", "Auf Seite bleiben"], "unsaved"),
        (["Fenster schließen?", "Ein Befehl läuft noch", "Abbrechen", "Schließen"], "running"),
        (["Datei", "Speichern", "Speichern unter"], ""),
        (["Mehrere Tabs schließen?", "Abbrechen", "Tabs schließen"], ""),
        (["Änderungen speichern ist wichtig", "Weiter"], ""),
    ],
)
def test_questions_before_closing(texts: list[str], question: str):
    assert question_in(texts) == question


def test_which_answers_lose_something():
    assert loses("unsaved", "Verwerfen", "x") and loses("running", "Schließen", "x")
    assert loses("unsaved", "", "Knopf ganz links"), "nobody knows what it does"
    assert not loses("unsaved", "Speichern", "Speichern") and not loses("", "Verwerfen", "x")
    assert not loses("unsaved", "", "Abbrechen")


@pytest.mark.parametrize(
    ("text", "is_order"),
    [
        ("Schließ den Editor, ohne zu speichern", True), ("Schließ alles und verwirf es", True),
        ("Close it without saving", True), ("Nicht speichern, einfach zumachen", True),
        ("Schließ den Editor", False), ("Schließ ihn, aber verwirf nichts", False),
        ("Soll ich die Änderungen verwerfen?", False), ("Speicher es und schließ dann", False),
    ],
)  # fmt: skip
def test_orders_to_discard(text: str, is_order: bool):
    assert orders_discarding(text) is is_order
