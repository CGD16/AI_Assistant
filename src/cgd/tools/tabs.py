"""Where a new task belongs in a program that is open: in its tab, in a new one, or in a window."""

import re

from cgd.tools.desktop import App
from cgd.tools.windows import Inventory, Window

# The shortcut for an empty tab or document. The program counts first, then its kind.
BY_NAME = {
    "org.gnome.TextEditor": "ctrl+t", "org.xfce.mousepad": "ctrl+t", "mousepad": "ctrl+t",
    "obsidian": "ctrl+t", "md.obsidian.Obsidian": "ctrl+t",
    "alacritty": "", "foot": "", "xterm": "",
}  # fmt: skip
BY_KIND = {
    "WebBrowser": "ctrl+t", "FileManager": "ctrl+t", "TerminalEmulator": "ctrl+shift+t",
    "TextEditor": "ctrl+n", "WordProcessor": "ctrl+n", "Spreadsheet": "ctrl+n",
    "Presentation": "ctrl+n",
}  # fmt: skip
# Here, a new document gets a window of its own, because there are no tabs.
OFFICE = frozenset({"WordProcessor", "Spreadsheet", "Presentation"})
# A new tab always has another title, except for terminals and folders.
RETITLED = OFFICE | {"WebBrowser", "TextEditor"}
WRITTEN_IN = OFFICE | {"TextEditor"}
UNSAVED = re.compile(r"^\s*[*●•]|[*●•]\s*$")
# "Untitled" is missing here: such a document can have contents.
BLANK = re.compile(
    r"neuer tab|new tab|neues dokument|new document|leere seite|about:(?:blank|newtab|home)"
    r"|(?:firefox\s)?startseite|mozilla firefox|firefox(?: nightly)?",
    re.IGNORECASE,
)
SECLUDED = re.compile(
    r"\binkognito|\bincognito|\binprivate\b|privater? (?:modus|tab|fenster)|private browsing",
    re.IGNORECASE,
)


def shortcut(app: App) -> str:
    """For an empty tab or document, or an empty text if none is known."""
    if (keys := BY_NAME.get(app.id)) is not None:
        return keys
    return next((keys for kind, keys in BY_KIND.items() if kind in app.kinds), "")


def is_blank(app: App, title: str) -> bool:
    """Whether a tab is certainly unused. If the title does not tell, it is not."""
    if UNSAVED.search(title):
        return False
    parts = [part.strip() for part in re.split(r"\s[-–—|]\s", title)]
    rest = [part for part in parts if part and part.casefold() not in app.names]
    return bool(title.strip()) and all(BLANK.fullmatch(part) for part in rest)


def is_secluded(app: App, title: str) -> bool:
    """A private window of a browser is kept apart from everything else."""
    return "WebBrowser" in app.kinds and SECLUDED.search(title) is not None


def suitable(
    app: App, windows: list[Window], found: Inventory, *, may_move: bool
) -> tuple[Window | None, str]:
    """The window for a new tab, or why there should be a new window instead."""
    reason = ""
    for window in windows:
        if window.parent:
            continue  # a dialog
        if any(other.parent == window.id for other in found.windows):
            reason = reason or "im offenen Fenster wartet ein Dialog"
        elif is_secluded(app, window.title):
            reason = reason or "das offene Fenster ist ein privates"
        elif not may_move and window.workspace != found.workspace:
            reason = reason or "das offene Fenster liegt auf einer anderen Arbeitsfläche"
        else:
            return window, ""
    return None, reason or "das offene Fenster ist nicht zugänglich"
