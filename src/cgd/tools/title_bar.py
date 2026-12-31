"""Finds the buttons in the title bar of a window, and empty places on it, on a fresh picture.

The buttons are only symbols, which no text recognition finds, and every program places them a bit
differently. So their shapes are looked for, never a place calculated. Lengths are in units of the
desktop; `scale` says how many pixels of the picture one of them has.
"""

from collections.abc import Callable
from typing import Any, Literal

import numpy as np
from numpy.typing import NDArray
from PIL import Image

Button = Literal["minimize", "maximize", "close"]
Pixels = tuple[int, int, int, int]  # left, top, right, bottom of a window on the picture

BAR, REACH = 48, 220  # height of a title bar, and how far from the right its buttons may be
CORNER = 50  # from the right edge, within which the cross has to be
SMALL, LARGE = 6, 24  # of a symbol
STEP, STEPS = 64, 120  # from the cross to the next button, and to the one after it
CONTRAST = 45  # of 255; the round background of a button is weaker
PLAIN = 8  # of 255, by which an empty place may vary
SIDES = 110  # of a title bar, on which buttons are likely
EMPTY_BAR, EMPTY_AREA = (24, 14), (60, 40)  # sizes of a place that counts as empty

type _Bits = NDArray[np.bool_]


def find_button(
    image: Image.Image, window: Pixels, scale: float, button: Button
) -> tuple[int, int] | None:
    """The centre of a button, if its symbol is there without doubt."""
    _, top, right, _ = window
    left = max(window[0], round(right - REACH * scale))
    bar = image.convert("L").crop((left, top, right, round(top + BAR * scale)))
    symbols = [
        s
        for s in _symbols(np.asarray(bar, dtype=np.int16), scale)
        if s.bottom < bar.height - 1  # not cut off
    ]
    crosses = [
        s for s in symbols if s.is_cross(scale) and bar.width - s.centre[0] <= CORNER * scale
    ]
    if len(crosses) != 1:
        return None
    cross = crosses[0]
    if button == "close":
        found = [cross]
    elif button == "maximize":
        found = [s for s in symbols if s.is_square(scale) and s.is_beside(cross, STEP, scale)]
    else:
        near = [s for s in symbols if s.is_beside(cross, STEPS, scale)]
        found = [
            s
            for s in near
            if s.is_bar(scale)
            # Three of them on top of each other are a menu.
            and not any(o is not s and abs(o.centre[0] - s.centre[0]) < 6 * scale for o in near)
        ]
    if len(found) != 1:
        return None
    x, y = found[0].centre
    return left + x, top + (cross.centre[1] if button == "minimize" else y)


def free_spot(
    image: Image.Image, window: Pixels, scale: float, is_visible: Callable[[int, int], bool]
) -> tuple[int, int] | None:
    """A place on a window where a click does nothing but bring it to the front.

    Best in the title bar, otherwise in its contents. `is_visible` tells whether a pixel belongs
    to this window and not to one in front of it.
    """
    left, top, right, bottom = window
    grey = np.asarray(image.convert("L"), dtype=np.int16)

    def is_empty(x: int, y: int, size: tuple[int, int]) -> bool:
        dx, dy = (max(3, round(n * scale / 2)) for n in size)
        corners = [(x + a * dx, y + b * dy) for a in (-1, 0, 1) for b in (-1, 0, 1)]
        if not all(
            0 <= a < grey.shape[1] and 0 <= b < grey.shape[0] and is_visible(a, b)
            for a, b in corners
        ):
            return False
        part = grey[y - dy : y + dy + 1, x - dx : x + dx + 1]
        return int(part.max()) - int(part.min()) <= PLAIN

    middle = (left + right) // 2
    side, step = round(SIDES * scale), max(4, round(12 * scale))
    across = sorted(range(left + side, right - side, step), key=lambda x: abs(x - middle))
    for y in (round(top + n * scale) for n in (24, 18, 30)):
        for x in across:
            if is_empty(x, y, EMPTY_BAR):
                return x, y
    step = max(8, round(40 * scale))
    rows = range(round(top + (BAR + 40) * scale), bottom - step, step)
    for y in rows:
        for x in range(left + step, right - step, step):
            if is_empty(x, y, EMPTY_AREA):
                return x, y
    return None


class _Symbol:
    """Points that belong together."""

    def __init__(self, points: list[tuple[int, int]]):
        ys, xs = np.array(points).T
        self.left, self.right = int(xs.min()), int(xs.max())
        self.top, self.bottom = int(ys.min()), int(ys.max())
        self.width, self.height = self.right - self.left + 1, self.bottom - self.top + 1
        # From 0 to 1, in the middle of each point.
        self._u: NDArray[Any] = (xs - self.left + 0.5) / self.width
        self._v: NDArray[Any] = (ys - self.top + 0.5) / self.height

    @property
    def centre(self) -> tuple[int, int]:
        return (self.left + self.right) // 2, (self.top + self.bottom) // 2

    def _is_square_box(self, scale: float) -> bool:
        largest = max(self.width, self.height)
        is_fitting = max(SMALL, SMALL * scale) <= largest <= LARGE * scale
        return is_fitting and min(self.width, self.height) >= 0.75 * largest

    def _has(self, u: float, v: float, reach: float = 0.2) -> bool:
        return bool(((abs(self._u - u) < reach) & (abs(self._v - v) < reach)).any())

    def is_cross(self, scale: float) -> bool:
        if not self._is_square_box(scale):
            return False
        off = np.minimum(abs(self._u - self._v), abs(self._u + self._v - 1))
        corners = [self._has(u, v) for u in (0.1, 0.9) for v in (0.1, 0.9)]
        sides = [self._has(*p, 0.14) for p in ((0.5, 0.05), (0.5, 0.95), (0.05, 0.5), (0.95, 0.5))]
        is_on_lines = float((off <= 0.25).mean()) >= 0.85
        return is_on_lines and all(corners) and self._has(0.5, 0.5) and not any(sides)

    def is_square(self, scale: float) -> bool:
        if not self._is_square_box(scale):
            return False
        edge = np.minimum.reduce([self._u, self._v, 1 - self._u, 1 - self._v])
        sides = [self._has(*p) for p in ((0.5, 0.05), (0.5, 0.95), (0.05, 0.5), (0.95, 0.5))]
        is_on_edge = float((edge <= 0.3).mean()) >= 0.95
        return is_on_edge and all(sides) and not self._has(0.5, 0.5, 0.14)

    def is_bar(self, scale: float) -> bool:
        is_long = SMALL * scale <= self.width <= LARGE * scale
        return is_long and self.height <= max(2, 0.35 * self.width)

    def is_beside(self, cross: "_Symbol", reach: float, scale: float) -> bool:
        """To the left of the cross, at the same height and of a similar size."""
        across = cross.centre[0] - self.centre[0]
        is_near = cross.width < across <= reach * scale
        is_level = abs(cross.centre[1] - self.centre[1]) <= 8 * scale
        return is_near and is_level and 0.5 <= self.width / cross.width <= 2


def _symbols(grey: NDArray[np.int16], scale: float) -> list[_Symbol]:
    if not grey.size:
        return []
    background = np.median(grey[:, -max(1, round(110 * scale)) :])
    difference = abs(grey - background)
    mask: _Bits = difference > max(CONTRAST, 0.4 * float(difference.max()))
    rest = {(int(y), int(x)) for y, x in np.argwhere(mask)}
    found: list[_Symbol] = []
    while rest:
        todo = [rest.pop()]
        points = list(todo)
        while todo:
            y, x = todo.pop()
            for near in [(y + a, x + b) for a in (-1, 0, 1) for b in (-1, 0, 1)]:
                if near in rest:
                    rest.remove(near)
                    todo.append(near)
                    points.append(near)
        if len(points) > 3:
            found.append(_Symbol(points))
    return found
