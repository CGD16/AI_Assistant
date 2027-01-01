"""What the panel and the settings of GNOME are called, in German and English."""

import re
from collections.abc import Iterable

PANEL = "Systempanel"  # instead of a program, while the quick settings are open
SYSTEM = "System"  # for keys that go to GNOME and not to a window
SETTINGS = "org.gnome.Settings"
# Page for the model -> file of GNOME that opens it. The rest is reached by clicking.
PAGES = {
    "sound": "sound", "display": "display", "network": "network", "wifi": "wifi",
    "bluetooth": "bluetooth", "power": "power", "keyboard": "keyboard", "shortcuts": "keyboard",
    "mouse": "mouse", "appearance": "background", "notifications": "notifications",
    "date_time": "datetime", "default_apps": "applications", "accessibility": "universal-access",
    "multitasking": "multitasking", "language": "region", "search": "search",
    "printers": "printers", "color": "color", "privacy": "privacy", "system": "system",
}  # fmt: skip

# Two of these at the upper right edge are only there if the panel is open.
IN_PANEL = re.compile(
    r"""^\W*(?:
    wi-?fi | wlan | bluetooth | wired | kabel(?:gebunden|verbindung\w*)? | vpn
    | power\ mode | energiemodus | balanced | ausgeglichen | performance | power\ saver
    | energiesparmodus | leistung | night\ light | nachtmodus | nachtlicht
    | dark\ (?:style|mode) | dunkler?\ (?:stil|modus) | do\ not\ disturb | nicht\ stören
    | airplane\ mode | flugzeugmodus | auto\ rotate | automatisch(?:es)?\ drehen
    | (?:no\ |\d+\ )?background\ apps | (?:keine\ |\d+\ )?hintergrund(?:apps|anwendungen)
    | suspend | bereitschaft | restart | neustart | power\ off | ausschalten | log\ out
    | abmelden | switch\ user | benutzer\ wechseln
    | sound\ (?:output|input) | tonausgabe | toneingabe | keyboard\ backlight
    )(?!\w)""",
    re.VERBOSE | re.IGNORECASE,
)
SHORTCUTS = re.compile(
    r"(?:view|anzeigen|customi[sz]e).*shortcuts|tastenkürzel.*(?:anzeigen|anpassen)", re.IGNORECASE
)
CUSTOM = re.compile(r"(?:custom|eigenes?)\s+(?:shortcut|tastenkürzel)", re.IGNORECASE)
COMMAND_FIELD = re.compile(r"^\W*(?:command|befehl)\W*$", re.IGNORECASE)
# While this is there, GNOME records the next keys instead of obeying them.
RECORDS = re.compile(
    r"enter\s+the\s+new\s+shortcut|neues\s+tastenkürzel\s+eingeben"
    r"|\besc\b.*(?:to\s+cancel|abbrechen)|backspace.*disable|rücktaste.*deaktivieren",
    re.IGNORECASE,
)


def shows_panel(texts: Iterable[str]) -> bool:
    return len({text.casefold() for text in texts if IN_PANEL.search(text)}) >= 2


def takes_command(texts: Iterable[str]) -> bool:
    """Whether a text that is typed here could become the command of a shortcut."""
    known = list(texts)
    return any(map(CUSTOM.search, known)) and any(map(COMMAND_FIELD.search, known))


def records_keys(texts: Iterable[str]) -> bool:
    return any(map(RECORDS.search, texts))
