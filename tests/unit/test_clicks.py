"""Clicks that really arrive, and no endless repeating of those that have no effect."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from clicking import complete
from PIL import Image, ImageDraw
from pydantic import ValidationError

from cgd.domain.claims import only_describes, tells_contents
from cgd.domain.errors import Interrupted, ToolError
from cgd.domain.models import Action, Exposure, ToolCall, ToolOutput
from cgd.domain.orders import resumes
from cgd.policy.engine import AssistantPolicy
from cgd.policy.files import FileScope
from cgd.policy.plugins import CONTROL, Plugins
from cgd.tools import control
from cgd.tools.action_log import ActionLog
from cgd.tools.control import ControlTools
from cgd.tools.effects import has_reacted
from cgd.tools.fake_desktop import FakeDesktop
from cgd.tools.registry import TOOLS
from cgd.tools.screen import Item, View

SUBJECT = "The US Struck Cuba"
MAILS = [f"{SUBJECT}               20:45", "Zeteo Weekly News               19:30"]


class Desk:
    def __init__(self, root: Path):
        self.desktop = FakeDesktop(list(MAILS), "firefox", "Posteingang")
        plugins = Plugins(root / "plugins.json")
        plugins.turn(CONTROL, True)
        self.log = ActionLog(root / "actions.jsonl")
        self.tools = ControlTools(self.desktop, plugins, self.log, 3)
        self.policy = AssistantPolicy(FileScope([], root, root / "data"), plugins)
        self.turn, self.resumes = 1, False

    def prepare(self, tool: str, /, **arguments: Any) -> Action:
        arguments = complete(self.tools, tool, arguments)
        call = ToolCall(tool, arguments)
        action = self.tools.prepare(call, TOOLS[tool].model_validate(arguments))  # type: ignore[arg-type]
        return replace(action, turn_id=self.turn, resumes=self.resumes)

    def run(self, tool: str, /, **arguments: Any) -> ToolOutput:
        arguments = complete(self.tools, tool, arguments)
        parsed = TOOLS[tool].model_validate(arguments)
        return self.tools.execute(self.prepare(tool, **arguments), parsed, lambda: False)  # type: ignore[arg-type]

    def clicks(self) -> int:
        return self.desktop.played.count(["button", control.LEFT, 1])

    def on_click(self, work: Callable[[], None]) -> None:
        def played(events: list[list[Any]]) -> None:
            if ["button", control.LEFT, 1] in events:
                work()

        self.desktop.on_play = played


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Desk:
    for name in ("SETTLE_SECONDS", "REACT_SECONDS", "HOVER_SECONDS"):
        monkeypatch.setattr(control, name, 0)
    return Desk(tmp_path)


# Where to click


@pytest.mark.parametrize("arguments", [{"x": 5}, {"y": 5, "target": "Senden"}])
def test_a_click_without_a_place_is_refused(desk: Desk, arguments: dict[str, Any]):
    desk.run("look_at_screen")
    with pytest.raises(ToolError, match="Nicht geklickt") as failed:
        desk.prepare("click", **arguments)
    assert failed.value.code == "INVALID_ARGUMENTS"
    with pytest.raises(ToolError, match="nur eins"):
        desk.prepare("click", number=1, x=5, y=5)
    for given in ({"number": 1}, {"target": SUBJECT}, {"number": 1, "view": 1, "goal": "Mail"}):
        with pytest.raises(ValidationError):
            TOOLS["click"].model_validate(given)


def test_the_text_alone_is_enough(desk: Desk):
    desk.run("look_at_screen")
    action = desk.prepare("click", target=SUBJECT)
    assert SUBJECT in action.title
    with pytest.raises(ToolError) as failed:
        desk.prepare("click", target="Papierkorb")
    assert failed.value.code == "TARGET_NOT_FOUND"


def test_a_single_letter_is_no_target(desk: Desk):
    desk.run("look_at_screen")
    assert refused(desk, target="s") == "INVALID_ARGUMENTS"


def test_an_outdated_number_does_not_hit_something_else(desk: Desk):
    desk.run("look_at_screen")
    first = desk.prepare("click", target=SUBJECT)
    assert first.control and first.control.is_entry
    with pytest.raises(ToolError, match="Dort steht") as failed:
        desk.prepare("click", number=3, target=SUBJECT)
    assert failed.value.code == "TARGET_MISMATCH" and "[1]" in str(failed.value)


def test_several_places_with_the_same_text(desk: Desk):
    desk.desktop.texts = ["Antworten", "Antworten"]
    desk.run("look_at_screen")
    with pytest.raises(ToolError, match=r"\[1\] Antworten, \[2\] Antworten") as failed:
        desk.prepare("click", target="Antworten")
    assert failed.value.code == "TARGET_AMBIGUOUS"


def refused(desk: Desk, **arguments: Any) -> str:
    before = desk.clicks()
    with pytest.raises(ToolError) as failed:
        desk.run("click", **arguments)
    assert desk.clicks() == before, "nothing was clicked"
    return failed.value.code


def test_a_number_is_bound_to_its_view(desk: Desk):
    assert "Ansicht 1 " in desk.run("look_at_screen").text
    assert "Ansicht 2 " in desk.run("look_at_screen").text
    assert refused(desk, view=1, number=1, target=SUBJECT) == "STALE_VIEW"
    assert refused(desk, view=1, x=100, y=100, target="Symbol") == "STALE_VIEW", "places as well"
    assert refused(desk, number=403, target=SUBJECT) == "INVALID_NUMBER"
    assert refused(desk, number=2, target="Speichern") == "TARGET_MISMATCH", "also if it is nowhere"


def test_after_a_change_only_a_fresh_view_counts(desk: Desk):
    desk.run("look_at_screen")
    action = desk.prepare("click", target=SUBJECT)
    desk.desktop.texts = ["██████████", "MEZ"]
    parsed = TOOLS["click"].model_validate(dict(action.call.arguments))
    output = desk.tools.execute(action, parsed, lambda: False)  # type: ignore[arg-type]
    assert output.code == "SCREEN_CHANGED" and output.is_failed and "MEZ" not in output.text
    assert refused(desk, number=1) == "LOOK_FIRST" and not desk.clicks()


def test_mere_labels_are_not_clicked(desk: Desk):
    desk.desktop.texts = ["MEZ", "Speichern"]
    desk.run("look_at_screen")
    assert refused(desk, target="MEZ", goal="Endzeit ändern") == "NOT_CLICKABLE"
    frame = desk.desktop.frame

    def highlighted() -> bytes:
        """What lights up under the pointer is a control, for example a choice of time zones."""
        if desk.desktop.played:
            desk.desktop.texts = ["MEZ ████", "Speichern"]
        return frame()

    desk.desktop.played.clear()
    desk.run("look_at_screen")
    desk.desktop.frame = highlighted
    desk.run("click", target="MEZ", goal="Zeitzone wählen")
    assert desk.clicks() == 1


def test_a_step_gets_three_clicks(desk: Desk):
    """Each of them changes something, but never what is wanted."""
    desk.desktop.texts = ["Uhrzeit wählen", "Seite 0"]
    desk.run("look_at_screen")

    def next_page() -> None:
        desk.desktop.texts[1] = f"Seite {desk.clicks()} " + "█" * desk.clicks()

    desk.on_click(next_page)
    for _ in range(3):
        assert not desk.run("click", target="Uhrzeit wählen", goal="Endzeit ändern").is_failed
    assert refused(desk, target="Uhrzeit wählen", goal="Die Endzeit ändern") == "GOAL_LIMIT"
    desk.run("click", target="Uhrzeit wählen", goal="Beginn einstellen")
    desk.turn = 2
    desk.run("click", target="Uhrzeit wählen", goal="Endzeit ändern")


@pytest.mark.parametrize("after", [["Termin gespeichert", "Kalender"], ["Kalender", "Januar"]])
def test_saving_ends_the_editing(desk: Desk, after: list[str]):
    desk.desktop.texts = ["Titel eingeben", "Speichern"]
    desk.run("look_at_screen")
    texts = iter([["Titel eingeben ████████", "Speichern"], after, after])
    desk.on_click(lambda: setattr(desk.desktop, "texts", list(next(texts))))
    assert not desk.run("click", target="Titel eingeben", goal="Titel ändern").code
    output = desk.run("click", target="Speichern", goal="Termin speichern")
    assert output.code == "SAVED" and not output.is_failed
    assert refused(desk, target="Kalender", goal="Termin speichern") == "LOOK_FIRST"
    desk.run("look_at_screen")
    assert refused(desk, target="Kalender", goal="Titel ändern") == "ALREADY_SAVED"
    # The user may have asked for another one.
    assert desk.prepare("click", target="Kalender", goal="Zahnarzt anlegen")


def test_a_save_button_that_stays_has_not_saved(desk: Desk):
    desk.desktop.texts = ["Titel eingeben", "Speichern"]
    desk.run("look_at_screen")
    after = ["Titel fehlt ████████", "Speichern"]
    desk.on_click(lambda: setattr(desk.desktop, "texts", after))
    assert desk.run("click", target="Speichern", goal="Termin speichern").code != "SAVED"


# What a click has changed


def test_the_loop_of_the_first_mail_ends_after_two_attempts(desk: Desk):
    desk.run("look_at_screen")
    for _ in range(2):
        output = desk.run("click", target=SUBJECT)
        assert output.is_failed and output.code == "NO_STATE_CHANGE"
        assert "erledigt" not in output.text.splitlines()[0]
        entry = desk.log.latest(1)[0]
        assert (entry["outcome"], entry["cause"]) == ("ohne Wirkung", "NO_STATE_CHANGE")
    with pytest.raises(ToolError) as failed:
        desk.run("click", number=1)  # the same in another way
    assert failed.value.code == "REPEAT_BLOCKED" and desk.clicks() == 2
    # The keyboard is still open, and on another screen, the same click as well.
    desk.desktop.on_play = lambda events: setattr(desk.desktop, "title", SUBJECT)
    assert not desk.run("press_keys", keys="enter").is_failed
    desk.on_click(lambda: setattr(desk.desktop, "texts", ["Lange Nachricht"]))
    assert not desk.run("click", target=SUBJECT).is_failed


def test_an_opened_mail_is_a_success(desk: Desk):
    desk.run("look_at_screen")
    texts = ["The US Struck", "Cuba: Last night the government said"]
    desk.on_click(lambda: setattr(desk.desktop, "texts", texts))
    output = desk.run("click", target=SUBJECT)
    assert not output.is_failed and not output.code and "government" in output.text
    assert desk.log.latest(1)[0]["outcome"] == "erledigt"


def test_something_else_that_opens_is_no_proof(desk: Desk):
    """The picture has changed, but the text may have been misread, or the list has moved."""
    desk.run("look_at_screen")
    desk.on_click(lambda: setattr(desk.desktop, "texts", ["Dein Paket kommt", "Hallo, morgen"]))
    output = desk.run("click", target=SUBJECT)
    assert output.code == "UNCONFIRMED" and not output.is_failed
    entry = desk.log.latest(1)[0]
    assert (entry["outcome"], entry["cause"]) == ("ausgeführt, nicht bestätigt", "UNCONFIRMED")
    assert "nirgends in der neuen Ansicht" in output.text.splitlines()[0]


def test_what_lights_up_under_the_pointer_is_no_effect(desk: Desk):
    desk.run("look_at_screen")
    frame, played = desk.desktop.frame, desk.desktop.played

    def highlighted() -> bytes:
        if not played:
            return frame()
        # The row gets a frame as soon as the pointer is there.
        desk.desktop.texts = [MAILS[0], MAILS[1], "Archivieren"]
        return frame()

    desk.desktop.frame = highlighted
    output = desk.run("click", target=SUBJECT)
    assert output.code == "NO_STATE_CHANGE", "nothing has changed since the pointer was there"


def test_a_tick_counts_but_a_clock_does_not():
    before = Image.new("RGB", (3840, 2160), "white")
    ticked, clock, page = before.copy(), before.copy(), before.copy()
    ImageDraw.Draw(ticked).rectangle((500, 500, 520, 520), "black")
    ImageDraw.Draw(clock).rectangle((1900, 10, 1940, 40), "black")
    ImageDraw.Draw(page).rectangle((1000, 1000, 3000, 2000), "black")
    results = [has_reacted(before, now, 510, 510) for now in (before, ticked, clock, page)]
    assert results == [False, True, False, True]


def test_an_interrupted_click_is_not_done(desk: Desk):
    desk.run("look_at_screen")
    desk.desktop.user_is_active = True
    with pytest.raises(Interrupted):
        desk.run("click", target=SUBJECT)
    entry = desk.log.latest(1)[0]
    assert entry["outcome"] == "durch Nutzer unterbrochen" and "OVERRIDE" in entry["cause"]
    with pytest.raises(ToolError) as failed:  # what was seen before is outdated
        desk.prepare("click", target=SUBJECT)
    assert failed.value.code == "LOOK_FIRST"


def test_going_on_looks_first_and_does_not_restart_the_loop(desk: Desk):
    desk.run("look_at_screen")
    for _ in range(2):
        desk.run("click", target=SUBJECT)
    desk.turn, desk.resumes = 2, True
    played = len(desk.desktop.played)
    output = desk.run("press_keys", keys="enter")
    assert output.code == "LOOK_FIRST" and output.is_failed and SUBJECT in output.text
    assert len(desk.desktop.played) == played
    with pytest.raises(ToolError) as failed:
        desk.run("click", target=SUBJECT)
    assert failed.value.code == "REPEAT_BLOCKED"
    # A new request of the user begins anew.
    desk.turn, desk.resumes = 3, False
    assert desk.run("click", target=SUBJECT).code == "NO_STATE_CHANGE"


# What asks


ROW = "20:45"


@pytest.mark.parametrize(
    ("label", "when", "expected"),
    [
        ("® Post factum", ROW, "allow"),
        ("® Post factum", "", "allow"),
        ("Ihre Bestellung ist unterwegs", "29. Dez.", "allow"),
        ("Ihre Bestellung ist unterwegs", "", "ask"),
        ("Verkaufsbericht.xlsx", "Gestern", "allow"),
        ("Confirm your new address", "Dec 28", "allow"),
        ("Löschen", ROW, "ask"),
        ("Jetzt kaufen", ROW, "ask"),
        ("Endgültig löschen", ROW, "ask"),
        ("An alle senden", ROW, "ask"),
        ("Senden", ROW, "ask"),
        ("Post", "", "ask"),
        ("100 Konversationen ausgewählt", ROW, "ask"),
    ],
)
def test_opening_an_entry_asks_nothing(desk: Desk, label: str, when: str, expected: str):
    items = [Item(label, 60, 40, 400, 70)]
    items += [Item(when, 700, 20, 760, 50)] if when else []
    view = View(Image.new("RGB", (900, 500), "white"), tuple(items))
    desk.tools._view = view  # pyright: ignore[reportPrivateUsage]
    desk.tools._snapshot = 1  # pyright: ignore[reportPrivateUsage]
    decision = desk.policy.decide(desk.prepare("click", number=1), Exposure())
    assert decision.outcome == expected


@pytest.mark.parametrize("text", ["31. Dez. 2026", "Do, 31. Dez.", "11:00"])
def test_a_date_beside_a_time_is_no_entry(text: str):
    items = (Item(text, 60, 40, 200, 70), Item("12:00", 700, 40, 760, 70))
    assert not View(Image.new("RGB", (900, 500)), items).is_entry(items[0])


def test_uncertain_texts_are_marked():
    items = (Item("Pest factom", 0, 0, 50, 20, True), Item("Klar", 0, 40, 50, 60))
    text = View(Image.new("RGB", (100, 100)), items).describe()
    assert "[1] Pest factom (?) (" in text and "[2] Klar (" in text


# What the user and the model say


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Ja, bitte, weiter, fortfahren.", True),
        ("Mach weiter", True),
        ("Ja", True),
        ("Fahr bitte fort", True),
        ("Nein, nicht weiter", False),
        ("Ja, aber lies die zweite", False),
        ("Öffne die Datei", False),
        ("Warte mal kurz, ich will, dass du einfach die erste Nachricht vorliest", False),
    ],
)
def test_going_on(text: str, expected: bool):
    assert resumes(text) is expected


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("Klicke auf die erste E-Mail, um sie zu öffnen.", True),
        ("Du musst jetzt auf „Senden“ klicken.", True),
        ("Soll ich die E-Mail jetzt öffnen?", True),
        ("Ich habe auf die E-Mail geklickt. Darin steht …", False),
        ("In der Nachricht geht es um Kuba.", False),
    ],
)
def test_describing_instead_of_doing(answer: str, expected: bool):
    assert only_describes(answer) is expected


def test_asking_for_contents():
    assert tells_contents("Fass mir die erste Nachricht zusammen")
    assert tells_contents("Ich will die erste Nachricht zusammengefasst kriegen")
    assert not tells_contents("Öffne den Taschenrechner")
