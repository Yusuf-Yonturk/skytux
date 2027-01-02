import Cairo from 'cairo';
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import Graphene from 'gi://Graphene';
import Meta from 'gi://Meta';
import Pango from 'gi://Pango';
import St from 'gi://St';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const PATH = '/org/skytux/Shell';
const INTERFACE = `<node><interface name="org.skytux.Shell">
<method name="Look"><arg type="s" direction="out"/></method>
<method name="Activate"><arg type="s" direction="in"/><arg type="b" direction="out"/></method>
<method name="Type"><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="s" direction="out"/></method>
<method name="Place"><arg type="s" direction="in"/><arg type="b" direction="out"/></method>
<method name="Locked"><arg type="b" direction="out"/></method>
<method name="Say"><arg type="s" direction="in"/><arg type="s" direction="out"/></method>
<method name="Hear"><arg type="s" direction="in"/><arg type="s" direction="out"/></method>
</interface></node>`;
const POPUPS = new Set([
    Meta.WindowType.DROPDOWN_MENU, Meta.WindowType.POPUP_MENU, Meta.WindowType.TOOLTIP,
    Meta.WindowType.COMBO, Meta.WindowType.DND, Meta.WindowType.NOTIFICATION,
]);

// What the user sees of the assistant at work is there while a program owns this name, so it also goes when that program
// dies. The program says what it is doing when asked.
const LIGHT = 'org.skytux.Glow';
const LIGHT_SIZE = 104;
const LIGHT_SHADE = [[0, 0.72], [0.3, 0.56], [0.6, 0.22], [1, 0]];
const WAVE_SIZE = 72;
const WAVE_SHADE = [[0, 0.19], [0.55, 0.44], [0.8, 0.75], [1, 0]];

function scaleFactor() {
    return St.ThemeContext.get_for_stage(global.stage).scale_factor;
}

// Holds the light, the wave and the pill.
const Overlay = GObject.registerClass(class SkyTuxOverlay extends Clutter.Actor {
    // The pictures the assistant gets, and screenshots, are not painted into the buffer of a monitor.
    vfunc_paint(context) {
        const buffer = context.get_framebuffer();
        if (this.peek_stage_views().some(view => view.get_framebuffer() === buffer))
            super.vfunc_paint(context);
    }
});

const Disc = GObject.registerClass(class SkyTuxDisc extends St.DrawingArea {
    _init(shades, props = {}) {
        super._init(props);
        this._shades = shades;
    }

    vfunc_repaint() {
        const [width] = this.get_surface_size();
        const middle = width / 2;
        const cr = this.get_context();
        const shade = new Cairo.RadialGradient(middle, middle, 0, middle, middle, middle);
        for (const [at, alpha] of this._shades)
            shade.addColorStopRGBA(at, 1, 0.48, 0, alpha);
        cr.setSource(shade);
        cr.paint();
        cr.$dispose();
    }
});

const Light = GObject.registerClass(class SkyTuxLight extends Clutter.Actor {
    _init() {
        super._init({visible: false, opacity: 0});
        this._disc = new Disc(LIGHT_SHADE);
        this.add_child(this._disc);
        // Before GNOME 48 the backend did not have it.
        this._tracker = global.backend.get_cursor_tracker?.() ?? Meta.CursorTracker.get_for_display(global.display);
        this._moved = 0;
    }

    _follow() {
        const [x, y] = global.get_pointer();
        // The middle of the arrow, not its tip.
        this.set_position(x + 5 * this._scale - this.width / 2, y + 8 * this._scale - this.height / 2);
    }

    turn(on) {
        if (on) {
            this._scale = scaleFactor();
            this.set_size(LIGHT_SIZE * this._scale, LIGHT_SIZE * this._scale);
            this._disc.set_size(this.width, this.height);
            this._follow();
            this._moved ||= this._tracker.connect('position-invalidated', () => this._follow());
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

// Spreads from the place the assistant is about to press, while the mouse is still on its way there.
const Wave = GObject.registerClass(class SkyTuxWave extends Clutter.Actor {
    _init() {
        super._init();
        this._rings = [0, 220].map(delay => {
            const disc = new Disc(WAVE_SHADE, {opacity: 0});
            disc.set_pivot_point(0.5, 0.5);
            this.add_child(disc);
            return [disc, delay];
        });
    }

    spread(x, y) {
        const size = WAVE_SIZE * scaleFactor();
        for (const [disc, delay] of this._rings) {
            disc.remove_all_transitions();
            disc.set_size(size, size);
            disc.set_position(x - size / 2, y - size / 2);
            // GNOME does not animate what is hidden, so the second one waits at no size.
            disc.set({scale_x: 0, scale_y: 0, opacity: 255});
            disc.ease({
                scale_x: 1, scale_y: 1, delay, duration: 620, mode: Clutter.AnimationMode.EASE_OUT_CUBIC,
            });
            disc.ease_property('opacity', 0, {delay, duration: 620, mode: Clutter.AnimationMode.EASE_IN_QUAD});
        }
    }
});

// The penguin of the pill. It blinks.
const Penguin = GObject.registerClass(class SkyTuxPenguin extends St.DrawingArea {
    _init() {
        super._init({style: 'width: 28px; height: 28px;'});
        this._closed = false;
    }

    blink(closed) {
        this._closed = closed;
        this.queue_repaint();
    }

    vfunc_repaint() {
        const [width] = this.get_surface_size();
        const cr = this.get_context();
        cr.scale(width / 28, width / 28);
        const part = (color, x, y, w, h, r) => {
            cr.setSourceRGB(...color);
            cr.newSubPath();
            cr.arc(x + w - r, y + r, r, -Math.PI / 2, 0);
            cr.arc(x + w - r, y + h - r, r, 0, Math.PI / 2);
            cr.arc(x + r, y + h - r, r, Math.PI / 2, Math.PI);
            cr.arc(x + r, y + r, r, Math.PI, Math.PI * 1.5);
            cr.closePath();
            cr.fill();
        };
        const dark = [0.08, 0.09, 0.11], white = [1, 1, 1];
        part(dark, 4, 3, 20, 22, 10);
        part(white, 6, 8, 9, 11, 4.5);
        part(white, 13, 8, 9, 11, 4.5);
        part(white, 8, 13, 12, 10, 5);
        for (const x of [10, 15])
            part(dark, x, this._closed ? 12.6 : 11, 3, this._closed ? 0.8 : 4, this._closed ? 0.4 : 1.5);
        part([1, 0.62, 0.18], 11, 16, 6, 4, 2);
        cr.$dispose();
    }
});

// Says at the top of the screen in which application the assistant is and what it is doing there.
const Pill = GObject.registerClass(class SkyTuxPill extends St.BoxLayout {
    _init() {
        super._init({
            visible: false, opacity: 0,
            style: 'background-color: rgba(24, 26, 32, 0.94); border: 1px solid rgba(255, 122, 0, 0.5); '
                + 'border-radius: 20px; height: 38px; padding: 0 17px 0 7px; spacing: 8px;',
        });
        const face = new St.Widget({layout_manager: new Clutter.BinLayout(), y_align: Clutter.ActorAlign.CENTER});
        this._lamp = new St.Widget({style: 'width: 28px; height: 28px; border-radius: 14px; background-color: #ff7a00;'});
        this._penguin = new Penguin();
        face.add_child(this._lamp);
        face.add_child(this._penguin);
        this.add_child(face);
        const label = style => {
            const text = new St.Label({style, y_align: Clutter.ActorAlign.CENTER});
            text.clutter_text.ellipsize = Pango.EllipsizeMode.END;
            this.add_child(text);
            return text;
        };
        this._app = label('color: #ffffff; font-size: 14px; font-weight: 600; max-width: 200px;');
        this._doing = label('color: #ffb066; font-size: 14px; max-width: 370px;');
        this._shown = false;
        this._blink = 0;
    }

    say(app, doing) {
        const shown = doing !== '';
        if (shown) {
            this._app.text = app;
            this._doing.text = doing;
            const monitor = Main.layoutManager.currentMonitor ?? Main.layoutManager.primaryMonitor;
            if (!monitor)
                return;
            const area = Main.layoutManager.getWorkAreaForMonitor(monitor.index);
            const [, , width] = this.get_preferred_size();
            this.set_position(Math.round(area.x + (area.width - width) / 2), area.y + 12 * scaleFactor());
        }
        if (shown === this._shown)
            return;
        this._shown = shown;
        if (shown) {
            this.show();
            if (!this._blink) {
                this.translation_y = -10 * scaleFactor();
                this._lamp.opacity = 255;
                this._lamp.ease({
                    opacity: 115, duration: 800, repeatCount: -1, autoReverse: true,
                    mode: Clutter.AnimationMode.EASE_IN_OUT_SINE,
                });
                this._wink(false);
            }
        }
        this.ease({
            opacity: shown ? 255 : 0, translation_y: shown ? 0 : -10 * scaleFactor(), duration: 220,
            mode: Clutter.AnimationMode.EASE_OUT_CUBIC, onComplete: () => this._shown || this._rest(),
        });
    }

    _wink(closed) {
        this._penguin.blink(closed);
        this._blink = GLib.timeout_add(GLib.PRIORITY_DEFAULT, closed ? 130 : 2600, () => {
            this._wink(!closed);
            return GLib.SOURCE_REMOVE;
        });
    }

    _rest() {
        this.hide();
        this._lamp.remove_all_transitions();
        if (this._blink)
            GLib.source_remove(this._blink);
        this._blink = 0;
    }

    destroy() {
        this.remove_all_transitions();
        this._rest();
        super.destroy();
    }
});

const WRITING_WIDTH = 430; // as long as there is something to say, so that it does not shrink under the user's mouse
const EMPTY = 60, PAUSE = 120; // seconds after which an empty box, and one with a text that nobody goes on with, closes
const REST = 300; // seconds after which the penguin goes
const HEAR = 20; // seconds after which a program that waits for the user gets an answer in any case
const TOLD = {app: 'string', doing: 'string', through: 'boolean', expect: 'boolean', stopped: 'boolean'};
const WORDS = ['write', 'hint', 'close', 'sent', 'kept', 'stopped'];

// The pill of a program that lets the user write to it at any time. When there is nothing to say, only the penguin is left.
const WritingPill = GObject.registerClass({
    Signals: {'write': {}, 'send': {param_types: [GObject.TYPE_STRING]}, 'shut': {}, 'dismiss': {}},
}, class SkyTuxWritingPill extends St.BoxLayout {
    _init() {
        super._init({visible: false});
        const face = new St.Widget({layout_manager: new Clutter.BinLayout(), y_align: Clutter.ActorAlign.CENTER});
        face.add_child(new St.Widget({
            style: 'width: 28px; height: 28px; border-radius: 14px; background-color: #ff7a00;',
        }));
        this._penguin = new Penguin();
        face.add_child(this._penguin);
        this.add_child(face);
        const label = style => {
            const text = new St.Label({style, y_align: Clutter.ActorAlign.CENTER});
            text.clutter_text.ellipsize = Pango.EllipsizeMode.END;
            this.add_child(text);
            return text;
        };
        this._app = label('color: #ffffff; font-size: 14px; font-weight: 600; max-width: 200px;');
        this._doing = label('color: #ffb066; font-size: 14px;');
        this._doing.x_expand = true;
        const icon = name => new St.Icon({
            icon_name: name, style: 'icon-size: 16px; color: rgba(255, 255, 255, 0.75);', y_align: Clutter.ActorAlign.CENTER,
        });
        this._pencil = icon('document-edit-symbolic');
        this.add_child(this._pencil);
        this.entry = new St.Entry({
            can_focus: true, x_expand: true, y_align: Clutter.ActorAlign.CENTER,
            style: 'background-color: transparent; border: none; box-shadow: none; color: #ffffff; caret-color: #ff7a00; '
                + 'font-size: 14px; padding: 0 2px; margin: 0; min-height: 0;',
        });
        this.entry.clutter_text.max_length = 4000;
        this.entry.clutter_text.connect('activate', () => this.emit('send', this.entry.text));
        this.entry.clutter_text.connect('key-press-event', (_text, event) => {
            if (event.get_key_symbol() !== Clutter.KEY_Escape)
                return Clutter.EVENT_PROPAGATE;
            this.emit('shut');
            return Clutter.EVENT_STOP;
        });
        this.add_child(this.entry);
        this._close = new St.Button({
            child: icon('window-close-symbolic'), style: 'padding: 4px;', y_align: Clutter.ActorAlign.CENTER,
        });
        this._close.connect('clicked', () => this.emit('shut'));
        this.add_child(this._close);
        this._place = null;
        this._blink = 0;
        this.connect('button-press-event', (_pill, event) => {
            if (event.get_button() === 3 && !this.entry.visible) {
                this.emit('dismiss');
                return Clutter.EVENT_STOP;
            }
            return this._press(event.get_button() === 1);
        });
        this.connect('touch-event', (_pill, event) => this._press(event.type() === Clutter.EventType.TOUCH_BEGIN));
    }

    _press(counts) {
        if (this.entry.visible)
            return Clutter.EVENT_PROPAGATE; // or the cross would not notice it
        if (counts)
            this.emit('write');
        return Clutter.EVENT_STOP;
    }

    // The next time it is drawn it is on the monitor with the mouse.
    move() {
        this._place = null;
    }

    draw({app, doing, through, open, stopped, said, words}) {
        const text = said || (stopped ? words.stopped : doing);
        const bare = !open && !text;
        this._place = Main.layoutManager.monitors[this._place] ? this._place
            : (Main.layoutManager.currentMonitor ?? Main.layoutManager.primaryMonitor)?.index ?? null;
        // Nobody wants a penguin on a film.
        if (this._place === null || bare && Main.layoutManager.monitors[this._place].inFullscreen) {
            this.hide();
            this._wink(null);
            return;
        }
        this._app.text = said || stopped ? '' : app;
        this._app.visible = !open && this._app.text !== '';
        this._doing.text = text;
        this._doing.visible = !open && !bare;
        this._pencil.visible = !open && !bare;
        this._pencil.opacity = through || said ? 0 : 255;
        this.entry.visible = this._close.visible = open;
        this.entry.hint_text = words.hint;
        this._close.accessible_name = words.close;
        this.accessible_name = words.write;
        this.style = bare ? 'border: 1px solid transparent; height: 38px; padding: 0 5px;'
            : 'background-color: rgba(24, 26, 32, 0.94); border: 1px solid rgba(255, 122, 0, 0.5); border-radius: 20px; '
                + `height: 38px; padding: 0 12px 0 7px; spacing: 8px; width: ${WRITING_WIDTH - 21}px;`;
        // While the assistant uses the mouse, clicks go to what is behind it.
        if (this.reactive !== (!through || open)) {
            this.reactive = !this.reactive;
            this.queue_relayout(); // otherwise GNOME notices only when the mouse moves
        }
        this.show();
        const area = Main.layoutManager.getWorkAreaForMonitor(this._place);
        const [, , width] = this.get_preferred_size();
        this.set_position(Math.round(area.x + (area.width - width) / 2), area.y + 12 * scaleFactor());
        if (!this._blink)
            this._wink(false);
    }

    rest() {
        this.hide();
        this._wink(null);
    }

    _wink(closed) {
        if (this._blink)
            GLib.source_remove(this._blink);
        this._blink = 0;
        if (closed === null)
            return;
        this._penguin.blink(closed);
        this._blink = GLib.timeout_add(GLib.PRIORITY_DEFAULT, closed ? 130 : 2600, () => {
            this._blink = 0;
            this._wink(!closed);
            return GLib.SOURCE_REMOVE;
        });
    }

    destroy() {
        this._wink(null);
        super.destroy();
    }
});

// What the user had begun to write to each program, and what it has not got yet. GNOME switches extensions off on the lock
// screen, and this stays.
const drafts = new Map();
const unread = new Map();
let lastNumber = 0;

// Goes up even if the program or the extension starts anew, so that nobody takes a new text for an old one.
function nextNumber() {
    lastNumber = Math.max(lastNumber + 1, GLib.get_monotonic_time());
    return lastNumber;
}

let desk = null;

// The programs the user can write to. The pill belongs to the one that used the desktop last.
class Notes {
    constructor() {
        // Right above the windows, so that menus, notifications and the overview cover it.
        desk = new Overlay();
        Main.layoutManager.uiGroup.insert_child_above(desk, global.window_group);
        this._pill = new WritingPill();
        desk.add_child(this._pill);
        this._pill.connect('write', () => this._write());
        this._pill.connect('send', (_pill, text) => this._send(text.trim()));
        this._pill.connect('shut', () => this._shut());
        // The next call brings it back.
        this._pill.connect('dismiss', () => this._leave());
        this._pill.entry.clutter_text.connect('text-changed', () => {
            this._changed = GLib.get_monotonic_time();
        });
        this._clients = new Map();
        this._current = null;
        this._said = this._look = this._rest = 0;
        global.display.connectObject('in-fullscreen-changed', () => this._draw(), this);
        Main.layoutManager.connectObject('monitors-changed', () => this._draw(), this);
        // A menu gives the keyboard back to where it was, and by then the box may be closed.
        global.stage.connectObject('notify::key-focus', () => {
            if (writing() && !this._current?.open)
                global.stage.set_key_focus(null);
        }, this);
        // Some of these programs may have ended meanwhile, and that shows at once.
        for (const name of new Set([...drafts.keys(), ...unread.keys()]))
            this._client(name);
    }

    // What a program tells about itself, or asks for. The answer comes when that is so.
    say(name, said) {
        const client = this._client(name);
        if (said.gone) {
            this._end(name);
            return this._answer(client, said);
        }
        for (const [key, type] of Object.entries(TOLD)) {
            if (typeof said[key] === type)
                client[key] = said[key];
        }
        for (const key of WORDS) {
            if (typeof said.words?.[key] === 'string')
                client.words[key] = said.words[key];
        }
        if (said.hide && this._current === client)
            this._leave();
        if (said.through || said.show) {
            if (this._current !== client)
                this._take(client);
            if (!client.open)
                this._pill.move();
        }
        if (this._current === client)
            this._draw();
        return this._answer(client, said);
    }

    // Answers as soon as there is something the program has not seen.
    hear(name, said, invocation) {
        const client = this._client(name);
        this._reply(client);
        client.waiting = [invocation, said, GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, HEAR, () => {
            client.waiting[2] = 0;
            this._reply(client);
            return GLib.SOURCE_REMOVE;
        })];
        if (client.number > said.seen)
            this._reply(client);
    }

    _client(name) {
        let client = this._clients.get(name);
        if (!client) {
            client = {
                name, app: '', doing: '', through: false, expect: false, stopped: false, open: false, said: '',
                words: Object.fromEntries(WORDS.map(key => [key, ''])), number: nextNumber(), texts: unread.get(name) ?? [],
                waiting: null,
            };
            client.watch = Gio.bus_watch_name(Gio.BusType.SESSION, name, Gio.BusNameWatcherFlags.NONE, null, () => this._end(name));
            this._clients.set(name, client);
        }
        return client;
    }

    // Keeps each text until the program has said that it got it.
    _answer(client, {got = 0}) {
        client.texts = client.texts.filter(([number]) => number > got);
        return JSON.stringify({number: client.number, open: client.open, texts: client.texts});
    }

    _reply(client) {
        if (!client.waiting)
            return;
        const [invocation, said, timer] = client.waiting;
        client.waiting = null;
        if (timer)
            GLib.source_remove(timer);
        invocation.return_value(new GLib.Variant('(s)', [this._answer(client, said)]));
    }

    _forget(name) {
        const client = this._clients.get(name);
        if (!client)
            return;
        if (this._current === client)
            this._leave();
        this._clients.delete(name);
        unread.set(name, client.texts);
        Gio.bus_unwatch_name(client.watch);
        this._reply(client);
    }

    // The program itself has ended. One that still waits for the user gets the pill back.
    _end(name) {
        const shown = this._current?.name === name;
        this._forget(name);
        drafts.delete(name);
        unread.delete(name);
        const next = shown && [...this._clients.values()].filter(client => client.expect && client.waiting).pop();
        if (next)
            this._take(next);
    }

    _take(client) {
        this._leave();
        this._current = client;
        this._pill.entry.text = drafts.get(client.name) ?? '';
        this._pill.move();
        this._draw();
    }

    // Another program, or a window of this one, takes the place of the pill.
    _leave() {
        const client = this._current;
        if (!client)
            return;
        this._shut();
        this._quiet();
        drafts.set(client.name, this._pill.entry.text);
        this._current = null;
        this._draw();
        this._pill.rest();
    }

    _draw() {
        const client = this._current;
        if (client)
            this._pill.draw(client);
        const busy = !client || ['through', 'open', 'expect', 'stopped', 'doing', 'said'].some(key => client[key]);
        if (busy && this._rest) {
            GLib.source_remove(this._rest);
            this._rest = 0;
        } else if (!busy && !this._rest) {
            this._rest = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, REST, () => {
                this._rest = 0;
                this._leave();
                return GLib.SOURCE_REMOVE;
            });
        }
    }

    _write() {
        const client = this._current;
        if (!client || client.through || client.open)
            return;
        this._quiet();
        client.open = true;
        client.number = nextNumber();
        this._changed = GLib.get_monotonic_time();
        this._draw();
        this._pill.entry.grab_key_focus();
        // The assistant waits for as long as it is open.
        this._look = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, 1, () => {
            const limit = this._pill.entry.text.trim() ? PAUSE : EMPTY;
            if (GLib.get_monotonic_time() - this._changed < limit * 1e6)
                return GLib.SOURCE_CONTINUE;
            this._look = 0;
            this._shut();
            return GLib.SOURCE_REMOVE;
        });
        this._reply(client);
    }

    _shut() {
        const client = this._current;
        if (!client?.open)
            return;
        if (this._look)
            GLib.source_remove(this._look);
        this._look = 0;
        client.open = false;
        client.number = nextNumber();
        // The window that had the keyboard gets it back.
        if (writing())
            global.stage.set_key_focus(null);
        this._draw();
        this._reply(client);
    }

    _send(text) {
        const client = this._current;
        if (!client?.open || !text)
            return;
        this._pill.entry.text = '';
        client.texts.push([nextNumber(), text]);
        client.said = client.expect ? client.words.sent : client.words.kept;
        this._shut();
        this._said = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 3500, () => {
            this._said = 0;
            client.said = '';
            this._draw();
            return GLib.SOURCE_REMOVE;
        });
    }

    _quiet() {
        if (this._said)
            GLib.source_remove(this._said);
        this._said = 0;
        if (this._current)
            this._current.said = '';
    }

    destroy() {
        global.stage.disconnectObject(this);
        global.display.disconnectObject(this);
        Main.layoutManager.disconnectObject(this);
        for (const name of [...this._clients.keys()])
            this._forget(name);
        this._pill.destroy();
        desk.destroy();
        desk = null;
    }
}

// Whether the user is writing to the assistant.
function writing() {
    const key = global.stage.key_focus;
    return Boolean(key && desk?.contains(key));
}

let overlay = null;

// Shows what the program that owns the name says it is doing.
class Show {
    constructor() {
        overlay = new Overlay();
        Main.layoutManager.uiGroup.add_child(overlay);
        this._light = new Light();
        this._wave = new Wave();
        this._pill = new Pill();
        for (const part of [this._light, this._wave, this._pill])
            overlay.add_child(part);
        this._lit = false;
        this._presses = null;
        this._timer = 0;
        this._watch = Gio.bus_watch_name(Gio.BusType.SESSION, LIGHT, Gio.BusNameWatcherFlags.NONE,
            (_connection, _name, owner) => this._begin(owner), () => this._end());
    }

    _begin(owner) {
        this._end(true);
        overlay.get_parent().set_child_above_sibling(overlay, null);
        this._cancel = new Gio.Cancellable();
        this._ask(owner, this._cancel);
        this._timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 100, () => {
            this._ask(owner, this._cancel);
            return GLib.SOURCE_CONTINUE;
        });
    }

    _ask(owner, cancel) {
        Gio.DBus.session.call(owner, '/org/skytux/Glow', LIGHT, 'State', null, new GLib.VariantType('(ssbiii)'),
            Gio.DBusCallFlags.NO_AUTO_START, 1000, cancel, (connection, result) => {
                let state;
                try {
                    state = connection.call_finish(result).deepUnpack();
                } catch {
                    // An older SkyTux only has the light.
                    if (!cancel.is_cancelled())
                        this._turn(true);
                    return;
                }
                if (!cancel.is_cancelled())
                    this._tell(...state);
            });
    }

    _tell(app, doing, mouse, presses, x, y) {
        this._pill.say(app, doing);
        this._turn(mouse);
        if (presses > 0 && presses !== this._presses)
            this._wave.spread(x, y);
        this._presses = presses;
    }

    _turn(on) {
        if (on !== this._lit)
            this._light.turn(on);
        this._lit = on;
    }

    // The next action may begin while the light still goes out.
    _end(again = false) {
        this._cancel?.cancel();
        this._cancel = null;
        if (this._timer)
            GLib.source_remove(this._timer);
        this._timer = 0;
        if (!again) {
            this._turn(false);
            this._pill.say('', '');
        }
    }

    destroy() {
        Gio.bus_unwatch_name(this._watch);
        this._end(true);
        for (const part of [this._light, this._pill])
            part.destroy();
        overlay.destroy();
        overlay = null;
    }
}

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

// The window that gets the keys, or null while a dialog of the shell inside that window, or the pill, gets them.
function focused() {
    if (writing())
        return null;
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
    const layers = Main.layoutManager.uiGroup.get_children().filter(layer => layer !== overlay && layer !== desk);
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

const PILL_ROOM = 60; // from the top of the screen to below the pill

// Put the bar of the work in the background at the top of the screen, below the pill. Returns false until it is there. Only
// the program the bar belongs to can ask for that.
function place(pid, focus) {
    const windows = global.get_window_actors().map(actor => actor.meta_window).filter(window => window);
    const window = windows.filter(w => w.get_pid() === pid && w.get_window_type() !== Meta.WindowType.TOOLTIP
        && !w.is_override_redirect()).pop();
    if (!window)
        return false;
    const monitor = Main.layoutManager.currentMonitor ?? Main.layoutManager.primaryMonitor;
    const area = Main.layoutManager.getWorkAreaForMonitor(monitor.index);
    const frame = window.get_frame_rect();
    if (!frame.width)
        return false;
    const x = Math.round(area.x + (area.width - frame.width) / 2), gap = 8 * scaleFactor();
    let y = area.y + PILL_ROOM * scaleFactor();
    // The bar of another session may be there.
    const others = windows.filter(w => w !== window && w.is_above() && w.get_wm_class() === 'skytux').map(w => w.get_frame_rect());
    for (const other of others.sort((a, b) => a.y - b.y)) {
        if (Math.abs(other.x + other.width / 2 - x - frame.width / 2) < 3
            && other.y < y + frame.height + gap && other.y + other.height + gap > y)
            y = other.y + other.height + gap;
    }
    window.make_above();
    window.stick();
    window.hide_from_window_list?.(); // not in every version
    const active = global.display.focus_window;
    if (focus) {
        if (active !== window)
            Main.activateWindow(window);
    } else if (active === window) {
        // GNOME gives a new window the keyboard.
        const workspace = global.workspace_manager.get_active_workspace();
        const before = global.display.get_tab_list(Meta.TabList.NORMAL, workspace)
            .find(w => w.get_pid() !== pid && !w.minimized);
        before?.activate(global.get_current_time());
    }
    if (Math.abs(frame.x - x) < 2 && Math.abs(frame.y - y) < 2)
        return true;
    window.move_frame(true, x, y);
    return false;
}

export default class SkyTuxExtension extends Extension {
    enable() {
        this._object = Gio.DBusExportedObject.wrapJSObject(INTERFACE, {
            Look: () => JSON.stringify(look()),
            // On the lock screen GNOME switches extensions off, so this only covers the moments around it.
            Locked: () => Main.sessionMode.isLocked || Boolean(Main.screenShield?.locked),
            Type: type,
            PlaceAsync: ([focus], invocation) => {
                Gio.DBus.session.call('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
                    'GetConnectionUnixProcessID', new GLib.Variant('(s)', [invocation.get_sender()]), null,
                    Gio.DBusCallFlags.NONE, 1000, null, (connection, result) => {
                        let done = false;
                        try {
                            const [pid] = connection.call_finish(result).deepUnpack();
                            done = place(pid, focus === 'focus');
                        } catch (error) {
                            console.warn(`SkyTux could not place the box: ${error.message}`);
                        }
                        invocation.return_value(new GLib.Variant('(b)', [done]));
                    });
            },
            SayAsync: ([said], invocation) => {
                let answer;
                try {
                    answer = this._notes.say(invocation.get_sender(), JSON.parse(said) ?? {});
                } catch (error) {
                    invocation.return_dbus_error('org.skytux.Error', error.message);
                    return;
                }
                invocation.return_value(new GLib.Variant('(s)', [answer]));
            },
            HearAsync: ([said], invocation) => {
                let heard;
                try {
                    heard = JSON.parse(said) ?? {};
                } catch (error) {
                    invocation.return_dbus_error('org.skytux.Error', error.message);
                    return;
                }
                this._notes.hear(invocation.get_sender(), heard, invocation);
            },
            Activate: id => {
                const actor = global.get_window_actors().find(a => String(a.meta_window?.get_id()) === id);
                if (actor)
                    Main.activateWindow(actor.meta_window);
                return Boolean(actor);
            },
        });
        this._notes = new Notes();
        this._object.export(Gio.DBus.session, PATH);
        this._show = new Show();
    }

    disable() {
        this._show.destroy();
        this._show = null;
        // Programs that wait get an answer first.
        this._notes.destroy();
        this._notes = null;
        this._object.unexport();
        this._object = null;
    }
}
