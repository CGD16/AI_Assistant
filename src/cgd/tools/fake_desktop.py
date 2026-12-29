"""A desktop for the tests, without mouse, keyboard or screen."""

import io
from collections.abc import Callable
from typing import Any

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
        self.on_play: Callable[[list[list[Any]]], None] = lambda events: None

    def status(self) -> dict[str, Any]:
        return {
            "portal": 2, "has_devices": True, "has_screen": True, "has_frames": True,
            "sees_user": True, "sees_windows": False, "has_permission": False,
        }  # fmt: skip

    def focus(self) -> dict[str, Any]:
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
