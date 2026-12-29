// Runs the real window code of the extension with invented windows, on a private bus.

import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import System from 'system';

const {PATH, Windows, XML} = await import(`file://${System.programArgs[0]}`);

const log = [];
const spaces = [0, 1].map(number => ({
    index: () => number,
    get_work_area_for_monitor: () => ({x: 0, y: 32, width: 2000, height: 968}),
}));
let focused = null;
let windows = [];

function add(id, title, more = {}) {
    const window = {
        id, title, space: spaces[0], type: 0, used: id, maximized: false, minimized: false,
        parent: null, redirect: false, rect: {x: id, y: 40, width: 800, height: 600}, ...more,
        get_id: () => id,
        get_title: () => title,
        get_transient_for: () => window.parent,
        get_wm_class: () => 'klasse',
        get_pid: () => 4711,
        get_workspace: () => window.space,
        get_monitor: () => 0,
        get_frame_rect: () => window.rect,
        get_user_time: () => window.used,
        get_window_type: () => window.type,
        is_on_all_workspaces: () => false,
        is_override_redirect: () => window.redirect,
        is_fullscreen: () => false,
        is_maximized: () => window.maximized,
        change_workspace: space => { window.space = space; },
        unminimize: () => { window.minimized = false; },
        minimize: () => { window.minimized = true; },
        maximize: () => { window.maximized = true; },
        unmaximize: () => { window.maximized = false; },
        move_resize_frame: (_, x, y, width, height) => { window.rect = {x, y, width, height}; },
        raise: () => log.push(`raise ${id}`),
        delete: () => { windows = windows.filter(w => w !== window); },
    };
    windows.push(window);
    return window;
}

const editor = add(1, 'notiz.txt');
add(2, 'Seite', {space: spaces[1], maximized: true});
add(3, 'Tooltip', {redirect: true});
add(4, 'Hintergrund', {type: 1});
add(5, 'Speichern?', {type: 3, parent: editor});
focused = editor;

const service = new Windows({
    display: {
        list_all_windows: () => windows,
        sort_windows_by_stacking: list => [...list].sort((a, b) => a.id - b.id),
        get_n_monitors: () => 1,
        get_monitor_geometry: () => ({x: 0, y: 0, width: 2000, height: 1000}),
        get_focus_window: () => focused,
    },
    workspaces: {get_active_workspace: () => spaces[0], get_n_workspaces: () => 2},
    types: [0, 3, 4, 8],
    appOf: window => window.id === 5
        ? null : {get_id: () => 'firefox.desktop', get_name: () => 'Firefox'},
    now: () => 0,
    mode: () => 'normal',
    activate: window => { focused = window; },
});
const object = Gio.DBusExportedObject.wrapJSObject(XML, service);
object.export(Gio.DBus.session, PATH);
Gio.DBus.session.own_name('org.gnome.Shell', 0, () => print('ready'), null);
new GLib.MainLoop(null, false).run();
