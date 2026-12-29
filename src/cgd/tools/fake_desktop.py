"""A desktop for the tests, without mouse, keyboard or screen."""

import io
from collections.abc import Callable
from typing import Any, Literal

from PIL import Image, ImageDraw, ImageFont

from cgd.domain.errors import Interrupted
from cgd.tools.gnome import STOPPED


class FakeDesktop:
    """Implements `Steering`. The texts of the program in front are its screen."""

    def __init__(self, texts: list[str] | None = None, app: str = "", title: str = ""):
        self.texts = texts or []
        self.app = app
        self.title = title
        self.is_password = False
        self.user_is_active = False
        self.played: list[list[Any]] = []
        self.went_on: list[bool] = []
        self.is_started = False
        self.has_clipboard = True
        self.was_forgotten = False
        self.is_touched = True  # since the last own event; the user has answered a question
        self.windows_open: list[dict[str, Any]] | None = None  # None: without the extension
        self.handled: list[tuple[str, list[dict[str, Any]]]] = []
        self.keeps_open = False  # a closed window asks whether to save
        self.on_play: Callable[[list[list[Any]]], None] = lambda events: None

    def status(self) -> dict[str, Any]:
        return {
            "portal": 2, "has_devices": True, "has_screen": True, "has_frames": True,
            "sees_user": True, "sees_windows": False, "has_permission": False,
        }  # fmt: skip

    def add(self, app: str, title: str, **more: Any) -> int:
        """Open a window on top of the others, and return its id."""
        self.windows_open = self.windows_open or []
        number = 700 + len(self.windows_open)
        window: dict[str, Any] = {
            "id": number, "parent": 0, "app_id": app, "app": app, "pid": 0, "title": title,
            "workspace": 1, "monitor": 1, "box": [0, 0, 900, 500], "layer": number, "used": 0,
            "is_active": False, "is_minimized": False, "is_shown": True, **more,
        }  # fmt: skip
        self.windows_open.append(window)
        self.front(number)
        return number

    def front(self, number: int) -> None:
        for window in self.windows_open or []:
            window["is_active"] = window["id"] == number
            if window["is_active"]:
                window["layer"] = 1 + max(w["layer"] for w in self.windows_open or [])
                window |= {"is_shown": True, "is_minimized": False}
        (self.windows_open or []).sort(key=lambda w: not w["is_active"])

    def windows(self) -> dict[str, Any]:
        if self.windows_open is None:
            told = {"app": self.app, "pid": 0, "title": self.title, "is_active": True}
            return {"multi_window_supported": False, "windows": [told] if self.app else []}
        return {
            "multi_window_supported": True, "mode": "normal", "workspace": 1, "workspaces": 2,
            "monitors": [{"box": [0, 0, 900, 500], "work_area": [0, 20, 900, 480]}],
            "stream": {"position": [0, 0], "size": [900, 500]},
            "windows": [dict(w) for w in self.windows_open],
        }  # fmt: skip

    def handle(
        self,
        task: Literal["activate", "place", "close"],
        windows: list[dict[str, Any]],
        cancelled: Callable[[], bool],
        *,
        quiet: float,
        goes_on: bool,
    ) -> list[str]:
        self.went_on.append(goes_on)
        if self.user_is_active:
            raise Interrupted(STOPPED["user"], "OVERRIDE_DETECTED", "source=test")
        self.handled.append((task, windows))
        for wanted in windows:
            if task == "activate":
                self.front(wanted["id"])
            elif task == "close" and not self.keeps_open:
                self.windows_open = [w for w in self.windows_open or [] if w["id"] != wanted["id"]]
            for window in self.windows_open or []:
                if task == "place" and window["id"] == wanted["id"]:
                    is_minimized = wanted["state"] == "minimized"
                    window |= {"is_minimized": is_minimized, "is_shown": not is_minimized}
                    window["box"] = list(wanted["box"])
        return []

    def focus(self) -> dict[str, Any]:
        if self.windows_open is not None:
            active = next((w for w in self.windows_open if w["is_active"]), None)
            if active is None:
                return {"app": "Schreibtisch", "pid": 0, "title": "", "is_password": False}
            return {**active, "is_password": self.is_password, "has_focus": True}
        return {
            "app": self.app, "pid": 0, "title": self.title, "is_password": self.is_password,
            "has_focus": True,
        }  # fmt: skip

    def start(self, cancelled: Callable[[], bool], *, needs_clipboard: bool = False) -> bool:
        self.is_started = True
        return self.has_clipboard

    def play(
        self,
        events: list[list[Any]],
        cancelled: Callable[[], bool],
        *,
        quiet: float,
        goes_on: bool,
    ) -> list[str]:
        self.went_on.append(goes_on)
        if self.user_is_active:
            raise Interrupted(STOPPED["user"], "OVERRIDE_DETECTED", "source=test")
        self.played += events
        self.on_play(events)
        return []

    def is_untouched(self) -> bool:
        return not self.is_touched

    def frame(self) -> bytes:
        image = Image.new("RGB", (900, 500), "white")
        painter, font = ImageDraw.Draw(image), ImageFont.load_default(26)
        for number, text in enumerate(self.texts):
            painter.text((60, 40 + number * 90), text, "black", font)
        data = io.BytesIO()
        image.save(data, "PNG")
        return data.getvalue()

    def close(self) -> None:
        self.is_started = False

    def forget(self) -> None:
        self.close()
        self.was_forgotten = True
