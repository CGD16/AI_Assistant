"""If keys do nothing, the mouse does the same, and what is reported was measured."""

from typing import Any

import pytest
from test_title_bar import AREA, LEFT, RIGHT, WHOLE, Desk
from test_title_bar import desk as desk  # noqa: PLC0414

from cgd.domain.errors import Interrupted, ToolError
from cgd.policy.plugins import CONTROL
from cgd.tools import control
from cgd.tools.fake_desktop import FakeDesktop


class Page(FakeDesktop):
    """Its buttons work, its shortcuts do not."""

    def __init__(self, texts: list[str], effects: dict[str, list[str]], app: str = "editor"):
        super().__init__(texts)
        self.add(app, "Notiz")
        self.effects = effects
        self.clicks: list[str] = []
        self.at = 0, 0

    def play(self, events: list[list[Any]], cancelled: Any, *, quiet: float, goes_on: bool) -> Any:
        done = super().play(events, cancelled, quiet=quiet, goes_on=goes_on)
        for event in events:
            if event[0] == "move":
                self.at = round(event[1] * 900), round(event[2] * 500)
            elif event == ["button", control.LEFT, 1]:
                name = self.texts[round((self.at[1] - 55) / 90)]
                self.clicks.append(name)
                self.texts = self.effects.get(name, self.texts)
        return done


def page(desk: Desk, texts: list[str], app: str = "editor", **effects: list[str]) -> Page:
    found = Page(texts, effects, app)
    desk.desktop = desk.tools._steering = found  # type: ignore[assignment]  # pyright: ignore
    desk.run("look_at_screen")
    return found


def test_a_shortcut_without_effect_becomes_a_click(desk: Desk):
    shown = page(desk, ["Drucken", "Hilfe"], Drucken=["Druckdialog", "Seiten"])
    output = desk.run("press_keys", keys="ctrl+p")
    assert shown.clicks == ["Drucken"] and not output.is_failed
    assert "ohne sichtbare Wirkung. Deshalb mit der Maus: Klick auf „Drucken“" in output.text
    assert "Gemessen: neu: „Druckdialog“, „Seiten“; weg: „Drucken“, „Hilfe“" in output.text
    assert any("statt Strg+P" in e["action"] for e in desk.log.latest(5))


def test_saving_that_shows_nothing_is_no_failure(desk: Desk):
    shown = page(desk, ["Speichern", "Text"])
    output = desk.run("press_keys", keys="ctrl+s")
    assert shown.clicks == ["Speichern"] and not output.is_failed
    assert "Vielleicht war schon vorher gespeichert" in output.text


@pytest.mark.parametrize(
    ("app", "keys", "texts"),
    [
        ("editor", "ctrl+p", ["Drucken", "Drucken"]),  # which one?
        ("editor", "ctrl+p", ["Alle Seiten drucken", "Hilfe"]),
        ("editor", "ctrl+c", ["Kopieren", "Hilfe"]),
        ("editor", "enter", ["Senden", "OK"]),
        ("firefox", "ctrl+s", ["Speichern", "Hilfe"]),  # belongs to the web page
    ],
)
def test_nothing_is_guessed(desk: Desk, app: str, keys: str, texts: list[str]):
    shown = page(desk, texts, app)
    output = desk.run("press_keys", keys=keys)
    assert not shown.clicks and "NO_STATE_CHANGE" in output.text
    assert "Gemessen: Texte, Titel und Fenster wie vorher" in output.text
    assert ("Nimm jetzt die Maus" in output.text) == (keys in ("ctrl+p", "enter"))


def test_the_mouse_is_tried_twice_at_most(desk: Desk):
    shown = page(desk, ["Drucken", "Hilfe"])
    assert desk.run("press_keys", keys="ctrl+p").is_failed
    for _ in range(3):
        try:
            desk.run("press_keys", keys="ctrl+p")
        except ToolError as e:
            assert e.code == "REPEAT_BLOCKED"
    assert len(shown.clicks) <= 2


def test_shortcuts_for_windows_use_the_title_bar(desk: Desk):
    desk.desktop.add("firefox", "Wetter", box=LEFT)
    desk.desktop.add("editor", "Notiz", box=RIGHT)
    output = desk.run("press_keys", keys="alt+f10", app="editor")
    assert desk.desktop.clicked == ["maximize"] and "ist maximiert" in output.text
    output = desk.run("press_keys", keys="alt+f4", app="editor")
    assert desk.desktop.clicked[-1] == "close" and desk.titles() == {"Wetter"}
    assert "wurde geschlossen" in output.text and not output.is_failed


def test_the_mouse_answers_no_question_about_saving(desk: Desk):
    desk.desktop.add("editor", "Notiz", box=WHOLE)
    desk.desktop.asks = ["Änderungen speichern?", "Abbrechen", "Verwerfen", "Speichern"]
    output = desk.run("press_keys", keys="alt+f4", app="editor")
    assert output.code == "UNSAVED_CHANGES" and desk.desktop.clicked == ["close"]


def test_looking_does_not_bring_a_minimized_window_back(desk: Desk):
    desk.desktop.add("firefox", "Wetter", box=AREA)
    desk.desktop.add("editor", "Notiz", box=RIGHT)
    assert "das ist geprüft" in desk.run("window_button", app="editor", button="minimize").text
    text = desk.run("look_at_screen", app="editor").text
    window = next(w for w in desk.desktop.windows_open or [] if w["title"] == "Notiz")
    assert "ist minimiert und bleibt es" in text and window["is_minimized"]
    desk.run("switch_to_app", name="editor")
    assert not window["is_minimized"]
    assert "bleibt es" not in desk.run("look_at_screen", app="editor").text


def test_a_window_that_comes_back_is_not_called_minimized(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
):
    desk.desktop.add("editor", "Notiz", box=RIGHT)

    def comes_back(seconds: float, stops: Any) -> None:
        if seconds == control.STAYS_SECONDS:
            desk.desktop.front(700)

    monkeypatch.setattr(control, "_sleep", comes_back)
    output = desk.run("window_button", app="editor", button="minimize")
    assert output.is_failed and "noch zu sehen" in output.text


def drag(desk: Desk, **more: Any) -> dict[str, Any]:
    view = desk.tools._snapshot  # pyright: ignore
    return {"view": view, "goal": "Reihenfolge ändern", **more}


def test_dragging_holds_the_button_until_the_end(desk: Desk):
    shown = page(desk, ["Erstens", "Zweitens", "Drittens"], Erstens=["Zweitens", "Drittens"])
    output = desk.run("drag", **drag(desk, target="Erstens", to_target="Drittens"))
    assert "Ziehen von „Erstens“ nach „Drittens“" in output.text and not output.is_failed
    kinds = [e for e in shown.played if e[0] in ("button", "move")]
    down, up = kinds.index(["button", 272, 1]), kinds.index(["button", 272, 0])
    assert up - down > 5 and abs(kinds[up - 1][2] * 500 - 235) < 10


def test_dragging_stays_in_one_window(desk: Desk):
    desk.desktop.add("firefox", "Wetter", box=LEFT)
    desk.desktop.add("editor", "Notiz", box=RIGHT)
    desk.run("look_at_screen")
    places = {"x": 100, "y": 500, "to_x": 700, "to_y": 500}
    with pytest.raises(ToolError, match="verschiedenen Fenstern"):
        desk.prepare("drag", **drag(desk, target="Bild", to_target="Feld", **places))
    with pytest.raises(ToolError, match="gehören zusammen"):
        desk.prepare("drag", **drag(desk, target="A", x=1, y=1, to_target="B", to_x=5))


def test_dragging_to_the_trash_asks(desk: Desk):
    page(desk, ["Bericht", "Papierkorb"])
    call = drag(desk, target="Bericht", to_target="Papierkorb")
    assert desk.decide("drag", "", **call).outcome == "ask"


def test_the_user_and_the_switch_come_first(desk: Desk):
    shown = page(desk, ["Drucken", "Hilfe"])
    shown.user_is_active = True
    with pytest.raises(Interrupted):
        desk.run("press_keys", keys="ctrl+p")
    assert not shown.clicks
    desk.plugins.turn(CONTROL, False)
    call = drag(desk, target="Drucken", to_target="Hilfe")
    assert desk.decide("drag", "", **call).plugin == CONTROL
