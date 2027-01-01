"""General questions about what is new: calendar and WhatsApp are read, and nothing is touched."""

import io
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageDraw, ImageFont

from cgd.domain.briefing import (
    asks_for_briefing,
    in_next_week,
    instructions,
    names_one_of,
    only_reads_messages,
)
from cgd.domain.errors import Interrupted, ToolError
from cgd.domain.models import Action, Control, Exposure, Risk, ToolCall, ToolOutput
from cgd.policy.engine import AssistantPolicy
from cgd.policy.files import FileScope
from cgd.policy.plugins import CONTROL, Plugins
from cgd.tools import chats, control, desktop
from cgd.tools.action_log import ActionLog
from cgd.tools.control import ControlTools
from cgd.tools.desktop import App
from cgd.tools.fake_desktop import FakeDesktop
from cgd.tools.registry import TOOLS

ASKED = "Was steht an?"
FIREFOX = App(
    Path("/a/firefox.desktop"), "Firefox", frozenset({"firefox"}), frozenset({"WebBrowser"}),
    "firefox", frozenset({"firefox"}),
)  # fmt: skip
SIZE = 1400, 900
ROW, FIRST, SHOWN = 72, 170, 9
CHIPS = {"All": 80, "Unread": 150, "Favourites": 260, "Groups": 400}
GREEN = "#1b8755"


class WhatsApp(FakeDesktop):
    """WhatsApp in a browser: a list of chats on the left, and an open one on the right."""

    def __init__(self, *entries: tuple[str, str, str, int]):
        super().__init__([], "firefox", "(3) WhatsApp — Mozilla Firefox")
        self.entries = list(entries)
        self.chosen = "All"
        self.offset = 0
        self.opened: list[str] = []
        self.clicked: list[str] = []
        self.pointer = (0, 0)
        self.screen: list[str] = []  # instead of the chats
        self.has_filter = True
        self.on_play = self.react

    @property
    def listed(self) -> list[tuple[str, str, str, int]]:
        return [e for e in self.entries if e[3] or self.chosen != "Unread"]

    def react(self, events: list[list[Any]]) -> None:
        for event in events:
            if event[0] == "move":
                self.pointer = round(event[1] * SIZE[0]), round(event[2] * SIZE[1])
            elif event[0] == "scroll" and 60 < self.pointer[0] < 500:
                self.offset = max(0, min(self.offset + event[2], len(self.listed) - SHOWN))
            elif event == ["button", control.LEFT, 1]:
                self.click(*self.pointer)

    def click(self, x: int, y: int) -> None:
        if self.screen:
            self.clicked.append(self.screen[(y - 200) // 60])
            self.screen = []
        elif y >= FIRST and x < 500:
            self.opened.append(self.listed[self.offset + (y - FIRST) // ROW][0])
        elif 110 < y < 150 and self.has_filter:
            self.chosen = [name for name, left in CHIPS.items() if left - 12 < x][-1]
            self.clicked.append(self.chosen)
            self.offset = 0

    def frame(self) -> bytes:
        image = Image.new("RGB", SIZE, "white")
        painter, font = ImageDraw.Draw(image), ImageFont.load_default(19)
        for number, text in enumerate(self.screen):
            painter.text((500, 200 + 60 * number), text, "black", font)
        if not self.screen:
            self.draw(painter, font)
        data = io.BytesIO()
        image.save(data, "PNG")
        return data.getvalue()

    def draw(self, painter: ImageDraw.ImageDraw, font: Any) -> None:
        painter.text((80, 70), "Search or start a new chat", "#555555", font)
        for name, left in CHIPS.items() if self.has_filter else ():
            colour = "#d9fdd3" if name == self.chosen else "#f0f2f5"
            width = painter.textlength(name, font)
            painter.rounded_rectangle((left - 12, 112, left + width + 12, 146), 16, colour)
            painter.text((left, 118), name, "#333333", font)
        for number, text in enumerate(["Peter", "See you there", "18:59", "Okay", "19:02"]):
            painter.text((700 + 90 * number, 300 + 70 * number), text, "black", font)
        if not self.listed:
            painter.text((160, 300), "No unread chats", "black", font)
        for number, entry in enumerate(self.listed[self.offset : self.offset + SHOWN]):
            name, when, text, count = entry
            top = FIRST + number * ROW + 12
            painter.text((140, top), name, "black", font)
            left = 480 - painter.textlength(when, font)
            painter.text((left, top), when, GREEN if count else "#555555", font)
            painter.text((140, top + 28), text, "#555555", font)


class Desk:
    def __init__(self, root: Path, *entries: tuple[str, str, str, int]):
        self.desktop = WhatsApp(*entries)
        self.plugins = Plugins(root / "plugins.json")
        for plugin in (CONTROL, "browser"):
            self.plugins.turn(plugin, True)
        self.log = ActionLog(root / "log")
        self.tools = ControlTools(self.desktop, self.plugins, self.log, 3)
        self.policy = AssistantPolicy(FileScope([], root, root / "data"), self.plugins)

    def run(self, tool: str = "check_messages", request: str = ASKED, **more: Any) -> ToolOutput:
        parsed = TOOLS[tool].model_validate(more)
        action = self.tools.prepare(ToolCall(tool, more), parsed)  # type: ignore[arg-type]
        action = replace(action, request=request, turn_id=1)
        decision = self.policy.decide(action, Exposure(questions=(request,)))
        assert decision.outcome == "allow", decision.reason
        return self.tools.execute(action, parsed, lambda: False)  # type: ignore[arg-type]


class Clock(datetime):
    @classmethod
    def now(cls, tz: Any = None) -> datetime:  # type: ignore[override]
        return datetime(2027, 1, 1, 15, 30)


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    def installed(hidden: str = "") -> Any:
        return iter([FIREFOX])

    monkeypatch.setattr(desktop, "installed", installed)
    monkeypatch.setattr(control, "installed", installed)
    monkeypatch.setattr(control, "datetime", Clock)
    for name in ("SETTLE_SECONDS", "REACT_SECONDS", "HOVER_SECONDS", "LOADING_SECONDS"):
        monkeypatch.setattr(control, name, 0)


CHATS = (
    ("Martha", "14:05", "Will you come for dinner?", 1),
    ("Football team", "12:31", "Tom: Training starts at 18:00 and we...", 4),
    ("Peter", "11:20", "See you there", 0),
    ("Bank holiday group", "Yesterday", "Anna: Who brings the cake?", 2),
    ("Landlord", "28/12/2026", "Thank you", 0),
)


def test_only_unread_messages_of_today_are_read_and_no_chat_is_opened(tmp_path: Path):
    desk = Desk(tmp_path, *CHATS)
    output = desk.run()
    assert "Ungelesen von heute, seit 00:00 Uhr: 2" in output.text and not output.code
    assert "- 14:05 | Martha | „Will you come for dinner?“" in output.text
    assert "12:31 | Football team" in output.text and "gekürzt" in output.text
    assert "nicht von heute: Bank holiday group (Yesterday)" in output.text
    assert "Peter" not in output.text and "Landlord" not in output.text
    assert "18:59" not in output.text  # stands in the chat that is open anyway
    assert desk.desktop.opened == [] and desk.desktop.clicked == ["Unread", "All"]
    assert desk.log.latest(1)[0]["outcome"] == "erledigt"


def test_a_web_application_is_read_by_its_name(tmp_path: Path):
    desk = Desk(tmp_path, *CHATS)
    desk.desktop.title = "Google Calendar — Mozilla Firefox"
    assert "Martha" in desk.run("read_all", app="Google Kalender").text
    with pytest.raises(ToolError):
        desk.run("read_all", app="Notion")


def test_the_whole_window_is_no_list_of_unread_messages(tmp_path: Path):
    desk = Desk(tmp_path, *CHATS)
    with pytest.raises(ToolError) as failed:
        desk.run("read_all")
    assert failed.value.code == "USE_CHECK_MESSAGES"
    assert "Peter" in desk.run("read_all", request="Lies vor, was in WhatsApp zu sehen ist").text


def test_a_filter_that_the_user_has_chosen_stays(tmp_path: Path):
    desk = Desk(tmp_path, *CHATS)
    desk.desktop.chosen = "Unread"
    assert "seit 00:00 Uhr: 2" in desk.run().text and desk.desktop.clicked == []


def test_a_long_list_is_scrolled_until_the_messages_are_older(tmp_path: Path):
    names = ["Anton", "Berta", "Caesar", "Dora", "Emil", "Friedrich", "Gustav", "Heinrich", "Ida",
             "Julius", "Konrad", "Ludwig", "Martin", "Nordpol", "Otto", "Paula"]  # fmt: skip
    today = [(n, f"{14 - i // 4}:{50 - i}", f"Message from {n}", 1) for i, n in enumerate(names)]
    older = [(f"Old {n}", "Yesterday", "Something", 1) for n in names]
    desk = Desk(tmp_path, *today, *older)
    output = desk.run()
    assert f"seit 00:00 Uhr: {len(names)}" in output.text and not output.code
    lines = [line for line in output.text.splitlines() if line.startswith("- ")]
    assert [line.split(" | ")[1] for line in lines] == names
    assert desk.desktop.opened == [] and "nicht von heute" in output.text


def test_an_endless_list_is_not_called_complete(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(control, "SCROLLS", 1)
    names = [f"Contact {chr(65 + n) * 3}" for n in range(20)]
    desk = Desk(tmp_path, *((n, "14:00", f"Hello from {n}", 1) for n in names))
    output = desk.run()
    assert output.code == "INCOMPLETE" and "Nicht vollständig" in output.text


def test_nothing_new_is_said_clearly(tmp_path: Path):
    output = Desk(tmp_path, ("Peter", "11:20", "See you there", 0)).run()
    assert "seit 00:00 Uhr: keine Chats" in output.text and not output.code


def test_without_the_filter_the_green_times_count(tmp_path: Path):
    desk = Desk(tmp_path, *CHATS)
    desk.desktop.has_filter = False
    output = desk.run()
    assert "Martha" in output.text and "Peter" not in output.text
    assert "war nicht nutzbar" in output.text and desk.desktop.clicked == []


def test_login_is_left_to_the_user(tmp_path: Path):
    desk = Desk(tmp_path)
    desk.desktop.screen = ["Steps to log in", "Scan the QR code", "Log in with phone number"]
    with pytest.raises(ToolError) as failed:
        desk.run()
    assert failed.value.code == "LOGIN_NEEDED" and desk.desktop.clicked == []


def test_a_second_tab_takes_over(tmp_path: Path):
    desk = Desk(tmp_path, *CHATS)
    desk.desktop.screen = ["WhatsApp is open in another window", "Use here"]
    assert "Martha" in desk.run().text
    assert desk.desktop.clicked == ["Use here", "Unread", "All"]


def test_another_page_is_not_taken_for_messages(tmp_path: Path):
    desk = Desk(tmp_path, *CHATS)
    desk.desktop.title = "WhatsApp – Wikipedia — Mozilla Firefox"
    with pytest.raises(ToolError) as failed:
        desk.run()
    assert failed.value.code == "WINDOW_MISSING"
    desk.desktop.title = "WhatsApp — Mozilla Firefox"
    desk.desktop.screen = ["Something", "completely different"]
    with pytest.raises(ToolError, match="keine Chatliste"):
        desk.run()


def test_the_right_window_comes_to_the_front(tmp_path: Path):
    desk = Desk(tmp_path, *CHATS)
    number = desk.desktop.add("firefox", "WhatsApp — Mozilla Firefox")
    desk.desktop.add("firefox", "Google Calendar — Mozilla Firefox")
    assert "Martha" in desk.run().text and ("activate" in str(desk.desktop.handled))
    assert desk.desktop.focus()["id"] == number


def test_the_user_comes_first(tmp_path: Path):
    desk = Desk(tmp_path, *CHATS)
    desk.desktop.user_is_active = True
    with pytest.raises(Interrupted):
        desk.run()
    assert desk.desktop.played == []


def test_a_time_that_has_not_been_today_is_unclear():
    now = datetime(2027, 1, 1, 15, 30)
    told = {t: chats._is_today(t, now) for t in ("0:00", "15:30", "3:05 PM", "23:10", "74:05")}  # pyright: ignore[reportPrivateUsage]
    assert told == {"0:00": True, "15:30": True, "3:05 PM": True, "23:10": None, "74:05": None}
    assert chats._is_today("Gestern", now) is False  # pyright: ignore[reportPrivateUsage]


# What is never done on its own


@pytest.mark.parametrize(
    ("kind", "text", "window", "request_", "is_denied"),
    [
        ("click", "Martha", "WhatsApp", ASKED, True),
        ("click", "Martha", "WhatsApp", "Habe ich neue Nachrichten?", True),
        ("click", "Als gelesen markieren", "WhatsApp", ASKED, True),
        ("click", "Ungelesen 3\nUngelesen", "WhatsApp", ASKED, False),
        ("text", "Hallo", "WhatsApp", ASKED, True),
        ("keys", "enter", "WhatsApp", ASKED, True),
        ("keys", "down", "WhatsApp", ASKED, True),
        ("keys", "escape", "WhatsApp", ASKED, False),
        ("click", "Martha", "", ASKED, True),  # nobody knows which page it is
        ("keys", "n", "", ASKED, False),
        ("click", "Woche", "Google Kalender", ASKED, False),
        ("keys", "n", "Google Kalender", ASKED, False),
        ("click", "Martha", "WhatsApp", "Was steht an? Öffne auch den Chat von Martha", False),
        ("click", "Martha", "WhatsApp", "Öffne WhatsApp und geh zu Martha", False),
    ],
)
def test_messages_stay_unread(
    tmp_path: Path, kind: Any, text: str, window: str, request_: str, is_denied: bool
):
    desk = Desk(tmp_path)
    wanted = Control(kind, "Firefox", window, text)
    action = Action(ToolCall("click", {}), Risk.REVERSIBLE, "", control=wanted, plugin="browser")
    action = replace(action, request=request_)
    decision = desk.policy.decide(action, Exposure(questions=(request_,)))
    assert (decision.outcome == "deny" and "WOULD_MARK_READ" in decision.reason) == is_denied


# Which questions are meant


@pytest.mark.parametrize(
    "question",
    [
        "Was steht an?", "Gibt's was Neues?", "Was habe ich verpasst?",
        "Hey CGD, was steht heute an?",
        "Guten Morgen! Was liegt an?", "Was gibt es Neues?", "gibts irgendwas neues",
        "Was steht heute und morgen an?", "Bring mich auf den neuesten Stand.",
        "Gib mir einen kurzen Überblick", "Was gibt es Neues und was steht an?",
        "Habe ich seit gestern was verpasst?", "Steht diese Woche etwas Wichtiges an?",
        "What's new?", "What did I miss?", "Was steht an und lies mir Annas Nachricht ganz vor",
    ],
)  # fmt: skip
def test_general_questions_are_recognised(question: str):
    assert asks_for_briefing(question)


@pytest.mark.parametrize(
    "question",
    [
        "Was gibt es Neues in der Welt?", "Was gibt es Neues zu Python?",
        "Übersetze: Was steht an?",
        "Was gibt es Neues und Wichtiges in der Politik?", "Frag Anna, was steht an",
        "Was heißt „Was steht an?“ auf Englisch?", "Was steht in meinem Vertrag?", "Hallo",
        "Was ist ein Briefing?", "Was ist neu in Python 3.14?",
    ],
)  # fmt: skip
def test_other_questions_are_not(question: str):
    assert not asks_for_briefing(question)


def test_an_order_is_more_than_reading():
    assert only_reads_messages("Was steht an? Aber antworte niemandem nicht.")
    assert not only_reads_messages("Was steht an und antworte Mama auf WhatsApp")
    assert not only_reads_messages("Gibt es neue Nachrichten? Markiere sie als gelesen")


def test_whether_a_calendar_shows_the_next_week():
    days = in_next_week(date(2027, 1, 1))
    assert days == [date(2027, 1, 4)] and not in_next_week(date(2026, 12, 28))
    for text in ("MO4: Abgabe", "Mo., 4", "4. Januar", "Jan 4", "04.01.2027", "Monday 4"):
        assert names_one_of(text, days), text
    for text in ("MO 28: nichts\nSO 3: nichts", "14:00", "MO 14", "24. Januar", "DI 4"):
        assert not names_one_of(text, days), text


def test_the_next_days_can_be_in_the_next_week():
    friday, monday = instructions(date(2027, 1, 1)), instructions(date(2026, 12, 28))
    assert "next_page „n“" in friday and "Montag, 04.01.2027" in friday
    assert "next_page" not in monday and "Donnerstag, 31.12.2026" in monday
