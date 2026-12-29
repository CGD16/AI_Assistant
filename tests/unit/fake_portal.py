"""Stands in for GNOME on a private bus: grants remote control and records what arrives.

Runs with the Python of the system. In its folder, touching the file "user" is an input of the
user, "closed" ends the session, and "refuse" makes the dialog say no.
"""

import json
import sys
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
{notify("NotifyPointerMotionAbsolute", "udd")}{notify("NotifyPointerButton", "iu")}
{notify("NotifyPointerAxisDiscrete", "ui")}{notify("NotifyKeyboardKeysym", "iu")}
<property name="version" type="u" access="read"/>
<property name="AvailableDeviceTypes" type="u" access="read"/>
</interface>
<interface name="org.freedesktop.portal.ScreenCast">
<method name="SelectSources">{SESSION}{OPTIONS}{HANDLE}</method>
<property name="version" type="u" access="read"/>
</interface></node>"""
SESSION_XML = """<node><interface name="org.freedesktop.portal.Session">
<method name="Close"/></interface></node>"""
IDLE_XML = """<node><interface name="org.gnome.Mutter.IdleMonitor">
<method name="GetIdletime"><arg type="t" direction="out"/></method></interface></node>"""

bus = Gio.bus_get_sync(Gio.BusType.SESSION)
last_own = time.time()
sessions: dict[str, str] = {}  # and who opened them


def called(*event: Any) -> None:
    global last_own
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
        last_own = time.time()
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
        results["restore_token"] = GLib.Variant("s", f"token{time.monotonic_ns()}")
        size = {"size": GLib.Variant("(ii)", (2000, 1000))}
        results["streams"] = GLib.Variant("a(ua{sv})", [(7, size)])
    code = 1 if method == "Start" and (FOLDER / "refuse").exists() else 0
    answer.return_value(GLib.Variant("(o)", (request,)))
    body = GLib.Variant("(ua{sv})", (code, {} if code else results))
    bus.emit_signal(sender, request, "org.freedesktop.portal.Request", "Response", body)


def read(*event: Any) -> Any:
    return GLib.Variant("u", {"version": 2, "AvailableDeviceTypes": 7}[event[4]])


def watch() -> bool:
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
Gio.bus_own_name_on_connection(bus, "org.freedesktop.portal.Desktop", 0, None, None)
Gio.bus_own_name_on_connection(bus, "org.gnome.Mutter.IdleMonitor", 0, None, None)
GLib.timeout_add(20, watch)
GLib.timeout_add(50, lambda: (FOLDER / "ready").touch())
GLib.MainLoop().run()
