"""Moves the mouse, presses keys and looks at the screen, always giving way to the user.

A program of its own that runs with the Python of the system, because only that one has the
libraries of GNOME. It reads one JSON request per line and answers with one line each. While a
request is carried out, the line {"op": "stop", "id": its number} ends it.

All control goes through the RemoteDesktop portal: GNOME asks the user, shows a sign in the top bar
and can end the session at any time. Nothing here needs administrator rights.
"""

import base64
import json
import os
import queue
import sys
import threading
import time
from collections import deque
from collections.abc import Iterator
from contextlib import suppress
from importlib import import_module
from typing import Any

PORTAL = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
SESSION = "org.freedesktop.portal.Session"
REMOTE = "org.freedesktop.portal.RemoteDesktop"
CAST = "org.freedesktop.portal.ScreenCast"
CLIPBOARD = "org.freedesktop.portal.Clipboard"
TEXT_TYPES = ["text/plain;charset=utf-8", "UTF8_STRING", "text/plain"]
KEYBOARD, POINTER = 1, 2
SUPER = 0xFFEB
OVERVIEW = ("org.gnome.Shell", "/org/gnome/Shell", "org.gnome.Shell", "OverviewActive")
# The extension of CGD, which runs in the shell itself. Without it, GNOME lists no windows.
WINDOWS = ("org.gnome.Shell", "/io/github/cgd16/Windows", "io.github.cgd16.Windows")
DISPLAYS = ("org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig")
LOGICAL = 1  # layout mode, in which sizes are given after scaling
MONITOR = 1
HIDDEN_CURSOR = 1
UNTIL_REVOKED = 2

CONSENT_SECONDS = 120  # for the dialog in which the user permits remote control
FRAME_SECONDS = 5
FOCUS_SECONDS = 0.8
MAX_NODES = 4000
# GNOME usually notices an own event within this many seconds after it was sent.
DELAY = 0.05
# While it is busy, for example with opening the overview, it takes longer.
GRACE = 0.8
CONFIRM = 0.2  # how long CGD holds still to see whether late echoes end
# GNOME also reports activity without any input, for example when a program stops keeping the screen
# on. A key or a click causes two reports, a hand on the mouse many. After a single one, CGD holds
# still for this long. If a second one follows, it was the user.
HOLD = 1.0
# After CGD has switched windows itself, more is needed to count as the user, for this long.
SETTLING = 1.5
SETTLING_REPORTS, SETTLING_SPAN = 3, 0.15
ACTIVE = ("id", "parent", "app_id", "app", "pid", "title", "workspace")
SAMPLING = 0.015  # how often a thread asks GNOME for the last activity
SAME_CAUSE = 0.1  # between a change of the session and the activity it causes
OVERVIEW_SECONDS = 4
ACTIVATE_SECONDS = 2
MOVED = 0.35  # until a window has reached its place, also with animations
TOLERANCE = 40  # pixels that a window may be off, such as a terminal that keeps whole lines
PASTE_SECONDS = 3
# After so many own events, it listens for the user that long. Own events hide those of the user
# that happen at the same moment, so there must be enough time without any.
BURST = 6
LISTEN = 0.06


class Stopped(Exception):
    """The request ends early: "user", "stop" or "closed". `cause` helps to find false alarms."""

    def __init__(self, reason: str, cause: str = ""):
        super().__init__(reason)
        self.cause = cause


class Problem(Exception):
    """The message is shown to the user."""

    def __init__(self, message: str, code: str = ""):
        super().__init__(message)
        self.code = code


class Stop:
    """Ends the requests up to a certain number, also one that has not begun yet."""

    def __init__(self) -> None:
        self.current = 0
        self.last = -1

    def is_set(self) -> bool:
        return self.current <= self.last


class Activity:
    """Judges whether activity that GNOME reports comes from the user, from CGD or from GNOME.

    GNOME only says how long ago the last activity was, neither what it was nor from which device.
    So a history of these reports is compared with what CGD has sent itself. All times are on the
    clock of `time.monotonic`.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seen: deque[tuple[float, float]] = deque(maxlen=2000)  # earliest and latest time
        self._own: deque[float] = deque(maxlen=500)
        self._session: deque[float] = deque(maxlen=50)  # changes that count as activity
        self.last_kind = ""  # of the last own event
        self.settles_until = 0.0
        self.judged = 0.0  # what was before is settled

    def report(self, before: float, idle: float, after: float) -> None:
        """GNOME was asked between `before` and `after`, and answered in whole milliseconds."""
        earliest, latest = before - idle - 0.001, after - idle
        with self._lock:
            if self._seen and earliest <= self._seen[-1][1] + 0.001:  # the same as before
                low, high = self._seen[-1]
                self._seen[-1] = (max(low, min(earliest, high)), max(low, min(high, latest)))
            else:
                self._seen.append((earliest, latest))

    def sent(self, kind: str) -> None:
        with self._lock:
            self._own.append(time.monotonic())
            self.last_kind = kind

    def session_changed(self) -> None:
        with self._lock:
            self._session.append(time.monotonic())

    @property
    def last_own(self) -> float:
        return self._own[-1] if self._own else 0.0

    def foreign(self, since: float) -> tuple[list[float], bool]:
        """Reports that CGD has not caused, and whether late echoes may still be arriving."""
        with self._lock:
            # What came after a report cannot be known before, so the latest time counts.
            seen = [s for s in self._seen if s[1] > since]
            own, session = list(self._own), list(self._session)
        now = time.monotonic()

        def has_echo(sent: float) -> bool:
            return any(low <= sent + DELAY and high >= sent - 0.003 for low, high in seen)

        rest = [
            (low, high)
            for low, high in seen
            if not any(low <= sent + DELAY and high >= sent - 0.003 for sent in own)
            and not any(low - SAME_CAUSE <= change <= high + SAME_CAUSE for change in session)
        ]
        recent = [sent for sent in own if sent > max(since, self.last_own - GRACE)]
        is_slow = any(sent < now - DELAY and not has_echo(sent) for sent in recent)
        late = [s for s in rest if any(s[1] > sent and s[0] - sent <= GRACE for sent in own)]
        if is_slow and late:
            # Echoes arrive in the rhythm in which the events were sent.
            rhythm = min(0.3, recent[-1] - recent[0])
            if late[-1][0] - late[0][1] <= rhythm + 0.08:
                left = [low for low, _ in rest if low > late[-1][0]]
                return left, not left and now - late[-1][1] < CONFIRM
        return [low for low, _ in rest], False

    def is_user(self, reports: list[float]) -> bool:
        """Two reports in a row, or more if CGD has just switched windows."""
        if not reports:
            return False
        row = [reports[-1]]
        for report in reversed(reports[:-1]):
            if row[-1] - report > HOLD:
                break
            row.append(report)
        if row[-1] < self.settles_until:
            return len(row) >= SETTLING_REPORTS and row[0] - row[-1] >= SETTLING_SPAN
        return len(row) >= 2

    def describe(self, reports: list[float], phase: str) -> str:
        """For the list of actions. GNOME tells neither the device nor how far the mouse moved."""
        since_own = f"{(reports[0] - self.last_own) * 1000:.0f}" if self._own else "none"
        return (
            f"source=gnome-idle-monitor phase={phase} reports={len(reports)} "
            f"span_ms={(reports[-1] - reports[0]) * 1000:.0f} since_own_event_ms={since_own} "
            f"last_own_event={self.last_kind or 'none'} "
            f"after_window_switch={'yes' if reports[0] < self.settles_until else 'no'} "
            "delta_px=unavailable"
        )


class Desktop:
    def __init__(self, stop: Stop):
        gi: Any = import_module("gi")
        gi.require_version("Gio", "2.0")
        self.gio: Any = import_module("gi.repository.Gio")
        self.glib: Any = import_module("gi.repository.GLib")
        self.bus: Any = self.gio.bus_get_sync(self.gio.BusType.SESSION)
        self.stop = stop
        self.session = ""
        self.stream = 0
        self.size = (0, 0)
        self.place_of_stream: list[int] | None = None  # not every version tells it
        self.scale = 1.0  # by which GNOME divides positions that it gets
        self.token = ""
        self.activity = Activity()
        self.last_user = 0.0  # when the user was last noticed
        self.ignored: list[str] = []  # activity that was not from the user
        self._is_nudged = False  # the pointer might have been moved a little
        self._is_searching = False  # texts are meant for the overview
        self._is_watching = threading.Event()
        self.position: tuple[float, float] | None = None
        self.has_clipboard = False
        self.clipboard_refused = False
        self._text = ""  # what a program gets when it pastes
        self._transfers = 0
        self._count = 0
        self._quiet = HOLD
        self._signals: list[int] = []

    # D-Bus

    def call(self, name: str, path: str, interface: str, method: str, arguments: Any = None) -> Any:
        result = self.bus.call_sync(
            name, path, interface, method, arguments, None, self.gio.DBusCallFlags.NONE, 5000, None
        )
        return result.unpack()

    def read(self, name: str, path: str, interface: str, prop: str) -> Any:
        """A property, or None if there is no such thing."""
        try:
            arguments = self.glib.Variant("(ss)", (interface, prop))
            found = self.call(name, path, "org.freedesktop.DBus.Properties", "Get", arguments)
            return found[0]
        except self.glib.Error:
            return None

    def request(self, interface: str, method: str, signature: str, *values: Any) -> dict[str, Any]:
        """Call a portal method that answers later, possibly after asking the user."""
        self._count += 1
        token = f"cgd{self._count}"
        sender = self.bus.get_unique_name()[1:].replace(".", "_")
        path = f"{PORTAL_PATH}/request/{sender}/{token}"
        answers: list[tuple[int, dict[str, Any]]] = []

        def answered(*event: Any) -> None:
            answers.append(event[5].unpack())

        subscription = self.bus.signal_subscribe(
            PORTAL, "org.freedesktop.portal.Request", "Response", path, None, 0, answered
        )
        try:
            *before, options = values
            options["handle_token"] = self.glib.Variant("s", token)
            arguments = self.glib.Variant(signature, (*before, options))
            self.call(PORTAL, PORTAL_PATH, interface, method, arguments)
            deadline = time.monotonic() + CONSENT_SECONDS
            while not answers:
                self.pump()
                if self.stop.is_set():
                    raise Stopped("stop")
                if time.monotonic() > deadline:
                    message = "Die Freigabe von GNOME wurde nicht beantwortet."
                    raise Problem(message, "PORTAL_DENIED")
                time.sleep(0.02)
        finally:
            self.bus.signal_unsubscribe(subscription)
        code, results = answers[0]
        if code:
            message = "Die Fernsteuerung wurde im Fenster von GNOME nicht erlaubt."
            raise Problem(message, "PORTAL_DENIED")
        return results

    def pump(self) -> None:
        """Let signals arrive."""
        context = self.glib.MainContext.default()
        while context.iteration(False):
            pass

    # Session

    def start(self, token: str, needs_clipboard: bool) -> dict[str, Any]:
        """Ask GNOME for control. With a valid token of an earlier session, it does not ask."""
        found = self._start(token)
        if needs_clipboard and not self.has_clipboard and not self.clipboard_refused:
            # The permission of the token is from a time or a dialog without the clipboard.
            self.close()
            found = self._start("")
            self.clipboard_refused = not self.has_clipboard
        return {**found, "has_clipboard": self.has_clipboard}

    def _start(self, token: str) -> dict[str, Any]:
        self.pump()
        if self.session:
            return {"token": self.token, "is_new": False}
        variant = self.glib.Variant
        found = self.request(
            REMOTE, "CreateSession", "(a{sv})", {"session_handle_token": variant("s", "cgd")}
        )
        session = found["session_handle"]
        listen = self.bus.signal_subscribe
        self._signals = [
            listen(PORTAL, SESSION, "Closed", session, None, 0, self._ended),
            listen(PORTAL, CLIPBOARD, "SelectionTransfer", PORTAL_PATH, None, 0, self._hand_over),
        ]
        self.session = session
        try:
            options = {
                "types": variant("u", KEYBOARD | POINTER),
                "persist_mode": variant("u", UNTIL_REVOKED),
            }
            if token:
                options["restore_token"] = variant("s", token)
            self.request(REMOTE, "SelectDevices", "(oa{sv})", session, options)
            sources = {
                "types": variant("u", MONITOR),
                "multiple": variant("b", False),
                "cursor_mode": variant("u", HIDDEN_CURSOR),
            }
            self.request(CAST, "SelectSources", "(oa{sv})", session, sources)
            with suppress(self.glib.Error):  # older versions have no clipboard
                arguments = variant("(oa{sv})", (session, {}))
                self.call(PORTAL, PORTAL_PATH, CLIPBOARD, "RequestClipboard", arguments)
            results = self.request(REMOTE, "Start", "(osa{sv})", session, "", {})
            if results.get("devices", 0) & (KEYBOARD | POINTER) != KEYBOARD | POINTER:
                raise Problem(
                    "Im Fenster von GNOME wurden Maus und Tastatur nicht freigegeben. Beim "
                    "nächsten Versuch fragt GNOME wieder: Wähle dort den Bildschirm und schalte "
                    "„Fernzugriff zulassen“ ein.",
                    "PORTAL_DENIED",
                )
            if not results.get("streams"):
                raise Problem(
                    "Im Fenster von GNOME wurde kein Bildschirm ausgewählt. Beim nächsten Versuch "
                    "fragt GNOME wieder.",
                    "PORTAL_DENIED",
                )
        except BaseException:
            self.close()
            raise
        self.stream, properties = results["streams"][0]
        self.size = tuple(properties.get("size", (0, 0)))
        position = properties.get("position")
        self.place_of_stream = list(position) if position else None
        self.token = results.get("restore_token", "")
        self.has_clipboard = bool(results.get("clipboard_enabled", False))
        self.position = None
        self._is_watching.set()
        return {"token": self.token, "is_new": True}

    def _ended(self, *_: Any) -> None:
        """The user has ended the remote control in the top bar of GNOME."""
        self.session = ""

    def close(self) -> dict[str, Any]:
        self._is_watching.clear()
        self.pump()
        session, self.session = self.session, ""
        if session:
            with suppress(self.glib.Error):  # already gone
                self.call(PORTAL, session, SESSION, "Close")
        while self._signals:
            self.bus.signal_unsubscribe(self._signals.pop())
        self._text = ""
        return {}

    def _check_session(self) -> None:
        self.pump()
        if not self.session:
            raise Stopped("closed", "source=gnome-top-bar")

    # The user has priority

    def last_activity(self) -> float:
        """When anybody last used mouse or keyboard, on the clock of `time.monotonic`."""
        name = "org.gnome.Mutter.IdleMonitor"
        path = "/org/gnome/Mutter/IdleMonitor/Core"
        while True:
            before = time.monotonic()
            idle = self.call(name, path, name, "GetIdletime")[0] / 1000
            after = time.monotonic()
            if after - before < 0.02:  # otherwise GNOME was busy: too inaccurate
                self.activity.report(before, idle, after)
                return before - idle
            if self.stop.is_set():
                raise Stopped("stop")

    def watch(self) -> None:
        """Runs in a thread, so that nothing is missed between two requests or while looking."""
        context = self.glib.MainContext.new()
        context.push_thread_default()

        def changed(*event: Any) -> None:
            if "InhibitedActions" in event[5].unpack()[1]:
                self.activity.session_changed()

        manager = "org.gnome.SessionManager"
        self.bus.signal_subscribe(
            manager, "org.freedesktop.DBus.Properties", "PropertiesChanged",
            "/org/gnome/SessionManager", None, 0, changed,
        )  # fmt: skip
        while True:
            self._is_watching.wait()
            while context.iteration(False):
                pass
            with suppress(self.glib.Error, Stopped):
                self.last_activity()
            time.sleep(SAMPLING)

    def check_user(self, phase: str, quiet: float = HOLD) -> None:
        """Hold still as long as it is unclear who was active, and give way to the user."""
        activity = self.activity
        while True:
            self.last_activity()
            reports, is_echoing = activity.foreign(activity.judged)
            if activity.is_user(reports):
                self.last_user = reports[-1]
                raise Stopped("user", activity.describe(reports, phase))
            if not (reports or is_echoing):
                break
            patience = quiet if reports and reports[-1] < activity.settles_until else HOLD
            if reports and time.monotonic() - reports[-1] > patience:
                self.ignored.append(activity.describe(reports, phase))
                self._is_nudged = True
                if self._is_searching and not self.read(*OVERVIEW):
                    # What follows would be typed into the program in front.
                    raise Stopped("user", activity.describe(reports, "overview_closed"))
                activity.judged = time.monotonic()
                break
            if self.stop.is_set():
                raise Stopped("stop")
            self._check_session()
            time.sleep(0.01)

    def wait_for_user(self, quiet: float, patience: float) -> None:
        """Wait until the user has not used mouse and keyboard for a while."""
        deadline = time.monotonic() + patience
        while True:
            self.last_activity()
            reports, _ = self.activity.foreign(self.activity.judged)
            if reports:
                self.last_user = max(self.last_user, reports[-1])
            if time.monotonic() - self.last_user >= quiet:
                return
            if self.stop.is_set():
                raise Stopped("stop")
            self._check_session()
            if time.monotonic() > deadline:
                raise Stopped("user", self.activity.describe([self.last_user], "waiting"))
            time.sleep(0.05)

    def is_untouched(self) -> dict[str, Any]:
        """Whether nobody has used mouse or keyboard since the last own event."""
        if not self.session:
            return {"is_untouched": False}
        self.last_activity()
        reports, _ = self.activity.foreign(self.activity.last_own)
        return {"is_untouched": bool(self.activity.last_own) and not reports}

    def listen(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while True:
            if self.stop.is_set():
                raise Stopped("stop")
            self._check_session()
            self.check_user("during_input", self._quiet)
            rest = end - time.monotonic()
            if rest <= 0:
                return
            time.sleep(min(rest, 0.02))

    # Input

    def play(
        self, events: list[list[Any]], quiet: float, patience: float, goes_on: bool
    ) -> dict[str, Any]:
        """Carry out mouse and keyboard events, until the user does something.

        If this goes on with something begun before, the user must not have done anything since.
        Otherwise, for example after a click on "Erlauben", it waits until they have finished.
        """
        self._begin(quiet, patience, goes_on)
        if any(event[0] == "move" for event in events):
            self.scale = self._scale()
        held: list[list[Any]] = []
        count = 0
        try:
            for event in self._smooth(events):
                if event[0] == "wait":
                    self.listen(event[1] / 1000)
                    continue
                if event[0] == "overview":
                    self._overview(event[1])
                    continue
                if event[0] == "paste":
                    self._paste(event[1], event[2])
                    continue
                if event[0] in ("key", "button"):
                    opposite = [event[0], event[1], 0]
                    if event[2]:
                        held.append(opposite)
                    elif opposite in held:
                        held.remove(opposite)
                if self.stop.is_set():
                    raise Stopped("stop")
                if event[:1] + event[2:] == ["button", 1] and self._is_nudged and self.position:
                    self._send(["move", *self.position])
                self._send(event)
                count += 1
                if count % BURST == 0 or event[0] in ("move", "button"):
                    self.listen(DELAY + LISTEN if event[0] != "move" else 0.02)
            self.listen(DELAY + LISTEN)
        finally:
            for event in reversed(held):  # no key may stay pressed
                if self.session:
                    self._send(event)
        return {"ignored": self.ignored}

    def _scale(self) -> float:
        """How much the shared screen is enlarged, or 1 if positions are not divided by that.

        The portal tells the size of the screen after scaling, and refuses positions beyond it. But
        Mutter takes them for real pixels and divides them once more, so that at 133 %, every click
        would land at three quarters of the way.
        """
        try:
            found = self.call(*DISPLAYS, DISPLAYS[0], "GetCurrentState")
        except self.glib.Error:
            return 1.0
        _, _, screens, properties = found
        if properties.get("layout-mode", LOGICAL) != LOGICAL:
            return 1.0
        for x, y, scale, *_ in screens:
            if len(screens) == 1 or [x, y] == self.place_of_stream:
                return scale
        return 1.0

    def _begin(self, quiet: float, patience: float, goes_on: bool) -> None:
        self._check_session()
        self.ignored, self._quiet, self._is_searching = [], quiet, False
        if goes_on:
            self.check_user("between_inputs", quiet)
        else:
            self.wait_for_user(quiet, patience)
        self.activity.judged = time.monotonic()

    # Windows

    def _windows(self) -> dict[str, Any] | None:
        """All windows, or None without the extension."""
        try:
            return json.loads(self.call(*WINDOWS, "List")[0])
        except self.glib.Error:
            return None

    def windows(self) -> dict[str, Any]:
        """What is known about the open windows. Without the extension, not all are found."""
        if found := self._windows():
            position = self.place_of_stream
            stream = {"position": position, "size": self.size} if self.session else None
            return {"multi_window_supported": True, "stream": stream, **found}
        return {"multi_window_supported": False, "windows": self._told_windows()}

    def handle(
        self, task: str, windows: list[dict[str, Any]], quiet: float, patience: float, goes_on: bool
    ) -> dict[str, Any]:
        """Activate, place or close windows one after the other, until the user does something."""
        self._begin(quiet, patience, goes_on)
        for window in windows:
            self.listen(0.02)
            self._change(task, window)
        if task == "activate":
            self._wait_until_active(windows[-1]["id"])
        self.listen(MOVED)
        if task == "place" and (missed := self._missed(windows)):
            for window in missed:  # programs may answer late, for example after being maximized
                self.listen(0.02)
                self._change(task, window)
            self.listen(MOVED)
        return {"ignored": self.ignored}

    def _change(self, task: str, window: dict[str, Any]) -> None:
        variant, number = self.glib.Variant, window["id"]
        try:
            match task:
                case "activate":
                    self.call(*WINDOWS, "Activate", variant("(t)", (number,)))
                case "place":
                    values = (number, window["state"], tuple(window["box"]))
                    self.call(*WINDOWS, "Place", variant("(ts(iiii))", values))
                case "close":
                    self.call(*WINDOWS, "Close", variant("(t)", (number,)))
                case _:
                    raise ValueError(task)
        except self.glib.Error as e:
            message = "Dieses Fenster gibt es nicht mehr."
            raise Problem(message, "WINDOW_GONE") from e

    def _wait_until_active(self, number: int) -> None:
        end = time.monotonic() + ACTIVATE_SECONDS
        while True:
            found = self._windows() or {"windows": []}
            # A dialog of the window gets the focus instead of it.
            if any(w["is_active"] and number in (w["id"], w["parent"]) for w in found["windows"]):
                return
            if time.monotonic() > end:
                message = "GNOME hat das Fenster nicht in den Vordergrund geholt."
                raise Problem(message, "FOCUS_FAILED")
            self.listen(0.05)

    def _missed(self, windows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Windows that are not where they should be."""
        places = {w["id"]: w["box"] for w in (self._windows() or {"windows": []})["windows"]}
        return [
            w
            for w in windows
            if w["state"] == "normal"
            and w["id"] in places
            and any(abs(a - b) > TOLERANCE for a, b in zip(places[w["id"]], w["box"], strict=True))
        ]

    def _has_accessibility(self) -> bool:
        """Without this service, the library would end the whole program."""
        bus = ("org.a11y.Bus", "/org/a11y/bus", "org.a11y.Status", "IsEnabled")
        return self.read(*bus) is not None

    def _told_windows(self) -> list[dict[str, Any]]:
        """What programs tell through the accessibility interface: neither all nor where."""
        gi: Any = import_module("gi")
        found: list[dict[str, Any]] = []
        if not self._has_accessibility():
            return found
        try:
            gi.require_version("Atspi", "2.0")
            atspi: Any = import_module("gi.repository.Atspi")
            for app in _children(atspi.get_desktop(0)):
                name = app.get_name() or ""
                if name == "gnome-shell":
                    continue
                for window in _children(app):
                    states = window.get_state_set()
                    found.append(
                        {
                            "app": name,
                            "pid": app.get_process_id(),
                            "title": window.get_name() or "",
                            "is_active": states.contains(atspi.StateType.ACTIVE),
                        }
                    )
        except (self.glib.Error, ImportError, ValueError):
            pass
        return found

    # Switching without the extension

    def _overview(self, wish: bool | str) -> None:
        """Open the overview, or wait until it has closed because a program was chosen in it.

        Nothing is typed before it is really open: that would end up in the program in front.
        "stays" goes on in the open overview, and "close" leaves it if it is still open.
        """
        if wish == "stays":
            if not self.read(*OVERVIEW):
                raise Stopped("user", "source=gnome-overview phase=overview_closed")
            self._is_searching = True
            return
        if wish == "close":
            self._is_searching = False
            if self.read(*OVERVIEW):
                self._press_super()
            return
        opens = bool(wish)
        self.activity.settles_until = float("inf")
        self._is_searching = False
        try:
            self._toggle_overview(opens)
            self._is_searching = opens
        finally:
            self.activity.settles_until = time.monotonic() + SETTLING

    def _toggle_overview(self, opens: bool) -> None:
        if opens and not self.read(*OVERVIEW):
            self._press_super()
        end = time.monotonic() + OVERVIEW_SECONDS
        while bool(self.read(*OVERVIEW)) != opens:
            if time.monotonic() > end:
                if opens:
                    message = "Die Übersicht von GNOME hat sich nicht geöffnet."
                    raise Problem(message, "OVERVIEW_FAILED")
                self._press_super()  # closes it again
                message = "Die Suche von GNOME hat das Programm nicht gefunden."
                raise Problem(message, "SEARCH_NO_MATCH")
            self.listen(0.05)

    def _press_super(self) -> None:
        for state in (1, 0):
            self._send(["key", SUPER, state])

    def _paste(self, text: str, shortcut: list[int]) -> None:
        """Offer a text to the clipboard, and let the program in front take it from there."""
        self._text, self._transfers = text, 0
        types = self.glib.Variant("as", TEXT_TYPES)
        arguments = self.glib.Variant("(oa{sv})", (self.session, {"mime_types": types}))
        self.call(PORTAL, PORTAL_PATH, CLIPBOARD, "SetSelection", arguments)
        self.listen(0.15)
        before = self._transfers  # GNOME itself may already have taken it
        for state, codes in ((1, shortcut), (0, list(reversed(shortcut)))):
            for code in codes:
                self._send(["key", code, state])
        end = time.monotonic() + PASTE_SECONDS
        while self._transfers == before and time.monotonic() < end:
            self.listen(0.05)
        self.listen(0.3)

    def _hand_over(self, *event: Any) -> None:
        session, _, serial = event[5].unpack()
        if session != self.session:
            return
        variant = self.glib.Variant
        result, handles = self.bus.call_with_unix_fd_list_sync(
            PORTAL, PORTAL_PATH, CLIPBOARD, "SelectionWrite",
            variant("(ou)", (session, serial)), None,
            self.gio.DBusCallFlags.NONE, 5000, None, None,
        )  # fmt: skip
        is_written = True
        try:
            with os.fdopen(handles.get(result.unpack()[0]), "wb") as file:
                file.write(self._text.encode())
        except OSError:
            is_written = False
        arguments = variant("(oub)", (session, serial, is_written))
        self.call(PORTAL, PORTAL_PATH, CLIPBOARD, "SelectionWriteDone", arguments)
        self._transfers += 1

    def _smooth(self, events: list[list[Any]]) -> Iterator[list[Any]]:
        """Move the pointer visibly, so that the user sees what will be clicked."""
        for event in events:
            if event[0] == "move" and self.position:
                (x, y), steps = self.position, 8
                for i in range(1, steps):
                    part = i / steps
                    place = x + (event[1] - x) * part, y + (event[2] - y) * part
                    if max(place) * self.scale < 1:  # otherwise it would jump back and forth
                        yield ["move", *place]
            yield event

    def _send(self, event: list[Any]) -> None:
        kind, *values = event
        variant = self.glib.Variant
        match kind:
            case "move":
                return self._move(values[0], values[1])
            case "button":
                method = "NotifyPointerButton"
                arguments = variant("(oa{sv}iu)", (self.session, {}, *values))
            case "scroll":
                method = "NotifyPointerAxisDiscrete"
                arguments = variant("(oa{sv}ui)", (self.session, {}, *values))
            case "key":
                method = "NotifyKeyboardKeysym"
                arguments = variant("(oa{sv}iu)", (self.session, {}, *values))
            case _:
                raise ValueError(kind)
        self._notify(method, arguments)
        self.activity.sent(kind)

    def _move(self, x: float, y: float) -> None:
        """Set the pointer to a place of the screen, from 0 to 1 in both directions."""
        variant = self.glib.Variant
        goal = [part * size for part, size in zip((x, y), self.size, strict=True)]
        sent = [
            max(0.0, min(value * self.scale, size - 1))
            for value, size in zip(goal, self.size, strict=True)
        ]
        arguments = variant("(oa{sv}udd)", (self.session, {}, self.stream, *sent))
        self._notify("NotifyPointerMotionAbsolute", arguments)
        # The portal lets no position through that would lead further, but a distance.
        rest = [value - reached / self.scale for value, reached in zip(goal, sent, strict=True)]
        if any(abs(value) > 1 for value in rest):
            arguments = variant("(oa{sv}dd)", (self.session, {}, *rest))
            self._notify("NotifyPointerMotion", arguments)
        self.position = (x, y)
        self._is_nudged = False
        self.activity.sent("move")

    def _notify(self, method: str, arguments: Any) -> None:
        """Returns only if GNOME has accepted the input."""
        try:
            self.call(PORTAL, PORTAL_PATH, REMOTE, method, arguments)
        except self.glib.Error as e:
            self.pump()
            if not self.session:
                raise Stopped("closed", "source=gnome-top-bar") from e
            message = f"GNOME hat eine Eingabe abgelehnt: {e.message}"
            raise Problem(message, "DISPATCH_FAILED") from e

    # Looking

    def frame(self) -> dict[str, Any]:
        """One picture of the shared screen."""
        self._check_session()
        gi: Any = import_module("gi")
        gi.require_version("Gst", "1.0")
        gi.require_version("GstApp", "1.0")
        gst: Any = import_module("gi.repository.Gst")
        import_module("gi.repository.GstApp")
        gst.init(None)
        arguments = self.glib.Variant("(oa{sv})", (self.session, {}))
        result, handles = self.bus.call_with_unix_fd_list_sync(
            PORTAL, PORTAL_PATH, CAST, "OpenPipeWireRemote", arguments, None,
            self.gio.DBusCallFlags.NONE, 5000, None, None,
        )  # fmt: skip
        handle = handles.get(result.unpack()[0])
        pipeline: Any = None
        try:
            pipeline = gst.parse_launch(
                f"pipewiresrc fd={handle} path={self.stream} always-copy=true ! videoconvert "
                "! pngenc compression-level=1 ! appsink name=sink max-buffers=1 sync=false"
            )
            pipeline.set_state(gst.State.PLAYING)
            sample = pipeline.get_by_name("sink").try_pull_sample(FRAME_SECONDS * gst.SECOND)
            if sample is None:
                raise Problem("Der Bildschirm ließ sich nicht aufnehmen.")
            buffer = sample.get_buffer()
            data = buffer.extract_dup(0, buffer.get_size())
        finally:
            if pipeline is not None:
                pipeline.set_state(gst.State.NULL)
            os.close(handle)
        return {"png": base64.b64encode(data).decode()}

    def focus(self) -> dict[str, Any]:
        """The active window and whether the cursor is in a password field.

        The extension knows the window for certain. Only the program itself knows the field.
        """
        if (found := self._windows()) is None:
            return self._told_focus(0)
        if found["mode"] == "dialog":  # of the system, perhaps for a password
            told = self._told_focus(0)
            return {**told, "app": "gnome-shell", "pid": 0, "title": ""}
        active = next((w for w in found["windows"] if w["is_active"]), None)
        if active is None or found["mode"] == "overview":
            # Not unknown, but none: the desktop or the overview of GNOME.
            return {**self._told_focus(-1), "app": "Schreibtisch", "is_desktop": True}
        told = self._told_focus(active["pid"])
        return {**told, **{key: active[key] for key in ACTIVE}}

    def _told_focus(self, pid: int) -> dict[str, Any]:
        """What programs tell about the active window, or only the one with this process.

        Many only do so if the accessibility interface of GNOME is on.
        """
        nothing = {"app": "", "pid": 0, "title": "", "is_password": False, "has_focus": False}
        gi: Any = import_module("gi")
        if not self._has_accessibility():
            return nothing
        try:
            gi.require_version("Atspi", "2.0")
            atspi: Any = import_module("gi.repository.Atspi")
            desktop = atspi.get_desktop(0)
            deadline = time.monotonic() + FOCUS_SECONDS
            apps = list(_children(desktop))
            if pid:
                # In Flatpak, a program knows itself by another number.
                apps = [a for a in apps if a.get_process_id() == pid] or (apps if pid > 0 else [])
            for app in apps:
                for window in _children(app):
                    if not window.get_state_set().contains(atspi.StateType.ACTIVE):
                        continue
                    focused = _focused(window, atspi, deadline)
                    return {
                        "app": app.get_name() or "",
                        "pid": app.get_process_id(),
                        "title": window.get_name() or "",
                        "is_password": focused is not None
                        and focused.get_role() == atspi.Role.PASSWORD_TEXT,
                        "has_focus": focused is not None,
                    }
        except (self.glib.Error, ImportError, ValueError):
            pass  # the interface is off, or the program has just ended
        return nothing

    def status(self) -> dict[str, Any]:
        devices = self.read(PORTAL, PORTAL_PATH, REMOTE, "AvailableDeviceTypes")
        try:
            self.last_activity()
            sees_user = True
        except self.glib.Error:
            sees_user = False
        return {
            "portal": self.read(PORTAL, PORTAL_PATH, REMOTE, "version") or 0,
            "has_clipboard": bool(self.read(PORTAL, PORTAL_PATH, CLIPBOARD, "version")),
            "has_devices": (devices or 0) & 3 == 3,
            "has_screen": bool(self.read(PORTAL, PORTAL_PATH, CAST, "version")),
            "has_frames": _has_gstreamer(),
            "sees_user": sees_user,
            "sees_windows": bool(
                self.read("org.a11y.Bus", "/org/a11y/bus", "org.a11y.Status", "IsEnabled")
            ),
            "lists_windows": self._windows() is not None,
            "is_active": bool(self.session),
        }


def _children(node: Any) -> Iterator[Any]:
    for i in range(node.get_child_count()):
        if (child := node.get_child_at_index(i)) is not None:
            yield child


def _focused(window: Any, atspi: Any, deadline: float) -> Any:
    waiting = [window]
    for _ in range(MAX_NODES):
        if not waiting or time.monotonic() > deadline:
            return None
        node = waiting.pop()
        states = node.get_state_set()
        if states.contains(atspi.StateType.FOCUSED) and node is not window:
            return node
        if states.contains(atspi.StateType.SHOWING) or node is window:
            waiting.extend(_children(node))
    return None


def _look_up(app_id: str, terms: list[str]) -> dict[str, Any]:
    """Asks the library that also answers the search of GNOME, in the same language."""
    unknown = {"term": "", "name": "", "is_first": False}
    gi: Any = import_module("gi")
    try:
        gi.require_version("GioUnix", "2.0")
        entries: Any = import_module("gi.repository.GioUnix").DesktopAppInfo
    except (ImportError, ValueError, AttributeError):  # before GLib 2.80
        entries = import_module("gi.repository.Gio").DesktopAppInfo

    def shown(name: str) -> Any:
        try:
            info = entries.new(name)
        except TypeError:
            return None
        return info if info and info.should_show() else None

    wanted = f"{app_id}.desktop"
    if (info := shown(wanted)) is None:
        return unknown
    best: tuple[tuple[int, int], dict[str, Any]] | None = None
    for term in dict.fromkeys([info.get_name(), *terms]):
        groups = [[name for name in group if shown(name)] for group in entries.search(term)]
        groups = [group for group in groups if group]
        place = next((i for i, group in enumerate(groups) if wanted in group), None)
        if place is None:
            continue
        # GNOME sorts a group by how often its programs are used.
        is_first = groups[0] == [wanted]
        rank = (0, 0) if is_first else (1 + place, sum(map(len, groups)))
        if best is None or rank < best[0]:
            best = rank, {"term": term, "name": info.get_name(), "is_first": is_first}
    return best[1] if best else unknown


def _has_gstreamer() -> bool:
    try:
        gi: Any = import_module("gi")
        gi.require_version("Gst", "1.0")
        gst: Any = import_module("gi.repository.Gst")
        gst.init(None)
        return gst.ElementFactory.find("pipewiresrc") is not None
    except (ImportError, ValueError):
        return False


def _answer(desktop: Desktop, request: dict[str, Any]) -> dict[str, Any]:
    match request["op"]:
        case "status":
            return desktop.status()
        case "focus":
            return desktop.focus()
        case "start":
            return desktop.start(request["token"], request["needs_clipboard"])
        case "play":
            return desktop.play(
                request["events"], request["quiet"], request["patience"], request["goes_on"]
            )
        case "windows":
            return desktop.windows()
        case "handle":
            return desktop.handle(
                request["task"], request["windows"], request["quiet"], request["patience"],
                request["goes_on"],
            )  # fmt: skip
        case "look_up":
            return _look_up(request["app_id"], request["terms"])
        case "untouched":
            return desktop.is_untouched()
        case "frame":
            return desktop.frame()
        case "close":
            return desktop.close()
        case _:
            raise ValueError("unknown request")


def main() -> None:
    stop = Stop()
    requests: queue.Queue[dict[str, Any] | None] = queue.Queue()

    def read() -> None:
        for line in sys.stdin:
            request = json.loads(line)
            if request["op"] == "stop":
                stop.last = request["id"]
            else:
                requests.put(request)
        stop.last = sys.maxsize  # CGD has ended, so nothing may go on
        requests.put(None)

    threading.Thread(target=read, daemon=True).start()
    desktop = Desktop(stop)
    threading.Thread(target=desktop.watch, daemon=True).start()
    while (request := requests.get()) is not None:
        stop.current = request["id"]
        try:
            answer = {"ok": _answer(desktop, request)}
        except Stopped as e:
            answer = {"stopped": str(e), "cause": e.cause}
        except Problem as e:
            answer = {"problem": str(e), "code": e.code}
        except Exception as e:
            # Without details: they could contain what was typed.
            answer = {"problem": f"Die Steuerung von GNOME ist gescheitert ({type(e).__name__})."}
        print(json.dumps({"id": request["id"], **answer}), flush=True)
    desktop.close()


if __name__ == "__main__":
    main()
