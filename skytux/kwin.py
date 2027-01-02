import json
import os
import secrets
import tempfile
import time

from .glow import Glow
from .model import Job, Rect, Scene, Stop, Window


_KWIN = "org.kde.KWin"
_SCRIPTING = "org.kde.kwin.Scripting"
_SCRIPT = "org.kde.kwin.Script"
_REPLY = "org.skytux.Reply"
_REPLY_XML = f"""<node><interface name="{_REPLY}">
<method name="Reply"><arg type="s" direction="in"/><arg type="s" direction="in"/></method>
</interface></node>"""

_SCENE = """
const desktop = workspace.currentDesktop.id;
// A floating panel's window reaches past the space it reserves, but nothing is drawn or clickable there.
function reserved(w) {
    const r = w.frameGeometry;
    const frame = [r.x, r.y, r.width, r.height];
    if (!w.dock) return frame;
    const area = workspace.clientArea(KWin.MaximizeArea, w);
    const free = [area.x, area.y, area.width, area.height];
    const i = r.width >= r.height ? 1 : 0;
    const end = frame[i] + frame[i + 2], freeEnd = free[i] + free[i + 2];
    if (frame[i] < free[i]) frame[i + 2] = Math.min(end, free[i]) - frame[i];
    else if (end > freeEnd) { frame[i] = Math.max(frame[i], freeEnd); frame[i + 2] = end - frame[i]; }
    return frame;
}
// What SkyTux shows the user lets clicks through and is in no picture.
const light = w => w.pid === -1 && w.excludeFromCapture === true && ["skytux-glow", "skytux-pill", "skytux-ring"].includes(w.caption);
// So does the pill in which the user can write, while the assistant uses the mouse. Its process belongs to this one.
const note = w => target && w.pid === target && w.caption === "skytux-note-through";
const windows = workspace.stackingOrder.filter(w => !light(w) && !note(w)).map(w => {
    const resourceClass = w.resourceClass;
    const app = resourceClass instanceof ArrayBuffer
        ? String.fromCharCode(...new Uint8Array(resourceClass)) : String(resourceClass);
    return {
        id: String(w.internalId), app, title: w.caption, pid: w.pid,
        frame: reserved(w),
        shown: (w.onAllDesktops || w.desktops.some(d => d.id === desktop))
            && (!w.activities.length || w.activities.includes(workspace.currentActivity))
            && !w.minimized && !w.hidden,
        popup: w.popupWindow, parent: w.transientFor ? String(w.transientFor.internalId) : null,
        opacity: w.opacity
    };
});
const active = workspace.activeWindow;
const pointer = workspace.cursorPos;
const screens = workspace.screens.map(s => [s.geometry.x, s.geometry.y, s.geometry.width, s.geometry.height]);
return {windows, screens, active: active ? String(active.internalId) : null, pointer: [pointer.x, pointer.y]};
"""

_SHOW = """
const window = workspace.stackingOrder.find(w => String(w.internalId) === target);
if (!window) return false;
window.minimized = false;
workspace.activeWindow = window;
return true;
"""

_PLACE = """
const [pid, focus, last] = target;
// An earlier box may still be fading out.
const window = workspace.stackingOrder.filter(w => w.pid === pid && !w.popupWindow && !w.deleted).pop();
// Before the box is there, this only finds out which window has the keyboard.
if (!window) return [false, workspace.activeWindow ? String(workspace.activeWindow.internalId) : ""];
const area = workspace.clientArea(KWin.MaximizeArea, workspace.activeScreen, workspace.currentDesktop);
const size = window.frameGeometry;
const x = Math.round(area.x + (area.width - size.width) / 2);
let y = area.y + 12;
// There may be the bar of the background work, or something of another session. This one goes below them.
for (const other of workspace.stackingOrder.filter(w => w !== window && w.keepAbove && !w.deleted
        && String(w.resourceClass) === "skytux" && w.skipTaskbar
        && Math.abs(w.frameGeometry.x + w.frameGeometry.width / 2 - x - size.width / 2) < 3)
        .map(w => w.frameGeometry).sort((a, b) => a.y - b.y))
    if (other.y < y + size.height + 8 && other.y + other.height + 8 > y) y = other.y + other.height + 8;
window.noBorder = true;
window.keepAbove = true;
window.onAllDesktops = true;
window.skipTaskbar = window.skipPager = window.skipSwitcher = true;
if (window.excludeFromCapture !== undefined) window.excludeFromCapture = true;
// KWin gives a new window the keyboard and puts it in the middle, and it does so after the first calls of this.
if (focus) workspace.activeWindow = window;
else if (workspace.activeWindow === window) {
    const open = workspace.stackingOrder.filter(w => w.pid !== pid && !w.minimized && !w.hidden && !w.deleted
        && (w.onAllDesktops || w.desktops.some(d => d.id === workspace.currentDesktop.id)));
    // The box of another session is above all others, but the user need not be writing in it.
    const before = open.find(w => String(w.internalId) === last) ?? open.filter(w => w.normalWindow && !w.keepAbove).pop();
    if (before) workspace.activeWindow = before;
}
if (Math.abs(size.x - x) < 2 && Math.abs(size.y - y) < 2) return [true, null];
window.frameGeometry = {x, y, width: size.width, height: size.height};
return [false, null];
"""


class KWin:
    wheel = 10  # axis steps in one notch of the mouse wheel
    relative = False
    warps = False

    def __init__(self, bus):
        self.bus = bus
        self.glow = Glow(bus)
        self._active = None  # the window that had the keyboard before the box opened

    def _run(self, job, code, target=None):
        job.check()
        deadline = Job(min(2, job.left), job.cancelled)
        bus = self.bus
        context = bus.glib.MainContext.new()
        nonce = secrets.token_hex(24)
        name = f"skytux_{nonce}"
        path = f"/org/skytux/{name}"
        reply = []

        def receive(_connection, sender, _path, _interface, _method, params, invocation, *_user_data):
            received_nonce, payload = params.unpack()
            if sender != owner or received_nonce != nonce or reply:
                invocation.return_dbus_error(f"{_REPLY}.Rejected", "Unexpected reply.")
                return
            reply.append(payload)
            invocation.return_value(bus.glib.Variant("()", ()))

        registration = None
        filename = None
        loaded = []
        context.push_thread_default()
        try:
            owner = bus.owner(_KWIN, deadline)
            connection = bus.connection
            info = bus.gio.DBusNodeInfo.new_for_xml(_REPLY_XML).interfaces[0]
            registration = connection.register_object(path, info, receive, None, None)
            values = ", ".join(map(json.dumps, (connection.get_unique_name(), path, _REPLY, "Reply", nonce)))
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".js", delete=False) as file:
                filename = file.name
                file.write(
                    f"const target = {json.dumps(target)};\n"
                    f"const result = (() => {{{code}}})();\n"
                    f"callDBus({values}, JSON.stringify(result));\n"
                )

            def run():
                loaded.append(f"{name}_{len(loaded)}")
                script_id, = bus.call(
                    owner, "/Scripting", _SCRIPTING, "loadScript", "(ss)", (filename, loaded[-1]), deadline,
                )
                if script_id < 0:
                    raise Stop("KWin could not load the desktop script.")
                bus.call(owner, f"/Scripting/Script{script_id}", _SCRIPT, "run", "()", (), deadline)

            run()
            begun = time.monotonic()
            while not reply:
                deadline.check()
                # KWin numbers scripts by their count. When an earlier one has gone, the number may belong to
                # another script, which then ran instead. The next number is free.
                if len(loaded) == 1 and time.monotonic() - begun > 0.15:
                    run()
                if not context.iteration(False):
                    deadline.sleep(0.002)
            deadline.check()
            return json.loads(reply[0])
        except (bus.glib.Error, OSError, ValueError, Stop) as error:
            job.check()
            if deadline.left <= 0:
                raise Stop("KWin did not respond in time.") from None
            if isinstance(error, Stop):
                raise
            raise Stop("KWin could not answer the desktop query.") from None
        finally:
            try:
                for script in loaded:
                    try:
                        bus.call(owner, "/Scripting", _SCRIPTING, "unloadScript", "(s)", (script,))
                    except bus.glib.Error:
                        pass
            finally:
                try:
                    try:
                        if registration:
                            connection.unregister_object(registration)
                    finally:
                        if filename is not None:
                            os.unlink(filename)
                finally:
                    context.pop_thread_default()

    def look(self, job):
        note = getattr(self.glow, "note", None)
        data = self._run(job, _SCENE, note.pid if note is not None and note.alive else None)
        windows = tuple(Window(**(entry | {"frame": Rect(*entry["frame"])})) for entry in data["windows"])
        screens = tuple(Rect(*screen) for screen in data["screens"])
        return Scene(windows, data["active"], tuple(data["pointer"]), screens, self._effects(job))

    def _effects(self, job):
        try:
            effects, = self.bus.call(_KWIN, "/Effects", "org.freedesktop.DBus.Properties", "Get", "(ss)",
                                     ("org.kde.kwin.Effects", "activeEffects"), Job(min(1, job.left), job.cancelled))
        except self.bus.glib.Error:
            job.check()
            raise Stop("KWin could not answer the desktop query.") from None
        return frozenset(effects)

    def activate(self, job, window_id):
        if not self._run(job, _SHOW, window_id):
            raise Stop("The window is no longer available.")

    def place(self, job, focus):
        """Put this program's own window at the top of the screen. Returns False until it is there."""
        done, active = self._run(job, _PLACE, [os.getpid(), focus, self._active])
        if active is not None:
            self._active = active
        return done

    def locked(self, job):
        bus = self.bus
        service = "org.freedesktop.ScreenSaver"
        deadline = Job(min(job.left, 2), job.cancelled)
        try:
            return bus.call(service, "/ScreenSaver", service, "GetActive", "()", (), deadline)[0]
        except bus.glib.Error as error:
            job.check()
            if bus.gio.DBusError.get_remote_error(error) in {
                "org.freedesktop.DBus.Error.ServiceUnknown", "org.freedesktop.DBus.Error.NameHasNoOwner",
            }:
                return False
            raise Stop("Could not check whether the screen is locked.") from None
