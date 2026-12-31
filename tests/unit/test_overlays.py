"""Banners and popups that are in the way: which button is pressed, and when none is."""

from collections.abc import Callable
from contextlib import suppress
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from cgd.domain.errors import Interrupted, ToolError
from cgd.domain.models import Exposure, ToolCall, ToolOutput
from cgd.domain.overlays import (
    ACCEPT,
    ESSENTIAL,
    PATTERNS,
    REJECT,
    SETTINGS,
    is_button,
    orders_consent,
)
from cgd.policy.engine import AssistantPolicy
from cgd.policy.files import FileScope
from cgd.policy.plugins import CONTROL, Plugins
from cgd.tools import control, desktop
from cgd.tools.action_log import ActionLog
from cgd.tools.control import KEYS, ControlTools
from cgd.tools.desktop import App
from cgd.tools.fake_desktop import FakeDesktop
from cgd.tools.overlays import find
from cgd.tools.registry import TOOLS
from cgd.tools.screen import Item

APPS = [
    App(Path(f"/a/{n}.desktop"), n.title(), frozenset({n}), frozenset({k}), n, frozenset({n}))
    for n, k in {"firefox": "WebBrowser", "ptyxis": "TerminalEmulator", "zeit": "Utility"}.items()
]
COOKIES = "Wir verwenden Cookies auf dieser Seite"
ONLY = "Nur essentielle Cookies akzeptieren"
PAGE = ["Wetterbericht", "Morgen Regen"]


class Desk:
    """A page behind banners. The first texts are covered until their button is pressed."""

    def __init__(self, root: Path, *screens: list[str], app: str = "firefox", title: str = "Seite"):
        self.screens = list(screens)
        self.desktop = FakeDesktop(self.screens[0], app, title)
        self.desktop.on_play = self.play
        self.clicked: list[str] = []
        self.stays = False
        self.on_click: Callable[[], None] = lambda: None
        self.plugins = Plugins(root / "plugins.json")
        self.plugins.turn(CONTROL, True)
        self.log = ActionLog(root / "log")
        self.tools = ControlTools(self.desktop, self.plugins, self.log, 3)
        self.policy = AssistantPolicy(FileScope([], root, root / "data"), self.plugins)

    def play(self, events: list[list[Any]]) -> None:
        row = next((round((e[2] * 500 - 55) / 90) for e in events if e[0] == "move"), None)
        if ["button", control.LEFT, 1] in events and row is not None:
            self.clicked.append(str(self.desktop.texts[row]))  # type: ignore[arg-type]
            self.on_click()
        elif ["key", KEYS["escape"], 1] in events:
            self.clicked.append("escape")
        else:
            return
        if not self.stays and len(self.screens) > 1:
            self.screens.pop(0)
            self.desktop.texts = self.screens[0]

    def run(
        self, tool: str = "look_at_screen", request: str = "Lies vor", **more: Any
    ) -> ToolOutput:
        parsed = TOOLS[tool].model_validate(more)
        action = self.tools.prepare(ToolCall(tool, more), parsed)  # type: ignore[arg-type]
        action = replace(action, request=request, turn_id=1)
        assert self.policy.decide(action, Exposure()).outcome == "allow"
        return self.tools.execute(action, parsed, lambda: False)  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    def installed(hidden: str = "") -> Any:
        return iter(APPS)

    monkeypatch.setattr(desktop, "installed", installed)
    monkeypatch.setattr(control, "installed", installed)
    for name in ("SETTLE_SECONDS", "REACT_SECONDS", "HOVER_SECONDS", "LOADING_SECONDS"):
        monkeypatch.setattr(control, name, 0)


@pytest.mark.parametrize("tool", ["look_at_screen", "read_all"])
def test_popup_first_then_cookies_then_the_page(tmp_path: Path, tool: str):
    banner = [COOKIES, "Alle akzeptieren", ONLY]
    desk = Desk(tmp_path, ["Translate this page?", "Cancel", *banner], banner, PAGE)
    output = desk.run(tool)
    assert desk.clicked == ["Cancel", ONLY]
    assert "Weggeräumt: Übersetzungs-Hinweis" in output.text and "Cookie-Banner" in output.text
    assert "Wetterbericht" in output.text and "Alle akzeptieren" not in output.text
    done = [e["action"] for e in desk.log.latest(5)]
    assert any(e.startswith("Cookie-Banner: „Nur essentielle") for e in done)


@pytest.mark.parametrize(
    ("texts", "button"),
    [
        (["Newsletter abonnieren", "Nein danke"], "Nein danke"),
        (["An update is available", "Not now"], "Not now"),
        (["Seite möchte Benachrichtigungen senden", "Nicht erlauben"], "Nicht erlauben"),
        (["Was ist neu in Version 5", "Verstanden"], "Verstanden"),
        (["Download abgeschlossen", "Close"], "Close"),
    ],
)
def test_other_popups_are_put_away(tmp_path: Path, texts: list[str], button: str):
    desk = Desk(tmp_path, texts, PAGE)
    assert "Wetterbericht" in desk.run().text and desk.clicked == [button]


def test_without_a_button_to_reject_nothing_is_accepted(tmp_path: Path):
    desk = Desk(tmp_path, [COOKIES, "Alle akzeptieren"])
    text = desk.run().text
    assert "Nicht weggeräumt: Cookie-Banner" in text and not desk.clicked
    assert "Nicht weggeräumt" not in desk.run().text, "told only once"


def test_the_settings_are_the_second_way(tmp_path: Path):
    first = [COOKIES, "Alle akzeptieren", "Individuelle Einstellungen"]
    desk = Desk(tmp_path, first, ["Cookie-Einstellungen", "Alle ablehnen"], PAGE)
    assert "Wetterbericht" in desk.run().text
    assert desk.clicked == ["Individuelle Einstellungen", "Alle ablehnen"]
    # Switches cannot be read, so nothing is saved blindly.
    desk = Desk(tmp_path, first, ["Cookie-Einstellungen", "Statistik", "Auswahl speichern"], PAGE)
    assert "Prüfe im Bild" in desk.run().text and desk.clicked == ["Individuelle Einstellungen"]


def test_what_stays_is_tried_twice_and_never_again(tmp_path: Path):
    desk = Desk(tmp_path, [COOKIES, "Ablehnen"])
    desk.stays = True
    assert "blieb ohne Wirkung" in desk.run().text
    desk.run()
    assert desk.clicked == ["Ablehnen", "Ablehnen"]
    desk = Desk(tmp_path, ["Newsletter", "Nein danke"])
    desk.stays = True
    desk.run()
    assert desk.clicked == ["Nein danke", "escape"]


@pytest.mark.parametrize(
    ("request_", "texts"),
    [
        ("Übersetze die Seite", ["Translate this page?", "Cancel"]),
        ("Welche Cookies setzt die Seite?", [COOKIES, "Ablehnen"]),
        ("Was steht in dem Popup?", ["Newsletter", "Nein danke"]),
        ("Installiere das Update", ["An update is available", "Not now"]),
    ],
)
def test_what_the_task_is_about_stays(tmp_path: Path, request_: str, texts: list[str]):
    desk = Desk(tmp_path, texts, PAGE)
    desk.run(request=request_)
    assert not desk.clicked
    desk.run(request="Klick das Popup weg")
    assert len(desk.clicked) == 1


@pytest.mark.parametrize(
    ("app", "title", "texts"),
    [
        ("ptyxis", "make", [COOKIES, "Ablehnen"]),
        ("firefox", "Posteingang - Gmail", ["Unser Newsletter", "Nein danke"]),
        ("firefox", "Seite", ["Cookies sind kleine Dateien", "Weiterlesen"]),
        ("firefox", "Seite", ["Newsletter", "Delete account", "Close"]),
        ("zeit", "Text", ["Was ist neu", "Nicht gespeichert", "Close"]),
        ("firefox", "Online-Banking", [COOKIES, "Ablehnen"]),
        ("CGD", "CGD", [COOKIES, "Ablehnen"]),
    ],
)
def test_nothing_is_pressed_elsewhere(tmp_path: Path, app: str, title: str, texts: list[str]):
    desk = Desk(tmp_path, texts, app=app, title=title)
    parsed = TOOLS["look_at_screen"].model_validate({})
    action = desk.tools.prepare(ToolCall("look_at_screen", {}), parsed)  # type: ignore[arg-type]
    desk.tools.execute(action, parsed, lambda: False)  # type: ignore[arg-type]
    assert not desk.clicked


def test_the_user_and_password_fields_come_first(tmp_path: Path):
    desk = Desk(tmp_path, [COOKIES, "Ablehnen"], PAGE)
    desk.desktop.is_password = True
    desk.run()
    assert not desk.clicked
    desk.desktop.is_password = False
    desk.desktop.user_is_active = True
    with pytest.raises(Interrupted):
        desk.run()
    assert not desk.clicked


def test_a_button_of_a_window_in_front_is_not_pressed(tmp_path: Path):
    desk = Desk(tmp_path, [COOKIES, "Ablehnen"], PAGE)
    desk.desktop.add("zeit", "darüber")
    desk.desktop.add("firefox", "Seite", box=[0, 300, 900, 200])
    assert "zu einem anderen Fenster" in desk.run().text and not desk.clicked


def test_the_model_cannot_accept_everything_either(tmp_path: Path):
    desk = Desk(tmp_path, [COOKIES, "Alle akzeptieren", "Mehr dazu"])
    desk.run()
    more = {"view": 1, "target": "Alle akzeptieren", "goal": "Banner schließen"}
    parsed = TOOLS["click"].model_validate(more)
    action = desk.tools.prepare(ToolCall("click", more), parsed)  # type: ignore[arg-type]
    decision = desk.policy.decide(replace(action, request="Lies die Seite vor"), Exposure())
    assert decision.outcome == "deny" and "CONSENT_BLOCKED" in decision.reason
    decision = desk.policy.decide(replace(action, request="Akzeptiere alle Cookies"), Exposure())
    assert decision.outcome == "allow"


def test_banners_of_several_pages_in_one_task(tmp_path: Path):
    desk = Desk(tmp_path, *([[COOKIES, "Ablehnen"], PAGE] * 4))
    for number in range(4):
        desk.desktop.add("firefox", f"Seite {number}")
        desk.run()
        desk.screens.pop(0)
        if desk.screens:
            desk.desktop.texts = desk.screens[0]
    assert desk.clicked == ["Ablehnen"] * 4


def test_nothing_is_pressed_while_the_control_is_off(tmp_path: Path):
    desk = Desk(tmp_path, [COOKIES, "Ablehnen"], PAGE)
    parsed = TOOLS["look_at_screen"].model_validate({})
    action = desk.tools.prepare(ToolCall("look_at_screen", {}), parsed)  # type: ignore[arg-type]
    desk.plugins.turn(CONTROL, False)
    with suppress(ToolError):
        desk.tools.execute(action, parsed, lambda: False)  # type: ignore[arg-type]
    assert not desk.clicked


def test_german_labels_with_umlauts():
    labels = {"update": "Später", "tip": "Überspringen", "download": "✕ Schließen"}
    for kind, text in labels.items():
        assert is_button(PATTERNS[kind].buttons, text), text  # type: ignore[index]
    assert PATTERNS["update"].sign.search("Ein Update ist verfügbar")
    assert PATTERNS["translate"].sign.search("Diese Seite übersetzen?")


def test_only_whole_labels_count():
    for text in ("Nur essentielle Cookies akzeptieren", "Nur notwendige", "Necessary cookies only",
                 "Accept only essential cookies", "Nur technisch notwendige zulassen"):  # fmt: skip
        assert is_button(ESSENTIAL, text), text
    for text in ("Ablehnen", "Alle ablehnen", "Reject all", "Continue without accepting"):
        assert is_button(REJECT, text), text
    for text in ("Alle akzeptieren", "Accept all", "Zustimmen und weiter", "Alle Cookies zulassen",
                 "Akzeptieren", "Allow all cookies", "I agree"):  # fmt: skip
        assert is_button(ACCEPT, text), text
        assert not is_button(ESSENTIAL, text) and not is_button(REJECT, text), text
        assert not any(is_button(p.buttons, text) for p in PATTERNS.values()), text
        assert not is_button(SETTINGS, text), text
    for text in ("Notwendige Cookies", "Essenziell", "Ablehnen und Abo abschließen"):
        assert not is_button(ESSENTIAL, text) and not is_button(REJECT, text), text


@pytest.mark.parametrize(
    ("text", "is_order"),
    [
        ("Akzeptiere alle Cookies", True), ("Stimm dem Cookie-Banner zu", True),
        ("Akzeptiere nur notwendige Cookies", False), ("Akzeptiere die Cookies nicht", False),
        ("Nimm die Einladung an", False), ("Soll ich Cookies akzeptieren?", False),
    ],
)  # fmt: skip
def test_orders_to_accept(text: str, is_order: bool):
    assert orders_consent(text) is is_order


def test_a_small_cross_beside_the_heading():
    items = [Item("Newsletter", 100, 100, 200, 120), Item("x", 380, 100, 390, 120)]
    found = find(items, (900, 500), "", plugin="browser", title="Seite")
    assert found and found.button == items[1]
    far = Item("x", 880, 400, 890, 420)
    assert find([items[0], far], (900, 500), "", plugin="browser", title="Seite") is None
