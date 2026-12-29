// The part of CGD that runs inside GNOME Shell, because only the shell knows all windows.

import Gio from 'gi://Gio';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

import {PATH, Windows, XML} from './windows.js';

const {NORMAL, DIALOG, MODAL_DIALOG, UTILITY} = Meta.WindowType;

export default class extends Extension {
    enable() {
        const tracker = Shell.WindowTracker.get_default();
        this._object = Gio.DBusExportedObject.wrapJSObject(XML, new Windows({
            display: global.display,
            workspaces: global.workspace_manager,
            types: [NORMAL, DIALOG, MODAL_DIALOG, UTILITY],
            appOf: window => tracker.get_window_app(window),
            now: () => global.get_current_time(),
            mode: () => {
                if (Main.actionMode & Shell.ActionMode.SYSTEM_MODAL)
                    return 'dialog';
                return Main.overview.visible ? 'overview' : 'normal';
            },
            activate: window => Main.activateWindow(window),
        }));
        // On the connection of the shell, so that no other program can pose as this one.
        this._object.export(Gio.DBus.session, PATH);
    }

    // GNOME also calls this when the screen is locked.
    disable() {
        this._object?.unexport();
        this._object = null;
    }
}
