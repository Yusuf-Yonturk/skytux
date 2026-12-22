import json
import os
import secrets
import tempfile

from .model import Job, Rect, Scene, Stop, Window


_KWIN = "org.kde.KWin"
_SCRIPTING = "org.kde.kwin.Scripting"
_SCRIPT = "org.kde.kwin.Script"
_REPLY = "org.kwinpilot.Reply"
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
const windows = workspace.stackingOrder.map(w => {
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


class SessionBus:
    def __init__(self):
        from gi.repository import Gio, GLib

        self.gio = Gio
        self.glib = GLib
        self._connection = None

    @property
    def connection(self):
        if self._connection is None:
            self._connection = self.gio.bus_get_sync(self.gio.BusType.SESSION)
        return self._connection

    def call(self, destination, path, interface, method, signature, args, job=None):
        if job is not None:
            job.check()
        timeout = 1000 if job is None else max(1, int(job.left * 1000))
        result = self.connection.call_sync(
            destination, path, interface, method, self.glib.Variant(signature, args), None,
            self.gio.DBusCallFlags.NO_AUTO_START, timeout, None,
        )
        return result.unpack()

    def owner(self, service, job):
        return self.call(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "GetNameOwner",
            "(s)", (service,), job,
        )[0]


class KWin:
    def __init__(self, bus):
        self.bus = bus

    def _run(self, job, code, target=None):
        job.check()
        deadline = Job(min(2, job.left), job.cancelled)
        bus = self.bus
        context = bus.glib.MainContext.new()
        nonce = secrets.token_hex(24)
        name = f"kwinpilot_{nonce}"
        path = f"/org/kwinpilot/{name}"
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
        load_attempted = False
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
            load_attempted = True
            script_id, = bus.call(
                owner, "/Scripting", _SCRIPTING, "loadScript", "(ss)", (filename, name), deadline,
            )
            if script_id < 0:
                raise Stop("KWin could not load the desktop script.")
            bus.call(owner, f"/Scripting/Script{script_id}", _SCRIPT, "run", "()", (), deadline)
            while not reply:
                deadline.check()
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
                if load_attempted:
                    try:
                        bus.call(owner, "/Scripting", _SCRIPTING, "unloadScript", "(s)", (name,))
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
        data = self._run(job, _SCENE)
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
