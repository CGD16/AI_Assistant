"""What GNOME does for a shortcut, as the user has set it. Only reads the settings."""

import ast
import re
import subprocess
from dataclasses import dataclass
from typing import cast

from cgd.domain.errors import ToolError
from cgd.tools.keys import canonical

MEDIA_KEYS = "org.gnome.settings-daemon.plugins.media-keys"
SCHEMAS = (
    "org.gnome.desktop.wm.keybindings", "org.gnome.shell.keybindings",
    "org.gnome.mutter.keybindings", "org.gnome.mutter.wayland.keybindings", MEDIA_KEYS,
)  # fmt: skip
PANEL_KEYS = "toggle-quick-settings"
USUAL_PANEL_KEYS = "super+s"


@dataclass(frozen=True, slots=True)
class Shortcut:
    action: str  # as GNOME calls it, or the name that the user has given
    command: str = ""  # only of an own shortcut


def asked(*command: str) -> str:
    """The output of a command that only reads, or an empty text."""
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=3, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return "" if done.returncode else done.stdout


def shortcuts() -> dict[str, Shortcut]:
    """All that are set, by their keys as in "ctrl+alt+t"."""
    found: dict[str, Shortcut] = {}
    for schema in SCHEMAS:
        for line in asked("gsettings", "list-recursively", schema).splitlines():
            _, name, value = [*line.split(" ", 2), "", ""][:3]
            if name == "custom-keybindings":
                found |= _own(value)
                continue
            for text in _texts(value):
                if keys := keys_of(text):
                    found.setdefault(keys, Shortcut(name.removesuffix("-static")))
    return found


def _own(paths: str) -> dict[str, Shortcut]:
    found: dict[str, Shortcut] = {}
    for path in _texts(paths):
        lines = asked("gsettings", "list-recursively", f"{MEDIA_KEYS}.custom-keybinding:{path}")
        values = {
            parts[1]: next(iter(_texts(parts[2])), "")
            for line in lines.splitlines()
            if len(parts := line.split(" ", 2)) == 3
        }
        if keys := keys_of(values.get("binding", "")):
            found[keys] = Shortcut(values.get("name", ""), values.get("command", "") or "?")
    return found


def _texts(value: str) -> list[str]:
    try:
        found: object = ast.literal_eval(value.removeprefix("@as "))
    except (ValueError, SyntaxError):
        return []
    many = cast("list[object]", found) if isinstance(found, list) else [found]
    return [text for text in many if isinstance(text, str) and text]


def keys_of(text: str) -> str:
    """From "<Control><Alt>t" to "ctrl+alt+t", or an empty text for keys that CGD cannot press."""
    parts = [*re.findall(r"<(\w+)>", text), re.sub(r"<\w+>", "", text)]
    try:
        return canonical("+".join(part for part in parts if part)) if text else ""
    except ToolError:
        return ""
