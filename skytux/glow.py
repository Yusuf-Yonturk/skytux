"""An orange light around the mouse while the assistant works, drawn by the desktop and left out of its pictures."""

import hashlib
import os
import tempfile
import threading
from pathlib import Path

from .model import Job, Stop

# The light is on while some process owns this name, so it also goes out when that process dies.
_NAME = "org.skytux.Glow"
_SCRIPT = "skytux-glow"
_DBUS = "org.freedesktop.DBus"
_LINGER = 2.5  # seconds it stays on after an action, because the next one often follows

_QML = """import QtQuick
import QtQuick.Shapes
import QtQuick.Window as QuickWindow
import org.kde.kwin as KWin

QuickWindow.Window {
    id: glow

    property bool lit: false
    property bool ending: false

    width: 104
    height: 104
    // The middle of the arrow, not its tip.
    x: Math.round(KWin.Workspace.cursorPos.x + 5 - width / 2)
    y: Math.round(KWin.Workspace.cursorPos.y + 8 - height / 2)
    title: "skytux-glow"
    color: "transparent"
    flags: Qt.FramelessWindowHint | Qt.BypassWindowManagerHint | Qt.WindowTransparentForInput
        | Qt.WindowDoesNotAcceptFocus
    visible: false

    Shape {
        id: light
        anchors.fill: parent
        opacity: glow.lit ? 1 : 0
        Behavior on opacity {
            NumberAnimation { duration: 220; easing.type: Easing.InOutQuad }
        }

        ShapePath {
            strokeWidth: -1
            fillGradient: RadialGradient {
                centerX: 52; centerY: 52; centerRadius: 52; focalX: 52; focalY: 52
                GradientStop { position: 0; color: "#b8ff7a00" }
                GradientStop { position: 0.3; color: "#90ff7a00" }
                GradientStop { position: 0.6; color: "#38ff7a00" }
                GradientStop { position: 1; color: "#00ff7a00" }
            }
            PathAngleArc { centerX: 52; centerY: 52; radiusX: 52; radiusY: 52; startAngle: 0; sweepAngle: 360 }
        }
    }

    property QtObject added: Connections {
        target: KWin.Workspace
        function onWindowAdded(window) {
            if (window.pid === -1 && window.caption === glow.title) {
                window.excludeFromCapture = true;
                glow.lit = true;
            }
        }
    }

    property QtObject owner: KWin.DBusCall {
        service: "org.freedesktop.DBus"
        path: "/org/freedesktop/DBus"
        dbusInterface: "org.freedesktop.DBus"
        method: "NameHasOwner"
        arguments: ["org.skytux.Glow"]
        onFinished: answer => glow.update(answer[0])
        onFailed: glow.update(false)
    }
    function update(owned) {
        lit = owned;
        if (ending && !owned) {
            watch.stop();
            visible = false;
            unload.call();
        }
        ending = false;
    }
    property QtObject watch: Timer {
        interval: 200
        repeat: true
        running: true
        onTriggered: glow.owner.call()
    }

    property QtObject unload: KWin.DBusCall {
        service: "org.kde.KWin"
        path: "/Scripting"
        dbusInterface: "org.kde.kwin.Scripting"
        method: "unloadScript"
        arguments: ["skytux-glow"]
    }
    property QtObject end: Timer {
        interval: 400
        running: !glow.lit
        onTriggered: {
            // The next action may have begun since the last look.
            glow.ending = true;
            glow.owner.call();
        }
    }

    // An older KWin cannot leave the light out of the pictures the assistant gets, so there it stays off.
    Component.onCompleted: visible = KWin.Workspace.stackingOrder.some(w => w.excludeFromCapture !== undefined)
}
"""


def _file():
    # KWin keeps every file it has loaded, and the listing of its folder, until the user logs out. A folder named
    # after the content makes it load a changed file.
    data = _QML.encode()
    folder = Path(os.environ["XDG_RUNTIME_DIR"]) / f"skytux-{hashlib.sha256(data).hexdigest()[:16]}"
    folder.mkdir(mode=0o700, exist_ok=True)
    path = folder / "Glow.qml"
    if not path.exists() or path.read_bytes() != data:
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as file:
            file.write(data)
        os.replace(file.name, path)
    return str(path)


class Light:
    """Tells the desktop when to show the light. In GNOME the extension draws it.

    Only decoration: whatever goes wrong here must not stop the work.
    """

    def __init__(self, bus):
        self._bus = bus
        self._lock = threading.Lock()
        self._timer = None

    def on(self, job):
        short = Job(min(0.5, job.left), job.cancelled)
        with self._lock:
            self._cancel()
            try:
                self._bus.call(_DBUS, "/org/freedesktop/DBus", _DBUS, "RequestName", "(su)", (_NAME, 0), short)
                self._draw(short)
            except (self._bus.glib.Error, OSError, KeyError, Stop):
                pass

    def _draw(self, job):
        pass

    def off(self, now=False):
        with self._lock:
            self._cancel()
            if now:
                self._release()
                return
            self._timer = threading.Timer(_LINGER, self._expire)
            self._timer.daemon = True
            self._timer.start()

    def _expire(self):
        with self._lock:
            if self._timer is threading.current_thread():
                self._timer = None
                self._release()

    def _cancel(self):
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _release(self):
        try:
            self._bus.call(_DBUS, "/org/freedesktop/DBus", _DBUS, "ReleaseName", "(s)", (_NAME,), Job(0.5))
        except (self._bus.glib.Error, Stop):
            pass


class Glow(Light):
    """Has KWin draw the light."""

    def _draw(self, job):
        kwin, scripting = "org.kde.KWin", "org.kde.kwin.Scripting"
        call, path = self._bus.call, _file()
        try:
            script, = call(kwin, "/Scripting", scripting, "loadDeclarativeScript", "(ss)", (path, _SCRIPT), job)
            if script >= 0:  # otherwise it is still on
                call(kwin, f"/Scripting/Script{script}", "org.kde.kwin.Script", "run", "()", (), job)
        except (self._bus.glib.Error, Stop):
            # Loaded but not running, it could never unload itself.
            call(kwin, "/Scripting", scripting, "unloadScript", "(s)", (_SCRIPT,), Job(0.1))
