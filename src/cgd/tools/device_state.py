"""The real values of everyday settings, to see whether an input has changed them.

Only reads. Nothing here contains credentials: names of networks and devices are left out.
"""

import re
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cgd.policy.secrets import without_secrets
from cgd.tools.shortcuts import asked, shortcuts

VOLUME, MICROPHONE, BRIGHTNESS = "Lautstärke", "Mikrofon", "Helligkeit"
KEYBOARD_LIGHT, PLAYING = "Tastaturbeleuchtung", "Wiedergabe"
# What a key changes. None of it is measurable on every computer.
OF_KEY = {
    "volumeup": VOLUME, "volumedown": VOLUME, "mute": VOLUME, "micmute": MICROPHONE,
    "brightnessup": BRIGHTNESS, "brightnessdown": BRIGHTNESS,
    "keyboardbrightnessup": KEYBOARD_LIGHT, "keyboardbrightnessdown": KEYBOARD_LIGHT,
    "playpause": PLAYING, "stop": PLAYING,
}  # fmt: skip
SCHEMAS = (
    "org.gnome.desktop.interface", "org.gnome.desktop.sound", "org.gnome.desktop.notifications",
    "org.gnome.desktop.peripherals.mouse", "org.gnome.desktop.peripherals.touchpad",
    "org.gnome.desktop.peripherals.keyboard", "org.gnome.desktop.session",
    "org.gnome.desktop.datetime", "org.gnome.desktop.wm.preferences",
    "org.gnome.desktop.a11y.applications", "org.gnome.desktop.a11y.interface",
    "org.gnome.desktop.a11y.keyboard", "org.gnome.settings-daemon.plugins.color",
    "org.gnome.settings-daemon.plugins.power",
    "org.gnome.settings-daemon.peripherals.touchscreen", "org.gnome.mutter",
)  # fmt: skip
NAMES = {
    "color-scheme": "Farbschema", "night-light-enabled": "Nachtlicht",
    "night-light-temperature": "Farbtemperatur des Nachtlichts",
    "show-banners": "Benachrichtigungen einblenden", "text-scaling-factor": "Textgröße",
    "orientation-lock": "Drehsperre", "clock-format": "Uhrzeitformat",
    "idle-delay": "Bildschirm aus nach (Sekunden)",
    "allow-volume-above-100-percent": "Lautstärke über 100 %",
}  # fmt: skip
MOST = 6  # changes that are told


def _volume(device: str) -> str:
    found = re.search(r"([\d.]+)(.*MUTED)?", asked("wpctl", "get-volume", device))
    return f"{round(float(found[1]) * 100)} %{', stumm' if found[2] else ''}" if found else ""


def _light(folder: str) -> str:
    for device in sorted(Path("/sys/class", folder).glob("*")):
        if folder == "leds" and "kbd_backlight" not in device.name:
            continue
        try:
            now, most = (int((device / f).read_text()) for f in ("brightness", "max_brightness"))
        except (OSError, ValueError):
            continue
        return f"{round(100 * now / most)} %" if most else ""
    return ""


def _property(bus: str, *place: str) -> str:
    value = asked("busctl", bus, "--timeout=1", "get-property", *place).strip()
    return {"b true": "an", "b false": "aus"}.get(value, value.partition(" ")[2].strip('"'))


def _playing() -> str:
    """Of all players, without what they play."""
    names = re.findall(r"^org\.mpris\.MediaPlayer2\.\S+", asked("busctl", "--user", "list"), re.M)
    place = "/org/mpris/MediaPlayer2", "org.mpris.MediaPlayer2.Player", "PlaybackStatus"
    return ", ".join(filter(None, (_property("--user", name, *place) for name in names[:4])))


DEVICES: Mapping[str, Callable[[], str]] = {
    VOLUME: lambda: _volume("@DEFAULT_AUDIO_SINK@"),
    MICROPHONE: lambda: _volume("@DEFAULT_AUDIO_SOURCE@"),
    BRIGHTNESS: lambda: _light("backlight"),
    KEYBOARD_LIGHT: lambda: _light("leds"),
    PLAYING: _playing,
    "WLAN": lambda: {"enabled": "an", "disabled": "aus"}.get(
        asked("nmcli", "-t", "radio", "wifi").strip(), ""
    ),
    "Bluetooth": lambda: _property(
        "--system", "org.bluez", "/org/bluez/hci0", "org.bluez.Adapter1", "Powered"
    ),
    "Energiemodus": lambda: _property(
        "--system", "net.hadess.PowerProfiles", "/net/hadess/PowerProfiles",
        "net.hadess.PowerProfiles", "ActiveProfile",
    ),
}  # fmt: skip


def measured(name: str = "") -> dict[str, str]:
    """All values that can be read, or only the one with this name."""
    if name:
        return {name: DEVICES[name]()}
    with ThreadPoolExecutor(6) as pool:
        # Players change their state by themselves, so only their keys are judged by it.
        devices = {n: pool.submit(read) for n, read in DEVICES.items() if n != PLAYING}
        lists = [pool.submit(asked, "gsettings", "list-recursively", s) for s in SCHEMAS]
        keys = pool.submit(shortcuts)
        found = {device: value.result() for device, value in devices.items()}
        for text in lists:
            for line in text.result().splitlines():
                schema, key, value = [*line.split(" ", 2), "", ""][:3]
                label = NAMES.get(key, f"{schema.removeprefix('org.gnome.')} {key}")
                found[label] = {"true": "an", "false": "aus"}.get(
                    value, value.removeprefix("uint32 ").strip("'")
                )
        for pressed, meaning in keys.result().items():
            command = f" ({meaning.command})" if meaning.command else ""
            found[f"Tastenkürzel {pressed}"] = f"{meaning.action}{command}"
    return {name: value for name, value in found.items() if value}


def changes(before: Mapping[str, str], now: Mapping[str, str]) -> list[str]:
    """As in "Lautstärke: 40 % → 45 %"."""
    names = [*before, *(n for n in now if n not in before)]
    told = [
        f"{name}: {_short(before.get(name))} → {_short(now.get(name))}"
        for name in names
        if before.get(name) != now.get(name)
    ]
    more = [f"und {len(told) - MOST} weitere"] if len(told) > MOST else []
    return [*told[:MOST], *more]


def _short(value: str | None) -> str:
    return without_secrets(value)[:80] if value else "nicht gesetzt"
