"""Finds banners and popups on the screen that are in the way of a task."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Literal

from cgd.domain.overlays import (
    ACCEPT,
    COOKIES,
    DELICATE,
    ESSENTIAL,
    MAILS,
    PATTERNS,
    REJECT,
    SETTINGS,
    Kind,
    concerns,
    is_button,
    label,
)
from cgd.tools.screen import Item

# How far a button may be from the text it belongs to, as parts of the picture.
ACROSS, FAR, NEAR = 0.3, 0.4, 0.2
LONGEST = 200  # characters
# In these programs, any text may be there without being a popup.
NEVER = frozenset({"terminal", "editor", "files"})

Step = Literal["away", "settings", "unclear"]


@dataclass(frozen=True, slots=True)
class Overlay:
    kind: Kind
    step: Step
    button: Item | None = None

    @property
    def name(self) -> str:
        return PATTERNS[self.kind].name


def find(
    items: Sequence[Item],
    size: tuple[int, int],
    request: str,
    *,
    plugin: str,
    title: str,
    left: Collection[Kind] = (),
) -> Overlay | None:
    """The next one to put away, except for those that are `left` or that the request is about."""
    if plugin in NEVER:
        return None
    for kind, pattern in PATTERNS.items():
        if kind in left or concerns(request, kind):
            continue
        # A mail or its preview can offer anything, and its links are no buttons of a popup.
        if kind in ("promo", "cookies") and (plugin == "mail" or MAILS.search(title)):
            continue
        signs = [i for i in items if pattern.sign.search(i.text) and len(i.text) <= LONGEST]
        if kind == "cookies":
            if signs and (found := _cookies(items, signs, size)):
                return found
            continue
        for sign in signs:
            around = [i for i in items if _belongs(i, sign, size, NEAR)]
            if any(DELICATE.search(i.text) for i in around):
                continue
            buttons = [i for i in around if i is not sign and is_button(pattern.buttons, i.text)]
            if buttons:
                return Overlay(kind, "away", min(buttons, key=lambda i: _distance(i, sign)))
            if cross := _cross(items, sign, size):
                return Overlay(kind, "away", cross)
    return None


def _cookies(items: Sequence[Item], signs: Sequence[Item], size: tuple[int, int]) -> Overlay | None:
    near = [
        i
        for i in items
        if any(_belongs(i, s, size, FAR) for s in signs) and not DELICATE.search(i.text)
    ]
    for wanted in (ESSENTIAL, REJECT):
        if found := [i for i in near if is_button(wanted, i.text)]:
            # In a dialog with several, the last one is the button below the explanations.
            return Overlay("cookies", "away", max(found, key=lambda i: i.top))
    if not any(is_button(ACCEPT, i.text) for i in near):
        return None  # only a text about cookies, or a link at the end of the page
    settings = [i for i in near if is_button(SETTINGS, i.text)]
    if len(settings) == 1:
        return Overlay("cookies", "settings", settings[0])
    return Overlay("cookies", "unclear")


def would_consent(
    items: Sequence[Item], size: tuple[int, int], place: tuple[int, int], *texts: str
) -> bool:
    """Whether a click would accept more than the necessary cookies."""
    if not any(is_button(ACCEPT, t) and not is_button(ESSENTIAL, t) for t in texts if label(t)):
        return False
    x, y = place
    spot = Item("", x, y, x, y)
    return any(COOKIES.search(t) for t in texts) or any(
        COOKIES.search(i.text) and _belongs(spot, i, size, FAR) for i in items
    )


def is_there(items: Sequence[Item], overlay: Overlay) -> bool:
    """Whether its button is still at the same place."""
    old = overlay.button
    return old is not None and any(
        label(i.text).casefold() == label(old.text).casefold()
        and abs(i.left - old.left) < 40
        and abs(i.top - old.top) < 40
        for i in items
    )


def _belongs(item: Item, sign: Item, size: tuple[int, int], part: float) -> bool:
    width, height = size
    x, y = item.centre
    return (
        sign.left - ACROSS * width <= x <= sign.right + ACROSS * width
        and abs(y - sign.centre[1]) <= part * height
    )


def _distance(item: Item, sign: Item) -> int:
    return abs(item.centre[0] - sign.centre[0]) + abs(item.centre[1] - sign.centre[1])


def _cross(items: Sequence[Item], sign: Item, size: tuple[int, int]) -> Item | None:
    """The small x to the right of a heading, which must be the only one."""
    height = max(12, sign.bottom - sign.top)
    found = [
        i
        for i in items
        if i.text.strip() in ("x", "X", "×")
        and 0 < i.left - sign.right < ACROSS * size[0]
        and abs(i.centre[1] - sign.centre[1]) <= 1.5 * height
    ]
    return found[0] if len(found) == 1 else None
