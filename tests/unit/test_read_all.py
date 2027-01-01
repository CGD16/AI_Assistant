"""Reading a whole window by scrolling, and finding what is not in the view."""

import io
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest
from clicking import complete
from PIL import Image, ImageDraw, ImageFont

from cgd.domain.claims import asks_to_look, is_unfinished
from cgd.domain.errors import Interrupted, ToolError
from cgd.domain.models import Action, Exposure, Origin, Step, StepState, ToolCall, ToolOutput
from cgd.orchestrator.context import step_messages
from cgd.policy.engine import AssistantPolicy
from cgd.policy.files import FileScope
from cgd.policy.plugins import CONTROL, Plugins
from cgd.tools import control, desktop
from cgd.tools.action_log import ActionLog
from cgd.tools.control import ControlTools
from cgd.tools.desktop import App
from cgd.tools.fake_desktop import FakeDesktop
from cgd.tools.reading import Collection, is_expander, moved, rows
from cgd.tools.registry import TOOLS
from cgd.tools.screen import Item, View, read

NAMES = [
    "Fruehstueck", "Schwimmen", "Vorlesung", "Mittagessen", "Bibliothek", "Zahnarzt", "Einkaufen",
    "Telefonat", "Abendessen", "Konzert", "Spaziergang", "Schlafenszeit", "Nachtzug", "Wecker",
    "Gymnastik", "Zeitung", "Werkstatt", "Garten", "Postamt", "Museum", "Friseur", "Training",
]  # fmt: skip
DAYS = ["MO 28", "DI 29", "MI 30", "DO 31", "FR 01"]
SHOWN = 5  # rows that fit into the window


class Desk:
    """A window with more rows than fit. One notch of the wheel is one row."""

    def __init__(self, root: Path, lines: list[str], offset: int = 0):
        self.lines, self.offset = lines, offset
        self.desktop = FakeDesktop([], "org.gnome.Calendar", "Kalender")
        self.desktop.on_play = self.play
        self.on_click: Callable[[int], None] = lambda row: None
        plugins = Plugins(root / "plugins.json")
        for plugin in (CONTROL, "calendar"):
            plugins.turn(plugin, True)
        self.log = ActionLog(root / "actions.jsonl")
        self.tools = ControlTools(self.desktop, plugins, self.log, 3)
        self.policy = AssistantPolicy(FileScope([], root, root / "data"), plugins)
        self.turn, self.pointer = 1, 0.0
        self.show()

    def show(self) -> None:
        self.desktop.texts = self.lines[self.offset : self.offset + SHOWN]

    def play(self, events: list[list[Any]]) -> None:
        way = sum(event[2] for event in events if event[0] == "scroll")
        self.offset = max(0, min(self.offset + way, len(self.lines) - SHOWN))
        for event in events:
            if event[0] == "move":
                self.pointer = event[2] * 500
            elif event == ["button", control.LEFT, 1]:
                self.on_click(self.offset + round((self.pointer - 55) / 90))
        self.show()

    def prepare(self, tool: str, /, **arguments: Any) -> Action:
        arguments = complete(self.tools, tool, arguments)
        action = self.tools.prepare(
            ToolCall(tool, arguments),
            TOOLS[tool].model_validate(arguments),  # type: ignore[arg-type]
        )
        assert self.policy.decide(action, Exposure()).outcome == "allow"
        return replace(action, turn_id=self.turn)

    def run(self, tool: str, /, **arguments: Any) -> ToolOutput:
        arguments = complete(self.tools, tool, arguments)
        parsed = TOOLS[tool].model_validate(arguments)
        return self.tools.execute(self.prepare(tool, **arguments), parsed, lambda: False)  # type: ignore[arg-type]

    def wheel_turns(self) -> int:
        return sum(event[0] == "scroll" for event in self.desktop.played)

    def clicks(self) -> int:
        return self.desktop.played.count(["button", control.LEFT, 1])


class Spring(datetime):
    """A day on which no head of the calendars here is close."""

    @classmethod
    def now(cls, tz: Any = None) -> datetime:  # type: ignore[override]
        return datetime(2027, 4, 15, 12)


def calendar() -> App:
    kinds = frozenset({"Calendar"})
    file = Path("/a/org.gnome.Calendar.desktop")
    return App(file, "Kalender", frozenset({"kalender"}), kinds, "gnome-calendar")


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    def installed(hidden: str = "") -> Any:
        return iter([calendar()])

    monkeypatch.setattr(desktop, "installed", installed)
    names = ("SETTLE_SECONDS", "REACT_SECONDS", "HOVER_SECONDS", "LOADING_SECONDS")
    for name in names:
        monkeypatch.setattr(control, name, 0)
    monkeypatch.setattr(control, "datetime", Spring)


def found_in(text: str) -> list[str]:
    """The names in the order in which they were read, each time they appear."""
    return [name for line in text.splitlines()[2:] for name in NAMES if name in line]


def test_everything_is_read_once_and_in_order(tmp_path: Path):
    desk = Desk(tmp_path, NAMES[:16])
    output = desk.run("read_all")
    assert found_in(output.text) == NAMES[:16]
    assert "Gelesen vom Anfang bis zum Ende" in output.text and not output.code
    assert output.origin is Origin.SCREEN and len(output.images) == 1
    assert desk.log.latest(1)[0]["outcome"] == "erledigt"


def test_what_is_above_comes_first(tmp_path: Path):
    """A calendar opens at the current time, but the day has begun before."""
    desk = Desk(tmp_path, NAMES[:16], offset=6)
    text = desk.run("read_all", app="Kalender").text
    assert found_in(text) == NAMES[:16] and "vom Anfang" in text
    desk = Desk(tmp_path, NAMES[:16], offset=6)
    text = desk.run("read_all", from_here=True).text
    assert found_in(text) == NAMES[6:16] and "ab der ersten gelesenen Stelle" in text


def test_what_fits_needs_no_long_search(tmp_path: Path):
    desk = Desk(tmp_path, NAMES[:4])
    output = desk.run("read_all")
    assert found_in(output.text) == NAMES[:4] and not output.code
    assert "2-mal gescrollt" in output.text


def test_an_endless_list_ends_after_ten_steps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(control, "MOST_NOTCHES", 1)
    monkeypatch.setattr(control, "NOTCHES", 1)
    desk = Desk(tmp_path, NAMES)
    output = desk.run("read_all", from_here=True)
    assert output.code == "INCOMPLETE" and "Nicht vollständig: Nach 10 Schritten" in output.text
    assert desk.wheel_turns() == 10 and found_in(output.text) == NAMES[:15]
    with pytest.raises(ToolError) as failed:
        desk.run("read_all", from_here=True)
    assert failed.value.code == "SCROLL_LIMIT" and desk.wheel_turns() == 10
    desk.turn = 2  # the next question begins anew
    assert not desk.run("read_all", from_here=True).code


def test_it_stops_where_the_goal_is_and_a_click_follows(tmp_path: Path):
    desk = Desk(tmp_path, NAMES)
    output = desk.run("read_all", until="Konzert")
    assert "„Konzert“ ist jetzt zu sehen" in output.text and "[1]" in output.text
    clicked: list[int] = []
    desk.on_click = clicked.append
    desk.run("click", target="Konzert")
    assert [desk.lines[row] for row in clicked] == ["Konzert"]


def test_a_goal_that_is_not_there_is_named(tmp_path: Path):
    desk = Desk(tmp_path, NAMES[:12])
    output = desk.run("read_all", until="Steuererklaerung")
    assert "wurde nicht gefunden" in output.text and found_in(output.text) == NAMES[:12]


def test_folded_parts_are_opened_but_nothing_else(tmp_path: Path):
    lines = ["Mehr anzeigen loeschen", *NAMES[:3], "Mehr anzeigen", *NAMES[6:12]]
    desk = Desk(tmp_path, lines)

    def unfold(row: int) -> None:
        assert desk.lines[row] == "Mehr anzeigen"
        desk.lines[row : row + 1] = NAMES[3:6]

    desk.on_click = unfold
    output = desk.run("read_all")
    assert desk.clicks() == 1 and "1-mal aufgeklappt" in output.text
    assert sorted(found_in(output.text)) == sorted(NAMES[:12])


def test_scrolling_that_turns_the_page_is_taken_back(tmp_path: Path):
    """In the month view of a calendar, the wheel changes the month."""
    desk = Desk(tmp_path, NAMES)
    months = [NAMES[n : n + 3] for n in range(0, 21, 3)]
    desk.offset = 1

    def turn(events: list[list[Any]]) -> None:
        desk.offset += sum(event[2] for event in events if event[0] == "scroll")
        desk.desktop.texts = months[desk.offset % 7]

    desk.desktop.on_play = turn
    turn([])
    output = desk.run("read_all")
    assert "blättert hier zu etwas anderem um" in output.text and output.code == "INCOMPLETE"
    assert desk.offset == 1 and found_in(output.text) == months[1]


def test_the_user_and_confidential_windows_end_it(tmp_path: Path):
    desk = Desk(tmp_path, NAMES)
    play = desk.play

    def becomes_private(events: list[list[Any]]) -> None:
        play(events)
        desk.desktop.title = "Sparkasse – Online-Banking"

    desk.desktop.on_play = becomes_private
    output = desk.run("read_all")
    assert output.code == "INCOMPLETE" and "Bank" in output.text
    assert set(found_in(output.text)) == set(NAMES[:5])
    desk.desktop.title, desk.desktop.on_play = "Kalender", play
    desk.desktop.user_is_active = True
    with pytest.raises(Interrupted):
        desk.run("read_all", until="Museum")


def test_a_misread_day_does_not_move_the_others(tmp_path: Path):
    def item(text: str, left: int, top: int) -> Item:
        return Item(text, left, top, left + 60, top + 20)

    names = ["MO 28", "D129", "MI 30", "DO 31", "FR 1", "SA2?x", "SO 3"]
    week = [item(name, 80 + 185 * n, 100) for n, name in enumerate(names)]
    events = [
        item("Schwimmen", 265, 300),
        item("Silvester", 635, 300),
        item("Einkaufen", 1005, 400),
    ]
    found = Collection(1400, date(2026, 12, 31))
    found.add([item("Heute", 80, 30), *week, *events], 0)
    lines = found.text.splitlines()
    assert "DI 29 (vorbei): Schwimmen" in lines  # follows from the day after it
    assert "DO 31 (heute): Silvester" in lines and "FR 1 (morgen): kein Eintrag erkannt" in lines
    assert "SA 2: Einkaufen" in lines
    assert "MO 28 (vorbei): kein Eintrag erkannt" in lines and lines[-1] == "Heute"


@pytest.mark.parametrize("turns", [True, False])
def test_the_next_week_of_a_calendar_is_read_in_one_go(tmp_path: Path, turns: bool):
    desk = Desk(tmp_path, [])
    weeks = [(("MO 28", "DI 29", "MI 30"), "Zahnarzt"), (("MO 4", "DI 5", "MI 6"), "Museum")]
    shown = 0

    def frame() -> bytes:
        image = Image.new("RGB", (900, 500), "white")
        painter, font = ImageDraw.Draw(image), ImageFont.load_default(26)
        days, entry = weeks[shown]
        for number, day in enumerate(days):
            painter.text((60 + 280 * number, 40), day, "black", font)
        painter.text((340, 200), entry, "black", font)
        data = io.BytesIO()
        image.save(data, "PNG")
        return data.getvalue()

    def play(events: list[list[Any]]) -> None:
        nonlocal shown
        if ["key", ord("n"), 1] in events and turns:
            shown = 1

    desk.desktop.frame, desk.desktop.on_play = frame, play
    output = desk.run("read_all", next_page="n")
    first, _, second = output.text.partition("Nächste Seite")
    assert "DI29: Zahnarzt" in first.replace("DI 29", "DI29")
    assert ("Museum" in second and "DI5: Museum" in second.replace("DI 5", "DI5")) == turns
    assert ("ohne Wirkung" in second and output.code == "INCOMPLETE") != turns


def test_only_a_calendar_is_turned(tmp_path: Path):
    desk = Desk(tmp_path, NAMES[:4])
    assert "kein Kalender" in desk.run("read_all", next_page="n").text
    assert ["key", ord("n"), 1] not in desk.desktop.played


# Finding what to click


def test_the_same_missing_target_is_not_tried_twice(tmp_path: Path):
    desk = Desk(tmp_path, NAMES)
    desk.run("look_at_screen")
    codes: list[str] = []
    for _ in range(2):
        with pytest.raises(ToolError, match="read_all") as failed:
            desk.prepare("click", target="Museum")
        codes.append(failed.value.code)
    assert codes == ["TARGET_NOT_FOUND", "REPEAT_BLOCKED"]
    desk.run("look_at_screen")
    with pytest.raises(ToolError) as failed:
        desk.prepare("click", target="Museum")
    assert failed.value.code == "TARGET_NOT_FOUND"


def test_a_small_date_is_found_on_a_second_look(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    desk = Desk(tmp_path, NAMES)

    def reads(image: Image.Image, grant: Any = None, *, thorough: bool = False) -> View:
        items = [Item("MI 30", 60, 40, 120, 60)]
        return View(image, (*items, Item("DO 31", 260, 40, 320, 60)) if thorough else tuple(items))

    monkeypatch.setattr(control, "read", reads)
    desk.run("look_at_screen")
    assert "DO 31" in desk.prepare("click", target="31").title


def test_a_single_digit_is_a_day():
    items = (Item("SA 2", 0, 0, 9, 9), Item("12", 0, 20, 9, 29), Item("s", 0, 40, 9, 49))
    view = View(Image.new("RGB", (100, 100)), items)
    assert view.find("2") == [items[0]] and view.find("s") == []


def test_a_misread_letter_or_a_symbol_is_found_but_no_other_number():
    texts = ["Titel hinzuf&gen", ">", "Montag, 30. November"]
    items = tuple(Item(text, 0, 20 * n, 9, 20 * n + 9) for n, text in enumerate(texts))
    view = View(Image.new("RGB", (100, 100)), items)
    assert view.find("Titel hinzufügen") == [items[0]] and view.find(">") == [items[1]]
    assert view.find("Montag, 31. November") == []


def test_a_short_number_means_a_whole_word():
    items = (Item("DO 31", 0, 0, 9, 9), Item("2031", 0, 20, 9, 29))
    view = View(Image.new("RGB", (50, 50)), items)
    assert [i.text for i in view.find("31")] == ["DO 31"]


def test_a_calendar_on_a_large_dark_screen_is_read_better_the_second_time():
    image = Image.new("RGB", (3840, 2160), "#222226")
    painter, font = ImageDraw.Draw(image), ImageFont.load_default(22)
    days = ["MO 28", "DI 29", "MI 30", "DO 31", "FR 01", "SA 02", "SO 03"]
    for number, day in enumerate(days):
        painter.text((700 + number * 440, 150), day, "#eeeeee", font)

    def seen(thorough: bool) -> int:
        view = read(image, thorough=thorough)
        return sum(bool(view.find(day)) for day in days)

    assert seen(True) >= max(5, seen(False))


# Putting views together


def column(*texts: str, top: int = 0, left: int = 0) -> list[Item]:
    places = [top + n * 50 for n in range(len(texts))]
    return [Item(t, left, y, left + 80, y + 20) for t, y in zip(texts, places, strict=True)]


def test_distances_ignore_headers_and_repeated_texts():
    header = column("Kalender", "Woche", left=500)
    before = [*header, *column("a1", "b2", "c3", "d4")]
    assert moved(before, [*header, *column("c3", "d4", "e5", "f6")]) == 96  # two rows, in steps
    assert moved(before, before) == 0
    same = column(*["Antworten"] * 6)
    assert moved(same, same) == 0
    assert moved(before, column("x9", "y8", "z7")) is None


@pytest.mark.parametrize("shift", [0, 8, -90])
def test_a_calendar_is_told_by_day(shift: int):
    """The entries begin below the name of the day, or further left if it is centred."""
    days = [Item(t, 300 + n * 200, 5, 350 + n * 200, 25) for n, t in enumerate(DAYS)]

    def entry(text: str, day: int, top: int) -> Item:
        left = 300 + day * 200 + shift
        return Item(text, left, top, left + 90, top + 20)

    clocks = [Item(f"{h:02}:00", 20, h * 50, 70, h * 50 + 20) for h in range(6, 10)]
    items = [entry("Schwimmen", 3, 400), entry("Vorlesung", 0, 450), entry("Vorlesung", 2, 450)]
    items += [entry("Ausruhen", 3, 325), entry("Mensa", 1, 400)]
    collection = Collection(1200)
    collection.add([*days, *clocks, *items], 0)
    lines = collection.text.splitlines()
    assert "DO 31: 06:00 Ausruhen; 08:00 Schwimmen" in lines
    assert "MI 30: 09:00 Vorlesung" in lines and "FR 01: kein Eintrag erkannt" in lines


def test_columns_keep_their_position():
    items = [*column("06:00"), *column("Plane den Tag", left=400), *column("Ausruhen", left=800)]
    assert [[i.text for i in row] for row in rows(items)] == [
        ["06:00", "Plane den Tag", "Ausruhen"]
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Mehr anzeigen", True), ("Show more", True), ("+3 weitere", True), ("▸ Aufklappen", True),
        ("Weiterlesen", False), ("Alle löschen", False), ("Mehr kaufen", False), ("3", False),
    ],
)  # fmt: skip
def test_only_harmless_labels_are_opened(text: str, expected: bool):
    assert is_expander(text) is expected


# What the model keeps, and when it may ask


def test_what_was_read_stays_while_other_views_follow():
    def step(number: int, name: str) -> Step:
        result = f"{name} fertig\nInhalt {number}"
        return Step(
            number, number, "", ToolCall(name, {}), StepState.OK, result=result,
            origin=Origin.SCREEN, images=(b"x",),
        )  # fmt: skip

    steps = [step(1, "look_at_screen"), step(2, "read_all"), step(3, "click")]
    told = [m for m in step_messages(steps) if m.role == "tool"]
    assert ["Inhalt" in m.content for m in told] == [False, True, True]
    assert [len(m.images) for m in told] == [0, 0, 1]


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("Möchtest du, dass ich nach unten scrolle, um weitere Termine zu sehen?", True),
        ("Soll ich den Rest auch noch lesen?", True),
        ("Wenn du möchtest, kann ich weiter nach unten scrollen.", True),
        ("Soll ich die Nachricht an Anna senden und dann weiterlesen?", False),
        ("Soll ich die alten Einträge suchen und löschen?", False),
        ("Möchtest du, dass ich calendar.google.com öffne?", False),
        ("Morgen hast du drei Termine.", False),
    ],
)
def test_questions_that_need_no_answer(answer: str, expected: bool):
    assert asks_to_look(answer) is expected


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("Die anderen Termine sehe ich nicht vollständig.", True),
        ("Der Kalender geht weiter nach unten.", True),
        ("Der Text ist unten abgeschnitten.", True),
        ("Das sind alle Termine für morgen.", False),
    ],
)
def test_answers_that_admit_a_gap(answer: str, expected: bool):
    assert is_unfinished(answer) is expected
