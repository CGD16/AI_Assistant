"""Lets the service run in the background from login to logout, as a unit of systemd.

Only for the user: the assistant has no tool that leads here.
"""

import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from cgd.domain.errors import ToolError

UNIT = "cgd.service"
# Programs that CGD has opened belong to the unit as well. They must not end together with it.
TEXT = """\
[Unit]
Description=CGD, personal assistant (background service)
PartOf=graphical-session.target
After=graphical-session.target
StartLimitIntervalSec=300
StartLimitBurst=5

[Service]
ExecStart={command}
KillMode=process
Restart=on-failure
RestartSec=10

[Install]
WantedBy=graphical-session.target
"""


def systemctl(*arguments: str) -> tuple[bool, str]:
    """Whether it succeeded, and what it has printed."""
    try:
        done = subprocess.run(
            ["systemctl", "--user", *arguments],
            capture_output=True, text=True, timeout=30, check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError) as e:
        return False, type(e).__name__
    return done.returncode == 0, (done.stdout or done.stderr).strip()


def unit_folder() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd/user"


class Autostart:
    def __init__(
        self,
        folder: Path | None = None,
        ask: Callable[..., tuple[bool, str]] = systemctl,
    ):
        self._file = (folder or unit_folder()) / UNIT
        self._ask = ask

    @property
    def is_possible(self) -> bool:
        return shutil.which("systemctl") is not None

    @property
    def is_on(self) -> bool:
        return self._file.is_file() and self._ask("is-enabled", UNIT)[0]

    @property
    def is_this(self) -> bool:
        """Whether this very process is the service in the background."""
        is_known, process = self._ask("show", "--property=MainPID", "--value", UNIT)
        return is_known and process == str(os.getpid())

    def turn_on(self) -> None:
        """Also starts it. If another service is running, it waits until that one ends."""
        try:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            self._file.write_text(unit_text(), "utf-8")
        except OSError as e:
            raise ToolError(f"Der Autostart wurde nicht eingerichtet: {e.strerror}") from e
        self._do("daemon-reload")
        self._do("enable", "--now", UNIT)

    def turn_off(self) -> None:
        """Also ends it, unless this is the very process that the user is talking to."""
        if not self._file.is_file():
            return
        self._do("disable", *([] if self.is_this else ["--now"]), UNIT)
        try:
            self._file.unlink()
        except OSError as e:
            raise ToolError(f"Die Datei {self._file} ist noch da: {e.strerror}") from e
        self._do("daemon-reload")

    def restart(self) -> None:
        """After an update, as the old version would go on otherwise."""
        if not self.is_on:
            raise ToolError("Der Autostart ist ausgeschaltet.")
        # Whoever waits for its own end would wait in vain.
        self._do("restart", *(["--no-block"] if self.is_this else []), UNIT)

    def _do(self, *arguments: str) -> None:
        is_done, text = self._ask(*arguments)
        if not is_done:
            raise ToolError(
                f"Der Autostart ließ sich nicht ändern (systemctl {arguments[0]}): {text}"
            )


def unit_text() -> str:
    command = [sys.executable, "-P", "-m", "cgd.app", "serve", "--when-free"]
    return TEXT.format(command=" ".join(map(_quoted, command)))


def _quoted(word: str) -> str:
    """For systemd, which replaces some characters itself. The folder may contain spaces."""
    for character, escaped in (("\\", "\\\\"), ('"', '\\"'), ("%", "%%"), ("$", "$$")):
        word = word.replace(character, escaped)
    return f'"{word}"'
