import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import Meta from 'gi://Meta';
import St from 'gi://St';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const PATH = '/org/skytux/Shell';
const INTERFACE = `<node><interface name="org.skytux.Shell">
<method name="Look"><arg type="s" direction="out"/></method>
<method name="Activate"><arg type="s" direction="in"/><arg type="b" direction="out"/></method>
<method name="Type"><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="s" direction="out"/></method>
<method name="Locked"><arg type="b" direction="out"/></method>
</interface></node>`;
const POPUPS = new Set([
    Meta.WindowType.DROPDOWN_MENU, Meta.WindowType.POPUP_MENU, Meta.WindowType.TOOLTIP,
    Meta.WindowType.COMBO, Meta.WindowType.DND, Meta.WindowType.NOTIFICATION,
]);

// While the user shares the screen the panel shows it. Nobody gets titles or may type at any other time.
function isShared() {
    return Boolean(Main.panel.statusArea.screenSharing?._handles?.size);
}

const shellIds = new WeakMap();
let shellCount = 0;

function shellId(actor) {
    if (!shellIds.has(actor))
        shellIds.set(actor, `shell${++shellCount}`);
    return shellIds.get(actor);
}

function describe(actor, workspace, titled) {
    const window = actor.meta_window;
    const parent = window.get_transient_for();
    let named = window;
    while (!named.get_wm_class() && named.get_transient_for())
        named = named.get_transient_for();
    const frame = window.get_frame_rect();
    return {
        id: String(window.get_id()),
        app: named.get_wm_class() ?? '',
        title: titled ? window.get_title() ?? '' : '',
        pid: window.get_pid(),
        frame: [frame.x, frame.y, frame.width, frame.height],
        shown: !window.minimized && window.located_on_workspace(workspace) && window.showing_on_its_workspace(),
        popup: window.is_override_redirect() || POPUPS.has(window.get_window_type()),
        parent: parent ? String(parent.get_id()) : null,
        opacity: actor.opacity / 255,
    };
}

// Whether an actor only holds others. Anything not known to be invisible counts as drawn.
function drawsNothing(actor) {
    if (actor.content || actor.background_color?.alpha)
        return false;
    if (actor instanceof St.Widget) {
        const node = actor.get_theme_node();
        if (node.get_background_color().alpha || node.get_background_image()
            || node.get_background_gradient()[0] !== St.GradientType.NONE
            || [St.Side.TOP, St.Side.RIGHT, St.Side.BOTTOM, St.Side.LEFT].some(side => node.get_border_width(side)))
            return false;
    }
    return actor.get_n_children() > 0 || [Clutter.Actor, St.Widget, St.Bin, St.BoxLayout].includes(actor.constructor);
}

// The panel, notifications and docks are drawn by the shell and are not windows.
function* shellParts(actor) {
    if (!actor.mapped || !actor.get_paint_opacity())
        return;
    if (drawsNothing(actor)) {
        for (const child of actor.get_children())
            yield* shellParts(child);
        return;
    }
    const {origin, size} = actor.get_transformed_extents();
    if (size.width && size.height)
        yield {id: shellId(actor), frame: [origin.x, origin.y, size.width, size.height]};
}

// The window that gets the keys, or null while a dialog of the shell inside that window gets them.
function focused() {
    const window = global.display.focus_window;
    const key = global.stage.key_focus;
    return key instanceof St.Widget && window?.get_compositor_private()?.contains(key) ? null : window;
}

function type(text, id) {
    const window = focused();
    if (!window || String(window.get_id()) !== id || Main.modalCount > 0)
        return 'moved';
    if (!isShared() || !Main.inputMethod.currentFocus || /\p{Cc}/u.test(text))
        return 'keys';
    Main.inputMethod.commit(text);
    return 'done';
}

// All window actors, with those of windows that are just closing.
function allActors() {
    // Before GNOME 48 this was not a method of the compositor.
    return global.compositor.get_window_actors?.() ?? Meta.get_window_actors(global.display);
}

function look() {
    const workspace = global.workspace_manager.get_active_workspace();
    const actors = global.get_window_actors().filter(actor => actor.meta_window);
    const windows = [];
    const pid = new Gio.Credentials().get_unix_pid();
    const addShellParts = actor => {
        for (const part of shellParts(actor))
            windows.push({...part, app: 'gnome-shell', title: '', pid, shown: true, popup: false, parent: null, opacity: 1});
    };
    const titled = isShared();
    for (const actor of actors) {
        windows.push(describe(actor, workspace, titled));
        // GNOME puts "is not responding" inside the window it is about.
        actor.get_children().filter(child => child instanceof St.Widget).forEach(addShellParts);
    }
    const skip = new Set([global.window_group, global.top_window_group]);
    for (const child of Main.layoutManager.uiGroup.get_children()) {
        if (!skip.has(child))
            addShellParts(child);
    }

    // The names are those of the KWin effects with the same result.
    const effects = [];
    if (Main.overview.visible || Main.modalCount > 0)
        effects.push('overview');
    if (Main.wm._workspaceAnimation?.movingWorkspace || Main.wm._workspaceAnimation?._switchData)
        effects.push('slide');
    if (Main.magnifier.isActive())
        effects.push('zoom');
    if (actors.some(a => a.mapped && (a.scale_x !== 1 || a.scale_y !== 1 || a.translation_x || a.translation_y))
        || allActors().some(a => a.is_destroyed() && a.mapped))
        effects.push('squash');

    const focus = focused();
    const [x, y] = global.get_pointer();
    return {
        windows, effects, pointer: [x, y], active: focus ? String(focus.get_id()) : null,
        screens: Main.layoutManager.monitors.map(m => [m.x, m.y, m.width, m.height]),
    };
}

export default class SkyTuxExtension extends Extension {
    enable() {
        this._object = Gio.DBusExportedObject.wrapJSObject(INTERFACE, {
            Look: () => JSON.stringify(look()),
            // On the lock screen GNOME switches extensions off, so this only covers the moments around it.
            Locked: () => Main.sessionMode.isLocked || Boolean(Main.screenShield?.locked),
            Type: type,
            Activate: id => {
                const actor = global.get_window_actors().find(a => String(a.meta_window?.get_id()) === id);
                if (actor)
                    Main.activateWindow(actor.meta_window);
                return Boolean(actor);
            },
        });
        this._object.export(Gio.DBus.session, PATH);
    }

    disable() {
        this._object.unexport();
        this._object = null;
    }
}
