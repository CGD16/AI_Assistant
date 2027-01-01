"""The names of keys, and their numbers among the key symbols of X11, which Wayland uses too."""

import re

from cgd.domain.errors import ToolError

MODIFIERS = {"ctrl": 0xFFE3, "alt": 0xFFE9, "shift": 0xFFE1, "super": 0xFFEB}
# These go to GNOME, whatever is in front.
MEDIA = {
    "volumeup": 0x1008FF13, "volumedown": 0x1008FF11, "mute": 0x1008FF12, "micmute": 0x1008FFB2,
    "brightnessup": 0x1008FF02, "brightnessdown": 0x1008FF03,
    "keyboardbrightnessup": 0x1008FF05, "keyboardbrightnessdown": 0x1008FF06,
    "playpause": 0x1008FF14, "stop": 0x1008FF15, "previous": 0x1008FF16, "next": 0x1008FF17,
}  # fmt: skip
KEYS = {
    "enter": 0xFF0D, "tab": 0xFF09, "escape": 0xFF1B, "backspace": 0xFF08, "delete": 0xFFFF,
    "space": 0x20, "left": 0xFF51, "up": 0xFF52, "right": 0xFF53, "down": 0xFF54,
    "home": 0xFF50, "end": 0xFF57, "pageup": 0xFF55, "pagedown": 0xFF56, "insert": 0xFF63,
    "menu": 0xFF67, "plus": 0x2B, "minus": 0x2D, "comma": 0x2C, "period": 0x2E,
    **{f"f{n}": 0xFFBD + n for n in range(1, 13)}, **MEDIA,
}  # fmt: skip
OTHER_NAMES = {
    "strg": "ctrl", "control": "ctrl", "primary": "ctrl", "umschalt": "shift", "win": "super",
    "windows": "super", "meta": "super", "cmd": "super", "eingabe": "enter", "return": "enter",
    "esc": "escape", "entf": "delete", "del": "delete", "rücktaste": "backspace",
    "leertaste": "space", "pos1": "home", "ende": "end", "bildauf": "pageup",
    "bildab": "pagedown", "pgup": "pageup", "pgdn": "pagedown", "links": "left",
    "rechts": "right", "hoch": "up", "runter": "down", "tabulator": "tab", "einfg": "insert",
    "arrowleft": "left", "arrowright": "right", "arrowup": "up", "arrowdown": "down",
    "kontextmenü": "menu",
    "raisevolume": "volumeup", "volup": "volumeup", "lauter": "volumeup",
    "lautstärkehoch": "volumeup", "lautstärkeerhöhen": "volumeup",
    "lowervolume": "volumedown", "voldown": "volumedown", "leiser": "volumedown",
    "lautstärkerunter": "volumedown", "lautstärkeverringern": "volumedown",
    "volumemute": "mute", "togglemute": "mute", "stumm": "mute", "stummschalten": "mute",
    "microphonemute": "micmute", "mutemicrophone": "micmute", "mutemic": "micmute",
    "mikrofonstumm": "micmute",
    "monbrightnessup": "brightnessup", "screenbrightnessup": "brightnessup",
    "heller": "brightnessup", "helligkeithoch": "brightnessup",
    "monbrightnessdown": "brightnessdown", "screenbrightnessdown": "brightnessdown",
    "dunkler": "brightnessdown", "helligkeitrunter": "brightnessdown",
    "kbdbrightnessup": "keyboardbrightnessup", "kbdbrightnessdown": "keyboardbrightnessdown",
    "play": "playpause", "pause": "playpause", "mediaplaypause": "playpause",
    "mediaplay": "playpause", "mediapause": "playpause", "wiedergabe": "playpause",
    "mediastop": "stop", "prev": "previous", "medianext": "next", "nexttrack": "next",
    "medianexttrack": "next", "mediaprevious": "previous", "mediaprev": "previous",
    "mediaprevioustrack": "previous", "previoustrack": "previous", "prevtrack": "previous",
}  # fmt: skip
UNKNOWN_KEY = "UNKNOWN_KEY"


def _plain(name: str) -> str:
    """ "XF86AudioRaiseVolume", "Volume_Up" and "volume up" are the same as "volumeup"."""
    text = re.sub(r"[\s_/-]+", "", name.lower()) or name.lower()
    text = re.sub(r"^(?:key|xf86)?(?:audio)?(?=\w{3})", "", text)
    return OTHER_NAMES.get(text, text)


def canonical(keys: str) -> str:
    """The same writing for the same keys: "Strg + T" becomes "ctrl+t"."""
    parts = [_plain(part) for part in re.split(r"\s*\+\s*", keys.strip()) if part.strip()]
    modifiers = [name for name in MODIFIERS if name in parts]
    rest = [part for part in parts if part not in MODIFIERS]
    if len(rest) > 1 or not parts or any(p not in KEYS and len(p) != 1 for p in rest):
        raise ToolError(
            f"Diese Tasten gibt es nicht: {keys}. Beispiele: ctrl+t, alt+tab, enter, volumeup, "
            "mute, brightnessdown, playpause. Mach ohne zu fragen anders weiter: Geräte und "
            "Einstellungen mit open_settings und dann click oder drag, alles andere mit der Maus "
            "im Programm.",
            UNKNOWN_KEY,
        )
    return "+".join([*modifiers, *rest])
