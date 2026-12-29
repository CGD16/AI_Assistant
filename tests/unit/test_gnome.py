"""The helper that moves mouse and keyboard, against a stand-in for GNOME on a private bus."""

import json
import shutil
import stat
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from cgd.domain.errors import Interrupted, ToolError
from cgd.tools.gnome import PYTHON, Gnome

FAKE = Path(__file__).with_name("fake_portal.py")
CONFIG = """<busconfig><type>session</type><listen>unix:tmpdir=/tmp</listen>
<policy context="default"><allow send_destination="*" eavesdrop="true"/>
<allow receive_type="method_return"/><allow receive_type="error"/>
<allow receive_type="method_call"/><allow receive_type="signal"/><allow own="*"/>
</policy></busconfig>"""


def has_libraries() -> bool:
    if not (shutil.which("dbus-daemon") and Path(PYTHON).exists()):
        return False
    return subprocess.run([PYTHON, "-c", "import gi"], capture_output=True).returncode == 0


pytestmark = pytest.mark.skipif(not has_libraries(), reason="needs D-Bus and python3-gobject")


class Desk:
    def __init__(self, folder: Path):
        self.folder = folder
        self.token = folder / "token"
        self.gnome = Gnome(self.token)
        self.is_cancelled = False

    def start(self, *, needs_clipboard: bool = False) -> bool:
        return self.gnome.start(lambda: self.is_cancelled, needs_clipboard=needs_clipboard)

    def play(self, events: list[list[Any]], *, goes_on: bool = True, quiet: float = 0) -> list[str]:
        return self.gnome.play(events, lambda: self.is_cancelled, quiet=quiet, goes_on=goes_on)

    def user(self) -> None:
        (self.folder / "user").touch()

    def click(self) -> None:
        """Pressing and releasing are two reports of activity."""
        self.user()
        time.sleep(0.08)
        self.user()

    def calls(self, kind: str = "Notify") -> list[list[Any]]:
        lines = (self.folder / "calls").read_text().splitlines()
        return [call for call in map(json.loads, lines) if call[0].startswith(kind)]


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Desk]:
    config = tmp_path / "bus.conf"
    config.write_text(CONFIG)
    bus = subprocess.Popen(
        ["dbus-daemon", f"--config-file={config}", "--nofork", "--print-address"],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert bus.stdout
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", bus.stdout.readline().strip())
    fake = subprocess.Popen([PYTHON, str(FAKE), str(tmp_path)])
    desk = Desk(tmp_path)
    try:
        deadline = time.monotonic() + 10
        while not (tmp_path / "ready").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        yield desk
    finally:
        desk.gnome.close()
        for process in (fake, bus):
            process.terminate()
            process.wait(5)


KEYS = [["key", ord(c), state] for c in "abcdefghijklmnopqrstuvwxyz" * 2 for state in (1, 0)]


def test_permission_is_asked_once_and_the_events_arrive(desk: Desk):
    status = desk.gnome.status()
    assert status["portal"] == 2 and status["has_devices"] and status["sees_user"]
    assert not status["has_permission"]
    desk.start()
    first = desk.token.read_text()
    assert first and stat.S_IMODE(desk.token.stat().st_mode) == 0o600
    click = [["move", 0.5, 0.25], ["button", 0x110, 1], ["button", 0x110, 0]]
    desk.play([*click, ["scroll", 0, 2], ["key", 0xFF0D, 1], ["key", 0xFF0D, 0]], goes_on=False)
    methods = [(call[0], *call[3:]) for call in desk.calls()]
    assert methods == [
        ("NotifyPointerMotionAbsolute", 7, 1000, 250),
        ("NotifyPointerButton", 0x110, 1),
        ("NotifyPointerButton", 0x110, 0),
        ("NotifyPointerAxisDiscrete", 0, 2),
        ("NotifyKeyboardKeysym", 0xFF0D, 1),
        ("NotifyKeyboardKeysym", 0xFF0D, 0),
    ]
    desk.gnome.close()
    assert desk.calls("Close")
    desk.start()  # with the token, which is replaced by a new one
    assert desk.calls("SelectDevices")[-1][2]["restore_token"] == first
    assert desk.token.read_text() != first
    desk.gnome.forget()
    assert not desk.token.exists()


def test_own_events_are_not_mistaken_for_the_user(desk: Desk):
    desk.start()
    desk.play(KEYS, goes_on=False)
    desk.play(KEYS[:20])
    assert len(desk.calls()) == len(KEYS) + 20


def test_the_user_wins_at_once_and_no_key_stays_pressed(desk: Desk):
    desk.start()
    noticed: list[float] = []

    def user() -> None:
        while len(desk.calls()) < 12:
            time.sleep(0.005)
        # A hand on the mouse causes many events, not a single one.
        for _ in range(30):
            desk.user()
            noticed.append(time.monotonic())
            time.sleep(0.01)

    thread = threading.Thread(target=user)
    held = [["key", 0xFFE3, 1], *KEYS]
    thread.start()
    with pytest.raises(Interrupted, match="Durch Nutzer"):
        desk.play(held, goes_on=False)
    assert time.monotonic() - noticed[0] < 0.4
    thread.join()
    sent = [(call[3], call[4]) for call in desk.calls()]
    assert len(sent) < len(held) / 2
    pressed = {key for key, state in sent if state} - {key for key, state in sent if not state}
    assert not pressed and sent[-1] == (0xFFE3, 0)


def test_it_does_not_go_on_after_the_user_did_something_in_between(desk: Desk):
    desk.start()
    desk.play(KEYS[:2], goes_on=False)
    time.sleep(0.1)
    desk.click()
    assert not desk.gnome.is_untouched()
    with pytest.raises(Interrupted) as interrupted:
        desk.play(KEYS[:2])
    assert interrupted.value.code == "OVERRIDE_DETECTED"
    cause = dict(part.split("=") for part in interrupted.value.cause.split())
    assert cause["phase"] == "between_inputs" and cause["reports"] == "2"
    assert cause["last_own_event"] == "key" and 50 < int(cause["since_own_event_ms"]) < 400
    assert len(desk.calls()) == 2
    # When the user has agreed, it begins after a pause.
    start = time.monotonic()
    desk.play(KEYS[:2], goes_on=False, quiet=0.6)
    assert time.monotonic() - start > 0.45 and len(desk.calls()) == 4


def test_stop_button_and_the_sign_in_the_top_bar(desk: Desk):
    desk.start()
    threading.Timer(0.3, lambda: setattr(desk, "is_cancelled", True)).start()
    with pytest.raises(ToolError, match="Abgebrochen") as stopped:
        desk.play(KEYS, goes_on=False)
    assert not isinstance(stopped.value, Interrupted)
    desk.is_cancelled = False
    threading.Timer(0.3, (desk.folder / "closed").touch).start()
    with pytest.raises(Interrupted, match="in GNOME beendet"):
        desk.play(KEYS, goes_on=False)
    count = len(desk.calls())
    assert count < len(KEYS)
    desk.start()
    desk.play(KEYS[:2], goes_on=False)
    assert len(desk.calls()) == count + 2


def test_refusal_in_the_dialog_of_gnome(desk: Desk):
    (desk.folder / "refuse").touch()
    with pytest.raises(ToolError, match="nicht erlaubt"):
        desk.start()
    assert not desk.token.exists() and not desk.calls()


def test_a_late_echo_of_own_events_is_not_mistaken_for_the_user(desk: Desk):
    (desk.folder / "slow").touch()
    desk.start()
    for _ in range(3):
        desk.play([["key", 0xFFEB, 1], ["key", 0xFFEB, 0], ["wait", 500]], goes_on=False)
        desk.play([["key", ord("a"), 1], ["key", ord("a"), 0], ["wait", 400]])


def test_the_user_is_noticed_even_while_gnome_is_slow(desk: Desk):
    (desk.folder / "slow").touch()
    desk.start()

    def user() -> None:
        while len(desk.calls()) < 6:
            time.sleep(0.005)
        for _ in range(60):
            desk.user()
            time.sleep(0.01)

    thread = threading.Thread(target=user)
    thread.start()
    with pytest.raises(Interrupted):
        desk.play(KEYS, goes_on=False)
    thread.join()
    assert len(desk.calls()) < len(KEYS) / 2


SEARCH = [["overview", True], ["key", ord("x"), 1], ["key", ord("x"), 0]]
ENTER = [["key", 0xFF0D, 1], ["key", 0xFF0D, 0], ["overview", False]]


@pytest.mark.parametrize("is_slow", [False, True])
def test_the_search_types_only_while_the_overview_is_open(desk: Desk, is_slow: bool):
    if is_slow:
        (desk.folder / "slow").touch()
    desk.start()
    desk.play([*SEARCH, *ENTER], goes_on=False)
    assert [call[3] for call in desk.calls() if call[4]] == [0xFFEB, ord("x"), 0xFF0D]


def test_an_unknown_program_closes_the_overview_again(desk: Desk):
    (desk.folder / "unknown").touch()
    desk.start()
    with pytest.raises(ToolError, match="nicht gefunden"):
        desk.play([*SEARCH, *ENTER], goes_on=False)
    assert desk.calls()[-1][3:] == [0xFFEB, 0]


def test_any_text_can_be_pasted(desk: Desk):
    (desk.folder / "clipboard").touch()
    assert desk.start()
    text = "Grüße: ^°€ „Zitat“ 🎉\nZweite Zeile\n" * 3000
    desk.play([["paste", text, [0xFFE3, ord("v")]]], goes_on=False)
    assert (desk.folder / "pasted").read_text() == text
    pressed = [tuple(call[3:]) for call in desk.calls()]
    assert pressed == [(0xFFE3, 1), (ord("v"), 1), (ord("v"), 0), (0xFFE3, 0)]


def test_the_clipboard_is_asked_for_only_when_needed_and_only_once(desk: Desk):
    assert not desk.start()
    count = len(desk.calls("Start"))
    assert not desk.start(needs_clipboard=True)  # asks again, and the user refuses
    assert not desk.start(needs_clipboard=True)
    assert len(desk.calls("Start")) == count + 1
    assert "restore_token" not in desk.calls("SelectDevices")[-1][2]


def test_a_single_report_is_no_user(desk: Desk):
    """GNOME also reports activity without any input. CGD holds still, and then goes on."""
    desk.start()
    desk.play(KEYS[:2], goes_on=False)
    assert desk.gnome.is_untouched()
    time.sleep(0.3)
    desk.user()
    start = time.monotonic()
    [ignored] = desk.play(KEYS[:2])
    assert "reports=1" in ignored and "phase=between_inputs" in ignored
    assert time.monotonic() - start > 0.8 and len(desk.calls()) == 4


def test_the_user_is_noticed_while_it_holds_still(desk: Desk):
    desk.start()
    desk.play(KEYS[:2], goes_on=False)
    time.sleep(0.3)
    desk.user()
    threading.Timer(0.5, desk.user).start()  # a key that is held down longer
    with pytest.raises(Interrupted):
        desk.play(KEYS[:2])
    assert len(desk.calls()) == 2


def test_a_change_of_the_session_is_no_user(desk: Desk):
    """For example, a program has stopped keeping the screen on."""
    desk.start()
    desk.play(KEYS[:2], goes_on=False)
    for _ in range(3):
        time.sleep(0.25)
        (desk.folder / "inhibit").touch()
    time.sleep(0.2)
    start = time.monotonic()
    assert desk.play(KEYS[:2]) == [] and time.monotonic() - start < 0.8


def test_after_switching_windows_more_is_needed_to_count_as_the_user(desk: Desk):
    desk.start()
    desk.play([*SEARCH, *ENTER], goes_on=False)
    time.sleep(0.2)
    desk.click()
    [ignored] = desk.play(KEYS[:2])
    assert "after_window_switch=yes" in ignored
    desk.play([["overview", True]])
    for _ in range(20):  # a hand on the mouse
        time.sleep(0.02)
        desk.user()
    with pytest.raises(Interrupted):
        desk.play(KEYS[:2])


def test_a_refusal_in_gnome_has_its_own_code(desk: Desk):
    (desk.folder / "refuse").touch()
    with pytest.raises(ToolError) as refused:
        desk.start()
    assert refused.value.code == "PORTAL_DENIED"
