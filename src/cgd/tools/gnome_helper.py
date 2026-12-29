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
MONITOR = 1
HIDDEN_CURSOR = 1
UNTIL_REVOKED = 2

CONSENT_SECONDS = 120  # for the dialog in which the user permits remote control
FRAME_SECONDS = 5
FOCUS_SECONDS = 0.8
MAX_NODES = 4000
# GNOME usually notices an own event within this many seconds after it was sent.
DELAY = 0.05
# While it is busy, for example with opening the overview, it takes longer. Activity until then may
# be the late echo of an own event. It comes from the user if more follows while CGD holds still.
GRACE = 0.8
CONFIRM = 0.2
OVERVIEW_SECONDS = 4
PASTE_SECONDS = 3
# After so many own events, it listens for the user that long. Own events hide those of the user
# that happen at the same moment, so there must be enough time without any.
BURST = 6
LISTEN = 0.06


class Stopped(Exception):
    """The request ends early: "user", "stop" or "closed"."""


class Problem(Exception):
    """The message is shown to the user."""


class Stop:
    """Ends the requests up to a certain number, also one that has not begun yet."""

    def __init__(self) -> None:
        self.current = 0
        self.last = -1

    def is_set(self) -> bool:
        return self.current <= self.last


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
        self.token = ""
        self.last_own = 0.0  # when the last own event was sent
        self.was_echoed = True  # whether GNOME has already counted it as activity
        self.last_user = 0.0  # when the user was last noticed
        self.position: tuple[float, float] | None = None
        self.has_clipboard = False
        self.clipboard_refused = False
        self._text = ""  # what a program gets when it pastes
        self._transfers = 0
        self._count = 0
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
                    raise Problem("Die Freigabe von GNOME wurde nicht beantwortet.")
                time.sleep(0.02)
        finally:
            self.bus.signal_unsubscribe(subscription)
        code, results = answers[0]
        if code:
            raise Problem("Die Fernsteuerung wurde im Fenster von GNOME nicht erlaubt.")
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
                    "„Fernzugriff zulassen“ ein."
                )
            if not results.get("streams"):
                raise Problem(
                    "Im Fenster von GNOME wurde kein Bildschirm ausgewählt. Beim nächsten Versuch "
                    "fragt GNOME wieder."
                )
        except BaseException:
            self.close()
            raise
        self.stream, properties = results["streams"][0]
        self.size = tuple(properties.get("size", (0, 0)))
        self.token = results.get("restore_token", "")
        self.has_clipboard = bool(results.get("clipboard_enabled", False))
        self.position = None
        return {"token": self.token, "is_new": True}

    def _ended(self, *_: Any) -> None:
        """The user has ended the remote control in the top bar of GNOME."""
        self.session = ""

    def close(self) -> dict[str, Any]:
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
            raise Stopped("closed")

    # The user has priority

    def last_activity(self) -> float:
        """When anybody last used mouse or keyboard, on the clock of `time.monotonic`."""
        name = "org.gnome.Mutter.IdleMonitor"
        path = "/org/gnome/Mutter/IdleMonitor/Core"
        while True:
            now = time.monotonic()
            idle = self.call(name, path, name, "GetIdletime")[0] / 1000
            if time.monotonic() - now < 0.02:  # otherwise GNOME was busy: too inaccurate
                return now - idle
            if self.stop.is_set():
                raise Stopped("stop")

    def check_user(self, since: float) -> None:
        """Any activity that does not follow directly from an own event comes from the user."""
        activity = self.last_activity()
        if activity <= max(since, self.last_own) + DELAY:
            self.was_echoed |= activity > self.last_own - 0.01
            return
        if not self.was_echoed and activity <= self.last_own + GRACE:
            end = time.monotonic() + CONFIRM
            while time.monotonic() < end:
                time.sleep(0.01)
                if self.last_activity() > activity + 0.08:
                    break
            else:
                self.last_own = activity  # only a late echo
                self.was_echoed = True
                return
        self.last_user = self.last_activity()
        raise Stopped("user")

    def wait_for_user(self, quiet: float, patience: float) -> None:
        """Wait until the user has not used mouse and keyboard for a while."""
        deadline = time.monotonic() + patience
        while True:
            activity = self.last_activity()
            if activity > self.last_own + (DELAY if self.was_echoed else GRACE):
                self.last_user = activity
            if time.monotonic() - self.last_user >= quiet:
                return
            if self.stop.is_set():
                raise Stopped("stop")
            self._check_session()
            if time.monotonic() > deadline:
                raise Stopped("user")
            time.sleep(0.05)

    def listen(self, seconds: float, since: float) -> None:
        end = time.monotonic() + seconds
        while True:
            if self.stop.is_set():
                raise Stopped("stop")
            self._check_session()
            self.check_user(since)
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
        self._check_session()
        if goes_on:
            self.check_user(0)
        self.wait_for_user(quiet, patience)
        since = time.monotonic()
        held: list[list[Any]] = []
        count = 0
        try:
            for event in self._smooth(events):
                if event[0] == "wait":
                    self.listen(event[1] / 1000, since)
                    continue
                if event[0] == "overview":
                    self._overview(event[1], since)
                    continue
                if event[0] == "paste":
                    self._paste(event[1], event[2], since)
                    continue
                if event[0] in ("key", "button"):
                    opposite = [event[0], event[1], 0]
                    if event[2]:
                        held.append(opposite)
                    elif opposite in held:
                        held.remove(opposite)
                if self.stop.is_set():
                    raise Stopped("stop")
                self._send(event)
                count += 1
                if count % BURST == 0 or event[0] in ("move", "button"):
                    self.listen(DELAY + LISTEN if event[0] != "move" else 0.02, since)
            self.listen(DELAY + LISTEN, since)
        finally:
            for event in reversed(held):  # no key may stay pressed
                if self.session:
                    self._send(event)
        return {}

    def _overview(self, opens: bool, since: float) -> None:
        """Open the overview, or wait until it has closed because a program was chosen in it.

        Nothing is typed before it is really open: that would end up in the program in front.
        """
        shell = ("org.gnome.Shell", "/org/gnome/Shell", "org.gnome.Shell", "OverviewActive")
        if opens and not self.read(*shell):
            for state in (1, 0):
                self._send(["key", SUPER, state])
        end = time.monotonic() + OVERVIEW_SECONDS
        while bool(self.read(*shell)) != opens:
            if time.monotonic() > end:
                if opens:
                    raise Problem("Die Übersicht von GNOME hat sich nicht geöffnet.")
                for state in (1, 0):  # closes it again
                    self._send(["key", SUPER, state])
                raise Problem("Die Suche von GNOME hat das Programm nicht gefunden.")
            self.listen(0.05, since)

    def _paste(self, text: str, shortcut: list[int], since: float) -> None:
        """Offer a text to the clipboard, and let the program in front take it from there."""
        self._text, self._transfers = text, 0
        types = self.glib.Variant("as", TEXT_TYPES)
        arguments = self.glib.Variant("(oa{sv})", (self.session, {"mime_types": types}))
        self.call(PORTAL, PORTAL_PATH, CLIPBOARD, "SetSelection", arguments)
        self.listen(0.15, since)
        before = self._transfers  # GNOME itself may already have taken it
        for state, codes in ((1, shortcut), (0, list(reversed(shortcut)))):
            for code in codes:
                self._send(["key", code, state])
        end = time.monotonic() + PASTE_SECONDS
        while self._transfers == before and time.monotonic() < end:
            self.listen(0.05, since)
        self.listen(0.3, since)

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
                    yield ["move", x + (event[1] - x) * part, y + (event[2] - y) * part]
            yield event

    def _send(self, event: list[Any]) -> None:
        kind, *values = event
        variant = self.glib.Variant
        match kind:
            case "move":
                x, y = values[0] * self.size[0], values[1] * self.size[1]
                method = "NotifyPointerMotionAbsolute"
                arguments = variant("(oa{sv}udd)", (self.session, {}, self.stream, x, y))
                self.position = (values[0], values[1])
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
        try:
            self.call(PORTAL, PORTAL_PATH, REMOTE, method, arguments)
        except self.glib.Error as e:
            self.pump()
            if not self.session:
                raise Stopped("closed") from e
            raise Problem(f"GNOME hat eine Eingabe abgelehnt: {e.message}") from e
        self.last_own = time.monotonic()
        self.was_echoed = False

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
        """The active window and whether the cursor is in a password field, as far as programs tell.

        Many only do so if the accessibility interface of GNOME is on.
        """
        nothing = {"app": "", "pid": 0, "title": "", "is_password": False, "has_focus": False}
        gi: Any = import_module("gi")
        try:
            gi.require_version("Atspi", "2.0")
            atspi: Any = import_module("gi.repository.Atspi")
            desktop = atspi.get_desktop(0)
            deadline = time.monotonic() + FOCUS_SECONDS
            for app in _children(desktop):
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
    while (request := requests.get()) is not None:
        stop.current = request["id"]
        try:
            answer = {"ok": _answer(desktop, request)}
        except Stopped as e:
            answer = {"stopped": str(e)}
        except Problem as e:
            answer = {"problem": str(e)}
        except Exception as e:
            # Without details: they could contain what was typed.
            answer = {"problem": f"Die Steuerung von GNOME ist gescheitert ({type(e).__name__})."}
        print(json.dumps({"id": request["id"], **answer}), flush=True)
    desktop.close()


if __name__ == "__main__":
    main()
