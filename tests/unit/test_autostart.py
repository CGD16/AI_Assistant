import os
import shlex
import socket
import sys
import threading
from pathlib import Path

import pytest

from cgd import app
from cgd.config import Settings
from cgd.domain.errors import ToolError
from cgd.tools.autostart import UNIT, Autostart, unit_text


class Systemd:
    """Stands in for systemctl, so that no test changes the real session."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.is_enabled = False
        self.main_process = 0
        self.refuses = ""

    def __call__(self, *arguments: str) -> tuple[bool, str]:
        command = arguments[0]
        if command == "is-enabled":
            return self.is_enabled, ""
        if command == "show":
            return True, str(self.main_process)
        self.calls.append(" ".join(arguments))
        if command == self.refuses:
            return False, "kaputt"
        if command in ("enable", "disable"):
            self.is_enabled = command == "enable"
        return True, ""


def test_turning_on_and_off(tmp_path: Path):
    systemd = Systemd()
    autostart = Autostart(tmp_path / "user", systemd)
    assert not autostart.is_on
    autostart.turn_off()  # nothing to do
    assert systemd.calls == []
    autostart.turn_on()
    assert autostart.is_on and (tmp_path / "user" / UNIT).read_text() == unit_text()
    autostart.restart()
    autostart.turn_off()
    assert not autostart.is_on and not (tmp_path / "user" / UNIT).exists()
    assert systemd.calls == [
        "daemon-reload", f"enable --now {UNIT}", f"restart {UNIT}",
        f"disable --now {UNIT}", "daemon-reload",
    ]  # fmt: skip


def test_does_not_end_the_service_that_the_user_is_talking_to(tmp_path: Path):
    systemd = Systemd()
    autostart = Autostart(tmp_path, systemd)
    autostart.turn_on()
    systemd.main_process = os.getpid()
    autostart.turn_off()
    assert f"disable {UNIT}" in systemd.calls and not autostart.is_on


def test_restarts_itself_without_waiting_for_its_own_end(tmp_path: Path):
    systemd = Systemd()
    autostart = Autostart(tmp_path, systemd)
    autostart.turn_on()
    assert not autostart.is_this
    systemd.main_process = os.getpid()
    autostart.restart()
    assert autostart.is_this and systemd.calls[-1] == f"restart --no-block {UNIT}"


def test_problems_are_told(tmp_path: Path):
    systemd = Systemd()
    systemd.refuses = "enable"
    autostart = Autostart(tmp_path, systemd)
    with pytest.raises(ToolError, match="kaputt"):
        autostart.turn_on()
    assert not autostart.is_on
    with pytest.raises(ToolError, match="ausgeschaltet"):
        autostart.restart()


def test_folder_with_special_characters(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sys, "executable", "/h/10 - AI 100% $x/python")
    [line] = [line for line in unit_text().splitlines() if line.startswith("ExecStart=")]
    words = shlex.split(line.removeprefix("ExecStart="))
    assert words[0] == "/h/10 - AI 100%% $$x/python" and words[-1] == "--when-free"


def test_waits_until_another_service_has_ended(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    other = socket.create_server(("127.0.0.1", 0))
    settings = Settings(port=other.getsockname()[1], data_dir=tmp_path)
    served = threading.Event()

    def serving(_: Settings, listener: socket.socket, **__: bool) -> None:
        listener.close()
        served.set()

    monkeypatch.setattr(app, "_serve", serving)
    monkeypatch.setattr(app, "WAIT_SECONDS", 0.01)
    with pytest.raises(app.ServiceError):
        app.serve(settings)
    waiting = threading.Thread(target=app.serve, args=(settings,), kwargs={"when_free": True})
    waiting.start()
    assert not served.wait(0.1)
    other.close()
    assert served.wait(3)
    waiting.join(3)
