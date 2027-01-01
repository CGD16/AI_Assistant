"""Whether the user is at the computer right now. Only asks GNOME, and keeps nothing."""

import re
from typing import Literal

from cgd.tools.shortcuts import asked

IDLE_SECONDS = 15  # so long nobody has touched mouse or keyboard

Presence = Literal["free", "in_use", "locked"]


def presence() -> Presence:
    """Before a scheduled task takes the screen. If GNOME does not tell, it counts as free: the
    first touch of the mouse still stops everything."""
    if _call("org.gnome.ScreenSaver", "/org/gnome/ScreenSaver", "GetActive") == "b true":
        return "locked"
    place = "org.gnome.Mutter.IdleMonitor", "/org/gnome/Mutter/IdleMonitor/Core"
    idle = re.fullmatch(r"t (\d+)", _call(*place, "GetIdletime"))
    return "in_use" if idle and int(idle[1]) < IDLE_SECONDS * 1000 else "free"


def _call(name: str, path: str, method: str) -> str:
    return asked(
        "busctl", "--user", "--auto-start=no", "--timeout=2", "call", name, path, name, method
    ).strip()
