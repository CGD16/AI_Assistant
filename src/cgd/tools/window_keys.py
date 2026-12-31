"""The shortcuts for windows as the user has set them in GNOME, and what its window menu says."""

import re
import subprocess
from collections.abc import Collection, Sequence
from functools import cache
from typing import Literal

from cgd.tools.screen import Item, letters

SCHEMA = "org.gnome.desktop.wm.keybindings"
Shortcut = Literal[
    "maximize", "toggle-maximized", "toggle-fullscreen", "activate-window-menu",
    "switch-applications", "switch-windows", "minimize",
]  # fmt: skip
# Only used if the settings cannot be read.
USUAL: dict[Shortcut, str] = {
    "maximize": "super+up", "toggle-maximized": "alt+f10", "toggle-fullscreen": "",
    "activate-window-menu": "alt+space", "switch-applications": "super+tab",
    "switch-windows": "alt+tab", "minimize": "super+h",
}  # fmt: skip
MODIFIERS = {
    "super": "super", "ctrl": "ctrl", "control": "ctrl", "primary": "ctrl", "alt": "alt",
    "mod1": "alt", "shift": "shift",
}  # fmt: skip

MAXIMIZE = frozenset({"maximieren", "maximize"})
RESTORE = frozenset({"wiederherstellen", "restore", "unmaximize"})
OTHERS = frozenset(
    map(
        letters,
        (
            "Verbergen", "Hide", "Verschieben", "Move", "Größe verändern", "Resize", "Schließen",
            "Close", "Immer im Vordergrund", "Always on Top", "Bildschirmfoto aufnehmen",
            "Take Screenshot",
        ),
    )
)  # fmt: skip


@cache
def shortcut_for(name: Shortcut, known: tuple[str, ...]) -> str:
    """As in "ctrl+super+up", or an empty text if there is none that CGD can press.

    `known` are the names of the keys it can press.
    """
    try:
        done = subprocess.run(
            ["gsettings", "get", SCHEMA, name],
            capture_output=True, text=True, timeout=3, check=False,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return USUAL[name]
    return USUAL[name] if done.returncode else first_shortcut(done.stdout, known)


def first_shortcut(setting: str, known: Collection[str]) -> str:
    """From "['<Super>dead_circumflex', '<Alt>Tab']" to "alt+tab"."""
    for text in re.findall(r"'([^']*)'", setting):
        names = [name.casefold() for name in re.findall(r"<(\w+)>", text)]
        key = re.sub(r"<\w+>", "", text).casefold()
        if names and key in known and all(name in MODIFIERS for name in names):
            return "+".join([*(MODIFIERS[name] for name in names), key])
    return ""


def menu_says(
    before: Sequence[Item], now: Sequence[Item]
) -> tuple[Literal["", "maximized", "normal"], Item | None]:
    """What the menu tells about its window, and the entry that maximizes it.

    Only what has just appeared can belong to the menu, and only together with other entries.
    """
    old = {letters(item.text) for item in before}
    new = [item for item in now if letters(item.text) not in old]
    if len({letters(item.text) for item in new} & OTHERS) < 2:
        return "", None
    larger = [item for item in new if letters(item.text) in MAXIMIZE]
    smaller = [item for item in new if letters(item.text) in RESTORE]
    if smaller and not larger:
        return "maximized", None
    if len(larger) == 1 and not smaller:
        return "normal", larger[0]
    return "", None
