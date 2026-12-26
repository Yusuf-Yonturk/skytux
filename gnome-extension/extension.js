import Cairo from 'cairo';
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GObject from 'gi://GObject';
import Graphene from 'gi://Graphene';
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

// The orange light around the mouse is on while a program owns this name, so it also goes out when that program dies.
const LIGHT = 'org.skytux.Glow';
const LIGHT_SIZE = 104;

const Disc = GObject.registerClass(class SkyTuxDisc extends St.DrawingArea {
    vfunc_repaint() {
        const [width] = this.get_surface_size();
        const middle = width / 2;
        const cr = this.get_context();
        const shade = new Cairo.RadialGradient(middle, middle, 0, middle, middle, middle);
        for (const [at, alpha] of [[0, 0.72], [0.3, 0.56], [0.6, 0.22], [1, 0]])
            shade.addColorStopRGBA(at, 1, 0.48, 0, alpha);
        cr.setSource(shade);
        cr.paint();
        cr.$dispose();
    }
});

const Light = GObject.registerClass(class SkyTuxLight extends Clutter.Actor {
    _init() {
        super._init({visible: false, opacity: 0});
        this._disc = new Disc();
        this.add_child(this._disc);
        // Before GNOME 48 the backend did not have it.
        this._tracker = global.backend.get_cursor_tracker?.() ?? Meta.CursorTracker.get_for_display(global.display);
        this._moved = 0;
    }

    // The pictures the assistant gets, and screenshots, are not painted into the buffer of a monitor.
    vfunc_paint(context) {
        const buffer = context.get_framebuffer();
        if (this.peek_stage_views().some(view => view.get_framebuffer() === buffer))
            super.vfunc_paint(context);
    }

    _follow() {
        const [x, y] = global.get_pointer();
        // The middle of the arrow, not its tip.
        this.set_position(x + 5 * this._scale - this.width / 2, y + 8 * this._scale - this.height / 2);
    }

    turn(on) {
        if (on) {
            this._scale = St.ThemeContext.get_for_stage(global.stage).scale_factor;
            this.set_size(LIGHT_SIZE * this._scale, LIGHT_SIZE * this._scale);
            this._disc.set_size(this.width, this.height);
            this._follow();
            this._moved ||= this._tracker.connect('position-invalidated', () => this._follow());
            this.get_parent().set_child_above_sibling(this, null);
            this.show();
        }
        this.ease({
            opacity: on ? 255 : 0, duration: 220, mode: Clutter.AnimationMode.EASE_IN_OUT_QUAD,
            onComplete: () => on || this._rest(),
        });
    }

    _rest() {
        this.hide();
        if (this._moved)
            this._tracker.disconnect(this._moved);
        this._moved = 0;
    }

    destroy() {
        this.remove_all_transitions();
        this._rest();
        super.destroy();
    }
});

let light = null;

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

// Whether an actor is of a class that is made to hold others and paints nothing of its own.
function isContainer(actor) {
    let kind = actor.constructor;
    // Classes of other extensions, written in JavaScript, on top of such a class.
    while (/^class\b/.test(Function.prototype.toString.call(kind))) {
        if (['vfunc_paint', 'vfunc_paint_node'].some(name => Object.hasOwn(kind.prototype, name)))
            return false;
        kind = Object.getPrototypeOf(kind);
    }
    return [Clutter.Actor, St.Widget, St.Bin, St.BoxLayout].includes(kind);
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
    return actor.get_n_children() > 0 || isContainer(actor);
}

// The part of the screen, [left, top, right, bottom], that an actor and what it holds cannot leave.
function clipped(actor, area) {
    let box;
    if (actor.has_clip)
        box = actor.get_clip();
    else if (actor.clip_to_allocation)
        box = [0, 0, actor.width, actor.height];
    else
        return area;
    const [x, y, width, height] = box;
    const corners = [[x, y], [x + width, y], [x, y + height], [x + width, y + height]]
        .map(([cx, cy]) => actor.apply_transform_to_point(new Graphene.Point3D({x: cx, y: cy, z: 0})));
    const xs = corners.map(point => point.x), ys = corners.map(point => point.y);
    return [
        Math.max(area[0], Math.min(...xs)), Math.max(area[1], Math.min(...ys)),
        Math.min(area[2], Math.max(...xs)), Math.min(area[3], Math.max(...ys)),
    ];
}

// The panel, notifications and docks are drawn by the shell and are not windows.
function* shellParts(actor, area = [-Infinity, -Infinity, Infinity, Infinity]) {
    if (!actor.mapped || !actor.get_paint_opacity())
        return;
    area = clipped(actor, area);
    if (drawsNothing(actor)) {
        for (const child of actor.get_children())
            yield* shellParts(child, area);
        return;
    }
    const {origin, size} = actor.get_transformed_extents();
    const left = Math.max(origin.x, area[0]), top = Math.max(origin.y, area[1]);
    const width = Math.min(origin.x + size.width, area[2]) - left;
    const height = Math.min(origin.y + size.height, area[3]) - top;
    if (width > 0 && height > 0)
        yield {id: shellId(actor), frame: [left, top, width, height]};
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
    // What extensions draw behind the windows, such as a blurred wallpaper, comes first.
    const layers = Main.layoutManager.uiGroup.get_children().filter(layer => layer !== light);
    const behind = layers.indexOf(global.window_group);
    layers.slice(0, behind).forEach(addShellParts);
    const titled = isShared();
    for (const actor of actors) {
        windows.push(describe(actor, workspace, titled));
        // GNOME puts "is not responding" inside the window it is about.
        actor.get_children().filter(child => child instanceof St.Widget).forEach(addShellParts);
    }
    layers.slice(behind + 1).filter(layer => layer !== global.top_window_group).forEach(addShellParts);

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
        light = new Light();
        Main.layoutManager.uiGroup.add_child(light);
        this._watch = Gio.bus_watch_name(Gio.BusType.SESSION, LIGHT, Gio.BusNameWatcherFlags.NONE,
            () => light?.turn(true), () => light?.turn(false));
    }

    disable() {
        Gio.bus_unwatch_name(this._watch);
        light.destroy();
        light = null;
        this._object.unexport();
        this._object = null;
    }
}
