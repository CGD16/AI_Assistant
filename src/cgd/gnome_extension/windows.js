// Lists the open windows, and switches, arranges and closes them. Without imports, for the tests.

export const PATH = '/io/github/cgd16/Windows';
export const XML = `<node><interface name="io.github.cgd16.Windows">
<method name="List"><arg type="s" direction="out"/></method>
<method name="Activate"><arg type="t" direction="in"/></method>
<method name="Place"><arg type="t" direction="in"/><arg type="s" direction="in"/>
<arg type="(iiii)" direction="in"/></method>
<method name="Close"><arg type="t" direction="in"/></method>
</interface></node>`;

const numbers = ({x, y, width, height}) => [x, y, width, height];

export class Windows {
    constructor(shell) {
        this._shell = shell;
    }

    /** Everything as JSON: the window that was used last comes first. */
    List() {
        const {display, workspaces, mode} = this._shell;
        const windows = this._windows();
        const layers = display.sort_windows_by_stacking(windows);
        const current = workspaces.get_active_workspace();
        const monitors = Array.from({length: display.get_n_monitors()}, (_, i) => ({
            box: numbers(display.get_monitor_geometry(i)),
            work_area: numbers(current.get_work_area_for_monitor(i)),
        }));
        const focused = display.get_focus_window();
        return JSON.stringify({
            mode: mode(),
            workspace: current.index() + 1,
            workspaces: workspaces.get_n_workspaces(),
            monitors,
            windows: windows
                .map(window => this._describe(window, current, focused, layers.indexOf(window)))
                .sort((a, b) => b.is_active - a.is_active || b.used - a.used),
        });
    }

    Activate(id) {
        this._shell.activate(this._find(id));
    }

    /** `state` is "normal", "maximized" or "minimized". The box only matters for "normal". */
    Place(id, state, [x, y, width, height]) {
        const window = this._find(id);
        if (state === 'minimized') {
            window.minimize();
            return;
        }
        if (!window.is_on_all_workspaces())
            window.change_workspace(this._shell.workspaces.get_active_workspace());
        if (window.minimized)
            window.unminimize();
        if (window.is_fullscreen())
            window.unmake_fullscreen();
        if (state === 'maximized') {
            window.maximize();
        } else {
            if (window.is_maximized())
                window.unmaximize();
            window.move_resize_frame(true, x, y, width, height);
        }
        window.raise();
    }

    /** Like the close button: the program can still ask whether to save. */
    Close(id) {
        this._find(id).delete(this._shell.now());
    }

    _windows() {
        const {display, types} = this._shell;
        return display.list_all_windows().filter(window =>
            !window.is_override_redirect() && types.includes(window.get_window_type()));
    }

    _find(id) {
        const found = this._windows().find(window => window.get_id() === Number(id));
        if (!found)
            throw new Error('There is no such window.');
        return found;
    }

    _describe(window, current, focused, layer) {
        const app = this._shell.appOf(window);
        const isEverywhere = window.is_on_all_workspaces();
        const workspace = isEverywhere ? current : window.get_workspace();
        return {
            id: window.get_id(),
            parent: window.get_transient_for()?.get_id() ?? 0,
            app_id: (app?.get_id() ?? '').replace(/\.desktop$/, ''),
            app: app?.get_name() ?? window.get_wm_class() ?? '',
            pid: window.get_pid(),
            title: window.get_title() ?? '',
            workspace: (workspace?.index() ?? -1) + 1,
            monitor: window.get_monitor() + 1,
            box: numbers(window.get_frame_rect()),
            layer,
            used: window.get_user_time(),
            is_active: window === focused,
            is_minimized: window.minimized,
            is_shown: !window.minimized && workspace === current,
        };
    }
}
