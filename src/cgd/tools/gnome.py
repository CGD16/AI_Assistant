"""The connection to `gnome_helper.py`, which moves the mouse and presses the keys."""

import base64
import json
import os
import queue
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Literal, Protocol

from cgd.domain.errors import Interrupted, ToolError

PYTHON = "/usr/bin/python3"  # has the libraries of GNOME, unlike the one that runs CGD
HELPER = Path(__file__).with_name("gnome_helper.py")
ENVIRONMENT = (
    "HOME", "USER", "LANG", "LANGUAGE", "LC_ALL", "LC_MESSAGES", "XDG_DATA_DIRS", "XDG_DATA_HOME",
    "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "WAYLAND_DISPLAY", "DISPLAY",
    "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP",
)  # fmt: skip
ANSWER_SECONDS = 15
PATIENCE = 30  # seconds to wait until the user has let go
STARTED_BY_USER = 130  # seconds, includes the dialog of GNOME
STOPPED = {
    "user": "Durch Nutzer unterbrochen: Der Nutzer hat Maus oder Tastatur selbst benutzt. "
    "Mach nicht von selbst weiter, sondern sag kurz, wie weit du gekommen bist, und frage, ob du "
    "fortfahren sollst.",
    "stop": "Abgebrochen.",
    "closed": "Durch Nutzer unterbrochen: Die Fernsteuerung wurde in GNOME beendet. Mach nicht von "
    "selbst weiter.",
}


class Steering(Protocol):
    """What the tools need of the desktop. The tests replace it by a page in a browser."""

    def status(self) -> dict[str, Any]: ...

    def focus(self) -> dict[str, Any]: ...

    def start(self, cancelled: Callable[[], bool], *, needs_clipboard: bool = False) -> bool:
        """Whether texts can be pasted. Asks the user again only if that is needed."""
        ...

    def play(
        self,
        events: list[list[Any]],
        cancelled: Callable[[], bool],
        *,
        quiet: float,
        goes_on: bool,
    ) -> list[str]:
        """Returns activity that was noticed, but not taken for the user."""
        ...

    def windows(self) -> dict[str, Any]:
        """All open windows if `multi_window_supported`, otherwise those that programs tell."""
        ...

    def handle(
        self,
        task: Literal["activate", "place", "close"],
        windows: list[dict[str, Any]],
        cancelled: Callable[[], bool],
        *,
        quiet: float,
        goes_on: bool,
    ) -> list[str]:
        """Like `play`, but for windows by their id. Only if `multi_window_supported`."""
        ...

    def look_up(self, app_id: str, terms: Sequence[str]) -> dict[str, Any]:
        """How the search of GNOME finds a program, asked without opening it.

        `term` is what to type, or empty if the search does not know the program. `name` is what
        it shows, in the language of the desktop, and `is_first` says that nothing else can be the
        first result.
        """
        ...

    def is_untouched(self) -> bool:
        """Whether nobody has used mouse or keyboard since the last own event."""
        ...

    def frame(self) -> bytes: ...

    def close(self) -> None: ...

    def forget(self) -> None: ...


class Gnome:
    """Starts the helper when it is needed. Implements `Steering`."""

    def __init__(self, token_file: Path):
        self._token_file = token_file
        self._process: subprocess.Popen[str] | None = None
        self._answers: queue.Queue[dict[str, Any]] = queue.Queue()
        self._lock = threading.Lock()
        self._number = 0
        self._status: dict[str, Any] = {"is_active": True}

    @property
    def has_permission(self) -> bool:
        """Whether GNOME will probably not ask again."""
        return self._token_file.is_file()

    def status(self) -> dict[str, Any]:
        if not self._lock.locked():  # otherwise, it is busy, and the last answer still holds
            self._status = {**self._ask({"op": "status"}), "has_permission": self.has_permission}
        return self._status

    def focus(self) -> dict[str, Any]:
        return self._ask({"op": "focus"})

    def start(self, cancelled: Callable[[], bool], *, needs_clipboard: bool = False) -> bool:
        try:
            token = self._token_file.read_text()
        except OSError:
            token = ""
        request = {"op": "start", "token": token, "needs_clipboard": needs_clipboard}
        answer = self._ask(request, cancelled, STARTED_BY_USER)
        if answer["is_new"]:
            # Each token is only good for one start.
            self._save_token(answer["token"])
        return answer["has_clipboard"]

    def _save_token(self, token: str) -> None:
        if not token:
            return self._token_file.unlink(missing_ok=True)
        try:
            handle = os.open(self._token_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(handle, "w") as file:
                file.write(token)
        except OSError:
            pass  # GNOME asks again next time

    def play(
        self,
        events: list[list[Any]],
        cancelled: Callable[[], bool],
        *,
        quiet: float,
        goes_on: bool,
    ) -> list[str]:
        request = {
            "op": "play", "events": events, "quiet": quiet, "goes_on": goes_on,
            "patience": PATIENCE,
        }  # fmt: skip
        return self._ask(request, cancelled, 60 + len(events) * 0.2)["ignored"]

    def windows(self) -> dict[str, Any]:
        return self._ask({"op": "windows"})

    def handle(
        self,
        task: Literal["activate", "place", "close"],
        windows: list[dict[str, Any]],
        cancelled: Callable[[], bool],
        *,
        quiet: float,
        goes_on: bool,
    ) -> list[str]:
        request = {
            "op": "handle", "task": task, "windows": windows, "quiet": quiet, "goes_on": goes_on,
            "patience": PATIENCE,
        }  # fmt: skip
        return self._ask(request, cancelled, 60)["ignored"]

    def look_up(self, app_id: str, terms: Sequence[str]) -> dict[str, Any]:
        return self._ask({"op": "look_up", "app_id": app_id, "terms": list(terms)})

    def is_untouched(self) -> bool:
        return self._ask({"op": "untouched"})["is_untouched"]

    def frame(self) -> bytes:
        return base64.b64decode(self._ask({"op": "frame"})["png"])

    def close(self) -> None:
        """End the remote control, which also removes the sign in the top bar."""
        process, self._process = self._process, None
        if process and process.stdin:
            process.stdin.close()  # the helper closes the session and ends
            try:
                process.wait(3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    def forget(self) -> None:
        """Control nothing any more, and let GNOME ask again next time."""
        self.close()
        self._token_file.unlink(missing_ok=True)

    def _ask(
        self,
        request: dict[str, Any],
        cancelled: Callable[[], bool] = lambda: False,
        seconds: float = ANSWER_SECONDS,
    ) -> dict[str, Any]:
        with self._lock:
            process = self._running()
            self._number += 1
            number = self._number
            self._send(process, {**request, "id": number})
            deadline = time.monotonic() + seconds
            is_stopping = False
            while True:
                try:
                    answer = self._answers.get(timeout=0.03)
                except queue.Empty:
                    if process.poll() is not None or self._process is not process:
                        raise ToolError("Die Steuerung wurde beendet.", "DISPATCH_FAILED") from None
                    if not is_stopping and cancelled():
                        is_stopping = True
                        self._send(process, {"op": "stop", "id": number})
                        deadline = min(deadline, time.monotonic() + 5)
                    if time.monotonic() > deadline:
                        process.kill()  # better than keys pressed by something that hangs
                        self._process = None
                        raise ToolError(
                            "GNOME hat nicht rechtzeitig geantwortet.", "DISPATCH_FAILED"
                        ) from None
                    continue
                if answer.get("id") == number:
                    break
        if (reason := answer.get("stopped")) is not None:
            message = STOPPED[reason]
            if reason == "stop":
                raise ToolError(message)
            raise Interrupted(message, "OVERRIDE_DETECTED", answer.get("cause", ""))
        if problem := answer.get("problem"):
            raise ToolError(problem, answer.get("code", ""))
        return answer["ok"]

    def _send(self, process: subprocess.Popen[str], request: dict[str, Any]) -> None:
        try:
            assert process.stdin
            process.stdin.write(json.dumps(request) + "\n")
            process.stdin.flush()
        except (OSError, ValueError) as e:
            raise ToolError("Die Steuerung wurde beendet.", "DISPATCH_FAILED") from e

    def _running(self) -> subprocess.Popen[str]:
        if self._process and self._process.poll() is None:
            return self._process
        try:
            process = subprocess.Popen(
                [PYTHON, "-I", str(HELPER)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                env={name: os.environ[name] for name in ENVIRONMENT if name in os.environ},
                start_new_session=True,
            )
        except OSError as e:
            raise ToolError(f"{PYTHON} fehlt, deshalb geht die Steuerung nicht.") from e
        self._process = process
        self._answers = queue.Queue()
        answers = self._answers

        def read() -> None:
            assert process.stdout
            for line in process.stdout:
                answers.put(json.loads(line))

        threading.Thread(target=read, daemon=True).start()
        return process
