"""What is known about all open windows: which there are, where they are, and what covers them."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from PIL import Image, ImageDraw

Box = tuple[int, int, int, int]  # left, top, width, height
State = Literal["normal", "maximized", "minimized"]
Layout = Literal["side_by_side", "stacked", "grid", "left", "right", "maximize", "minimize"]
Size = Literal["", "normal", "maximized", "full"]  # empty: not known
EDGE = 12  # pixels that a maximized window may miss
SAMPLES = 24  # points in each direction, to see whether a window is covered


@dataclass(frozen=True, slots=True)
class Window:
    id: int  # 0 if GNOME does not tell it
    app: str  # as the user knows it
    title: str
    plugin: str = "apps"
    parent: int = 0  # of a dialog
    workspace: int = 0  # from 1; 0 if it is not known
    monitor: int = 0
    box: Box = (0, 0, 0, 0)
    layer: int = 0  # a higher one covers a lower one
    is_active: bool = False
    is_minimized: bool = False
    is_shown: bool = False  # on the current workspace and not minimized, but maybe covered

    def contains(self, x: float, y: float) -> bool:
        left, top, width, height = self.box
        return left <= x < left + width and top <= y < top + height


@dataclass(frozen=True, slots=True)
class Inventory:
    windows: tuple[Window, ...] = ()  # the one that was used last comes first
    is_complete: bool = False  # all windows with their places, otherwise only what programs tell
    mode: str = "normal"  # or "overview", or "dialog" for one of the system
    workspace: int = 0
    workspaces: int = 0
    monitors: tuple[tuple[Box, Box], ...] = ()  # each with the area that windows can use
    region: Box | None = None  # what the shared screen shows

    def of(self, app: str) -> list[Window]:
        return [w for w in self.windows if w.app == app]

    def get(self, window_id: int) -> Window | None:
        return next((w for w in self.windows if window_id and w.id == window_id), None)

    @property
    def shown(self) -> list[Window]:
        """From the lowest to the one on top."""
        return sorted((w for w in self.windows if w.is_shown), key=lambda w: w.layer)

    def at(self, x: float, y: float) -> Window | None:
        """What a click hits at a place of the shared screen, from 0 to 1 in both directions."""
        if self.region is None:
            return None
        left, top, width, height = self.region
        return self._top(left + x * width, top + y * height)

    def _top(self, x: float, y: float) -> Window | None:
        return next((w for w in reversed(self.shown) if w.contains(x, y)), None)

    def is_covered(self, window: Window) -> bool:
        """Whether nothing of it can be seen."""
        left, top, width, height = window.box
        parts = [(n + 0.5) / SAMPLES for n in range(SAMPLES)]
        return window.is_shown and not any(
            self._top(left + a * width, top + b * height) == window for a in parts for b in parts
        )

    def centre(self, window: Window) -> tuple[float, float] | None:
        """On the shared screen, from 0 to 1; None if it is not on this screen."""
        if self.region is None:
            return None
        (left, top, width, height), (x, y, w, h) = self.region, window.box
        across, down = (x + w / 2 - left) / width, (y + h / 2 - top) / height
        return (across, down) if 0 < across < 1 and 0 < down < 1 else None

    def scale(self, width: int) -> float:
        """Pixels of a picture of this width for each unit in which windows are measured."""
        return width / self.region[2] if self.region else 1.0

    def shows_corner(self, window: Window) -> bool:
        """Whether the upper right corner is on the shared screen."""
        if self.region is None:
            return False
        (left, top, width, _), (x, y, w, _) = self.region, window.box
        return y >= top and left < x + w <= left + width

    def pixels_of(self, window: Window, size: tuple[int, int]) -> Box | None:
        """Left, top, right and bottom of what is on a picture of the shared screen."""
        if self.region is None:
            return None
        (left, top, width, height), (x, y, w, h) = self.region, window.box
        across, down = size[0] / width, size[1] / height
        found = (
            max(0, round((x - left) * across)), max(0, round((y - top) * down)),
            min(size[0], round((x + w - left) * across)),
            min(size[1], round((y + h - top) * down)),
        )  # fmt: skip
        return found if found[0] < found[2] and found[1] < found[3] else None

    @property
    def work_area(self) -> Box:
        """Of the shared screen, or else of the one with the active window."""
        for box, area in self.monitors:
            if box == self.region:
                return area
        active = next((w.monitor for w in self.windows if w.is_active), 1)
        return self.monitors[active - 1 if 0 < active <= len(self.monitors) else 0][1]

    def area_of(self, window: Window) -> Box:
        """What a maximized window fills on its screen."""
        if 0 < window.monitor <= len(self.monitors):
            return self.monitors[window.monitor - 1][1]
        return self.work_area

    def size_of(self, window: Window) -> Size:
        """Measured, because not every program says it."""
        if not self.monitors:
            return ""
        area = self.area_of(window)
        whole = next((box for box, inner in self.monitors if inner == area), area)
        if window.is_minimized:
            return "normal"
        if whole != area and _fills(window.box, whole):
            return "full"
        return "maximized" if _fills(window.box, area) else "normal"

    def cover(self, image: Image.Image, is_private: Callable[[Window], bool]) -> bool:
        """Paint over what is visible of private windows. Returns whether there was any."""
        private = {w.id for w in self.windows if is_private(w)}
        if not (self.is_complete and private):
            return False
        shown = self.shown
        if self.mode == "overview" or (self.region is None and any(w.id in private for w in shown)):
            # They could be anywhere on the picture.
            image.paste("black", (0, 0, *image.size))
            return True
        if self.region is None or not any(w.id in private for w in shown):
            return False
        left, top, width, height = self.region
        across, down = image.width / width, image.height / height
        mask = Image.new("L", image.size, 0)
        painter = ImageDraw.Draw(mask)
        for window in shown:  # what lies on top of a private window stays visible
            x, y, w, h = window.box
            corners = (
                (x - left) * across, (y - top) * down,
                (x + w - left) * across, (y + h - top) * down,
            )  # fmt: skip
            painter.rectangle(corners, 255 if window.id in private else 0)
        image.paste("black", (0, 0, *image.size), mask)
        return mask.getbbox() is not None


def _fills(box: Box, area: Box) -> bool:
    left, top, width, height = box
    x, y, w, h = area
    edges = (left - x, top - y, x + w - left - width, y + h - top - height)
    return all(edge <= EDGE for edge in edges)


def inventory(found: Mapping[str, Any], window: Callable[[Mapping[str, Any]], Window]) -> Inventory:
    """From the answer of the helper. `window` knows the programs."""
    windows = tuple(map(window, found["windows"]))
    if not found["multi_window_supported"]:
        return Inventory(windows)
    monitors = tuple((_box(m["box"]), _box(m["work_area"])) for m in found["monitors"])
    return Inventory(
        windows,
        True,
        found["mode"],
        found["workspace"],
        found["workspaces"],
        monitors,
        _region(found["stream"], [box for box, _ in monitors]),
    )


def _region(stream: Mapping[str, Any] | None, monitors: Sequence[Box]) -> Box | None:
    if not stream:
        return None
    width, height = stream["size"]
    if stream["position"] is not None:
        box = (*stream["position"], width, height)
        return box if width and height else None
    # Some versions do not tell the position. Then only one screen may have this size.
    fitting = [m for m in monitors if m[2:] == (width, height)]
    if len(monitors) == 1:
        return monitors[0]
    return fitting[0] if len(fitting) == 1 else None


def _box(values: Sequence[int]) -> Box:
    left, top, width, height = values
    return left, top, width, height


def arranged(layout: Layout, count: int, area: Box) -> list[tuple[State, Box]]:
    """Where each window goes, from left to right and from top to bottom."""
    if layout in ("maximize", "minimize"):
        state: State = "maximized" if layout == "maximize" else "minimized"
        return [(state, area)] * count
    left, top, width, height = area

    def part(column: int, columns: int, row: int, rows: int) -> tuple[State, Box]:
        x, right = width * column // columns, width * (column + 1) // columns
        y, bottom = height * row // rows, height * (row + 1) // rows
        return "normal", (left + x, top + y, right - x, bottom - y)

    if layout in ("left", "right"):
        return [part(0 if layout == "left" else 1, 2, 0, 1)] * count
    if layout == "stacked":
        return [part(0, 1, n, count) for n in range(count)]
    if layout == "grid" and count == 3:
        return [part(0, 2, 0, 1), part(1, 2, 0, 2), part(1, 2, 1, 2)]
    if layout == "grid" and count == 4:
        return [part(n % 2, 2, n // 2, 2) for n in range(count)]
    return [part(n, count, 0, 1) for n in range(count)]
