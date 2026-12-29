"""Puts the extension into GNOME that lets CGD see all windows. Only the user decides on that."""

import ast
import os
import shutil
import subprocess
from pathlib import Path

from cgd.domain.errors import ToolError

SOURCE = Path(__file__).parents[1] / "gnome_extension"
UUID = "cgd-windows@cgd16.github.io"
FILES = ("metadata.json", "extension.js", "windows.js")
SHELL = "org.gnome.shell"


def folder() -> Path:
    data = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share"
    return Path(data) / "gnome-shell" / "extensions" / UUID


def is_installed() -> bool:
    """Whether this version is there and turned on. GNOME loads it at the next login."""
    try:
        is_same = all((folder() / f).read_bytes() == (SOURCE / f).read_bytes() for f in FILES)
        return is_same and UUID in _names("enabled-extensions")
    except (OSError, ToolError):
        return False


def install() -> None:
    if _gsettings("get", "disable-user-extensions") == "true":
        raise ToolError(
            "In GNOME sind alle Erweiterungen ausgeschaltet. Schalte sie zuerst in der App "
            "„Erweiterungen“ ein."
        )
    try:
        folder().mkdir(parents=True, exist_ok=True)
        for name in FILES:
            shutil.copyfile(SOURCE / name, folder() / name)
    except OSError as e:
        raise ToolError(f"Die Erweiterung ließ sich nicht einrichten: {e.strerror}") from e
    if UUID in (off := _names("disabled-extensions")):
        _set("disabled-extensions", [name for name in off if name != UUID])
    if UUID not in (on := _names("enabled-extensions")):
        _set("enabled-extensions", [*on, UUID])


def _names(key: str) -> list[str]:
    text = _gsettings("get", key).removeprefix("@as ")
    try:
        return [str(name) for name in ast.literal_eval(text)]
    except (ValueError, SyntaxError, TypeError) as e:
        # Guessing here could turn off the other extensions of the user.
        raise ToolError("Die Liste der GNOME-Erweiterungen ist nicht lesbar.") from e


def _set(key: str, names: list[str]) -> None:
    _gsettings("set", key, repr(names))


def _gsettings(verb: str, key: str, *value: str) -> str:
    command = ["gsettings", verb, SHELL, key, *value]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ToolError("Die Einstellungen von GNOME sind nicht erreichbar.") from e
    if done.returncode:
        raise ToolError("Die Einstellungen von GNOME ließen sich nicht lesen oder ändern.")
    return done.stdout.strip()
