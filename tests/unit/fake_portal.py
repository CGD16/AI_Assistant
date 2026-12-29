"""Stands in for GNOME on a private bus: grants remote control and records what arrives.

Runs with the Python of the system. In its folder, touching the file "user" is an input of the
user, "closed" ends the session, and "refuse" makes the dialog say no. With "slow", GNOME notices
own events late, as while it opens the overview, and with "clipboard", the user permits that too.
The file "windows" stands for the extension: a JSON list of what is open.
The file "scale" contains how much the screen is enlarged.
Touching "inhibit" lets a program stop keeping the screen on, which GNOME counts as activity.
"""

import json
import os
import sys
import threading
import time
from importlib import import_module
from pathlib import Path
from typing import Any

gi: Any = import_module("gi")
gi.require_version("Gio", "2.0")
Gio: Any = import_module("gi.repository.Gio")
GLib: Any = import_module("gi.repository.GLib")

FOLDER = Path(sys.argv[1])
PATH = "/org/freedesktop/portal/desktop"
IDLE = "/org/gnome/Mutter/IdleMonitor/Core"
OPTIONS = '<arg type="a{sv}" direction="in"/>'
SESSION = '<arg type="o" direction="in"/>'
HANDLE = '<arg type="o" direction="out"/>'


def notify(name: str, kinds: str) -> str:
    rest = "".join(f'<arg type="{kind}" direction="in"/>' for kind in kinds)
    return f'<method name="{name}">{SESSION}{OPTIONS}{rest}</method>'


PORTAL_XML = f"""<node>
<interface name="org.freedesktop.portal.RemoteDesktop">
<method name="CreateSession">{OPTIONS}{HANDLE}</method>
<method name="SelectDevices">{SESSION}{OPTIONS}{HANDLE}</method>
<method name="Start">{SESSION}<arg type="s" direction="in"/>{OPTIONS}{HANDLE}</method>
{notify("NotifyPointerMotion", "dd")}{notify("NotifyPointerMotionAbsolute", "udd")}
{notify("NotifyPointerButton", "iu")}
{notify("NotifyPointerAxisDiscrete", "ui")}{notify("NotifyKeyboardKeysym", "iu")}
<property name="version" type="u" access="read"/>
<property name="AvailableDeviceTypes" type="u" access="read"/>
</interface>
<interface name="org.freedesktop.portal.ScreenCast">
<method name="SelectSources">{SESSION}{OPTIONS}{HANDLE}</method>
<property name="version" type="u" access="read"/>
</interface>
<interface name="org.freedesktop.portal.Clipboard">
<method name="RequestClipboard">{SESSION}{OPTIONS}</method>
<method name="SetSelection">{SESSION}{OPTIONS}</method>
<method name="SelectionWrite">{SESSION}<arg type="u" direction="in"/>
<arg type="h" direction="out"/></method>
<method name="SelectionWriteDone">{SESSION}<arg type="u" direction="in"/>
<arg type="b" direction="in"/></method>
<property name="version" type="u" access="read"/>
</interface></node>"""
SHELL_XML = """<node><interface name="org.gnome.Shell">
<property name="OverviewActive" type="b" access="read"/></interface></node>"""
WINDOWS_XML = """<node><interface name="io.github.cgd16.Windows">
<method name="List"><arg type="s" direction="out"/></method>
<method name="Activate"><arg type="t" direction="in"/></method>
<method name="Place"><arg type="t" direction="in"/><arg type="s" direction="in"/>
<arg type="(iiii)" direction="in"/></method>
<method name="Close"><arg type="t" direction="in"/></method></interface></node>"""
DISPLAY_XML = """<node><interface name="org.gnome.Mutter.DisplayConfig">
<method name="GetCurrentState"><arg type="u" direction="out"/>
<arg type="a((ssss)a(siiddada{sv})a{sv})" direction="out"/>
<arg type="a(iiduba(ssss)a{sv})" direction="out"/><arg type="a{sv}" direction="out"/>
</method></interface></node>"""
SESSION_XML = """<node><interface name="org.freedesktop.portal.Session">
<method name="Close"/></interface></node>"""
IDLE_XML = """<node><interface name="org.gnome.Mutter.IdleMonitor">
<method name="GetIdletime"><arg type="t" direction="out"/></method></interface></node>"""

bus = Gio.bus_get_sync(Gio.BusType.SESSION)
last_own = time.time()
is_open = False  # the overview
sessions: dict[str, str] = {}  # and who opened them


def notice() -> None:
    global last_own
    last_own = time.time()


def toggle(opens: bool) -> None:
    global is_open
    is_open = opens
    notice()


def later(work: Any, *values: Any) -> None:
    """GNOME reacts after the call has returned."""

    def run() -> bool:
        work(*values)
        return False

    GLib.timeout_add(300 if (FOLDER / "slow").exists() else 1, run)


def ask_for_text(sender: str, session: str) -> None:
    body = GLib.Variant("(osu)", (session, "text/plain;charset=utf-8", 5))
    bus.emit_signal(sender, PATH, "org.freedesktop.portal.Clipboard", "SelectionTransfer", body)


def receive(pipe: int) -> None:
    with os.fdopen(pipe, "rb") as file:
        text = file.read()
    (FOLDER / "pasted").write_bytes(text)


def on_windows(*event: Any) -> None:
    method, arguments, answer = event[4:7]
    file = FOLDER / "windows"
    if not file.exists():
        return answer.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", "")
    windows = json.loads(file.read_text())
    if method == "List":
        found = {
            "mode": "normal", "workspace": 1, "workspaces": 2, "windows": windows,
            "monitors": [{"box": [0, 0, 2000, 1000], "work_area": [0, 0, 2000, 1000]}],
        }  # fmt: skip
        return answer.return_value(GLib.Variant("(s)", (json.dumps(found),)))
    number, *values = arguments.unpack()
    with (FOLDER / "calls").open("a") as calls:
        calls.write(json.dumps([method, number, *values]) + "\n")
    if number not in [w["id"] for w in windows]:
        return answer.return_dbus_error("org.gnome.gjs.JSError.Error", "")
    for window in windows:
        if method == "Activate":
            window["is_active"] = window["id"] == number
        elif method == "Place" and window["id"] == number:
            # A program that has just been maximized ignores the first attempt.
            window["box"], window["next"] = window.get("next", window["box"]), values[1]
    if method == "Close":
        windows = [w for w in windows if w["id"] != number]
    file.write_text(json.dumps(windows))
    return answer.return_value(None)


def on_display(*event: Any) -> None:
    file = FOLDER / "scale"
    scale = float(file.read_text()) if file.exists() else 1.0
    screens: list[Any] = [(0, 0, scale, 0, True, [("DP-1", "", "", "")], {})]
    mode = {"layout-mode": GLib.Variant("u", 1)}
    kind = "(ua((ssss)a(siiddada{sv})a{sv})a(iiduba(ssss)a{sv})a{sv})"
    event[6].return_value(GLib.Variant(kind, (1, [], screens, mode)))


def called(*event: Any) -> None:
    _, sender, _, _, method, arguments, answer = event[:7]
    values = arguments.unpack()
    if method == "GetIdletime":
        user = (FOLDER / "user").stat().st_mtime if (FOLDER / "user").exists() else 0
        idle = max(0, time.time() - max(last_own, user))
        return answer.return_value(GLib.Variant("(t)", (int(idle * 1000),)))
    with (FOLDER / "calls").open("a") as file:
        file.write(json.dumps([method, *values]) + "\n")
    if method == "Close":
        sessions.clear()
        return answer.return_value(None)
    if method.startswith("Notify"):
        later(notice)
        if values[2:] == (0xFFEB, 1):
            later(toggle, not is_open)
        if values[2:] == (0xFF0D, 1) and is_open and not (FOLDER / "unknown").exists():
            later(toggle, False)
        if values[2:] == (ord("v"), 1):
            later(ask_for_text, sender, values[0])
        return answer.return_value(None)
    if method == "SelectionWrite":
        reader, writer = os.pipe()
        threading.Thread(target=receive, args=(reader,)).start()
        handles = Gio.UnixFDList.new_from_array([writer])
        result = GLib.Variant("(h)", (0,))
        return answer.return_value_with_unix_fd_list(result, handles)
    if method in ("SelectionWriteDone", "RequestClipboard", "SetSelection"):
        return answer.return_value(None)
    name = sender[1:].replace(".", "_")
    request = f"{PATH}/request/{name}/{values[-1]['handle_token']}"
    results: dict[str, Any] = {}
    if method == "CreateSession":
        session = f"{PATH}/session/{name}/{len((FOLDER / 'calls').read_text())}"
        sessions[session] = sender
        for interface in Gio.DBusNodeInfo.new_for_xml(SESSION_XML).interfaces:
            bus.register_object(session, interface, called, None, None)
        results["session_handle"] = GLib.Variant("s", session)
    if method == "Start":
        results["devices"] = GLib.Variant("u", 3)
        if (FOLDER / "clipboard").exists():
            results["clipboard_enabled"] = GLib.Variant("b", True)
        results["restore_token"] = GLib.Variant("s", f"token{time.monotonic_ns()}")
        size = {"size": GLib.Variant("(ii)", (2000, 1000))}
        results["streams"] = GLib.Variant("a(ua{sv})", [(7, size)])
    code = 1 if method == "Start" and (FOLDER / "refuse").exists() else 0
    answer.return_value(GLib.Variant("(o)", (request,)))
    body = GLib.Variant("(ua{sv})", (code, {} if code else results))
    bus.emit_signal(sender, request, "org.freedesktop.portal.Request", "Response", body)


def read(*event: Any) -> Any:
    if event[4] == "OverviewActive":
        return GLib.Variant("b", is_open)
    return GLib.Variant("u", {"version": 2, "AvailableDeviceTypes": 7}[event[4]])


def watch() -> bool:
    if (FOLDER / "inhibit").exists():
        (FOLDER / "inhibit").unlink()
        notice()
        changed = {"InhibitedActions": GLib.Variant("u", 0)}
        name = "org.gnome.SessionManager"
        body = GLib.Variant("(sa{sv}as)", (name, changed, []))
        bus.emit_signal(
            None, "/org/gnome/SessionManager", "org.freedesktop.DBus.Properties",
            "PropertiesChanged", body,
        )  # fmt: skip
    if (FOLDER / "closed").exists():
        (FOLDER / "closed").unlink()
        for session, sender in sessions.items():
            interface = "org.freedesktop.portal.Session"
            body = GLib.Variant("(a{sv})", ({},))
            bus.emit_signal(sender, session, interface, "Closed", body)
    return True


for interface in Gio.DBusNodeInfo.new_for_xml(PORTAL_XML).interfaces:
    bus.register_object(PATH, interface, called, read, None)
for interface in Gio.DBusNodeInfo.new_for_xml(IDLE_XML).interfaces:
    bus.register_object(IDLE, interface, called, None, None)
for interface in Gio.DBusNodeInfo.new_for_xml(DISPLAY_XML).interfaces:
    path = "/org/gnome/Mutter/DisplayConfig"
    bus.register_object(path, interface, on_display, None, None)
for interface in Gio.DBusNodeInfo.new_for_xml(SHELL_XML).interfaces:
    bus.register_object("/org/gnome/Shell", interface, called, read, None)
for interface in Gio.DBusNodeInfo.new_for_xml(WINDOWS_XML).interfaces:
    bus.register_object("/io/github/cgd16/Windows", interface, on_windows, None, None)
Gio.bus_own_name_on_connection(bus, "org.gnome.Shell", 0, None, None)
Gio.bus_own_name_on_connection(bus, "org.gnome.SessionManager", 0, None, None)
Gio.bus_own_name_on_connection(bus, "org.freedesktop.portal.Desktop", 0, None, None)
Gio.bus_own_name_on_connection(bus, "org.gnome.Mutter.IdleMonitor", 0, None, None)
Gio.bus_own_name_on_connection(bus, "org.gnome.Mutter.DisplayConfig", 0, None, None)
GLib.timeout_add(20, watch)
GLib.timeout_add(50, lambda: (FOLDER / "ready").touch())
GLib.MainLoop().run()
