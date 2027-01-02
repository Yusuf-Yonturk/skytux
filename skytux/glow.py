"""What the user sees of the assistant at work: an orange light around the mouse and, on KDE Plasma and GNOME, a pill at the
top of the screen that says what it is doing, and a wave at the place it is about to press. The desktop draws them and
leaves them out of the assistant's pictures.
"""

import hashlib
import os
import tempfile
import threading
from pathlib import Path

from . import apps
from .model import Job, Stop, plain

# The light is on while some process owns this name, so it also goes out when that process dies.
_NAME = "org.skytux.Glow"
_SCRIPT = "skytux-glow"
_DBUS = "org.freedesktop.DBus"
_LINGER = 2.5  # seconds it stays on after an action, because the next one often follows

_PATH = "/org/skytux/Glow"
_STATE_XML = f"""<node><interface name="{_NAME}"><method name="State">
<arg name="app" type="s" direction="out"/><arg name="doing" type="s" direction="out"/>
<arg name="mouse" type="b" direction="out"/>
<arg name="ring" type="i" direction="out"/><arg name="x" type="i" direction="out"/><arg name="y" type="i" direction="out"/>
</method></interface></node>"""

# Never the text it types: that may be private, and others may see the screen.
_ENGLISH = {
    "screen": "Screen", "look": "Looking", "ask": "Waiting for your permission", "open": "Opening", "click": "Clicking",
    "drag": "Dragging", "scroll": "Scrolling", "type": "Typing", "key": "Pressing keys", "wait": "Waiting",
    "wait_stable": "Waiting", "think": "Thinking",
}
_TURKISH = {
    "screen": "Ekran", "look": "Bakıyor", "ask": "Senden izin bekliyor", "open": "Açıyor", "click": "Tıklıyor",
    "drag": "Sürüklüyor", "scroll": "Kaydırıyor", "type": "Yazıyor", "key": "Tuşlara basıyor", "wait": "Bekliyor",
    "wait_stable": "Bekliyor", "think": "Düşünüyor",
}


def words():
    """What the assistant does, in the user's language."""
    language = next((os.environ[k] for k in ("LC_ALL", "LC_MESSAGES", "LANG") if os.environ.get(k)), "")
    return _TURKISH if language.startswith("tr") else _ENGLISH

_QML = """import QtQuick
import QtQuick.Shapes
import QtQuick.Window as QuickWindow
import org.kde.kwin as KWin

QuickWindow.Window {
    id: glow

    property bool ready: false
    property bool lit: false
    property bool owned: true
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
        opacity: glow.ready && glow.lit ? 1 : 0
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
            if (window.pid !== -1) return;
            for (const own of [glow, pill, ring]) {
                if (window.caption === own.title) {
                    window.excludeFromCapture = true;
                    own.ready = true;
                }
            }
        }
    }

    property QtObject owner: KWin.DBusCall {
        service: "org.skytux.Glow"
        path: "/org/skytux/Glow"
        dbusInterface: "org.skytux.Glow"
        method: "State"
        onFinished: answer => {
            pill.dodge();
            pill.app = answer[0];
            pill.doing = answer[1];
            glow.lit = answer[2];
            if (answer[3] !== ring.count) {
                ring.count = answer[3];
                ring.spot = Qt.point(answer[4], answer[5]);
                if (ring.count > 0) {
                    first.spread.restart();
                    second.spread.restart();
                }
            }
            glow.update(true);
        }
        onFailed: {
            glow.lit = false;
            glow.update(false);
        }
    }
    function update(answered) {
        owned = answered;
        if (ending && !owned) {
            watch.stop();
            visible = false;
            pill.visible = false;
            ring.visible = false;
            unload.call();
        }
        ending = false;
    }
    property QtObject watch: Timer {
        interval: 100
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
        running: !glow.owned
        onTriggered: {
            // The next action may have begun since the last look.
            glow.ending = true;
            glow.owner.call();
        }
    }

    // An older KWin cannot leave the light out of the pictures the assistant gets, so there it stays off.
    Component.onCompleted: {
        visible = KWin.Workspace.stackingOrder.some(w => w.excludeFromCapture !== undefined);
        pill.visible = visible;
        ring.visible = visible;
        owner.call();
    }

    // Spreads from the place while the mouse is still on its way there.
    property QtObject ringWindow: QuickWindow.Window {
        id: ring

        property bool ready: false
        property int count: 0  // the presses so far
        property point spot

        width: 72
        height: 72
        x: Math.round(spot.x - width / 2)
        y: Math.round(spot.y - height / 2)
        title: "skytux-ring"
        color: "transparent"
        flags: glow.flags
        visible: false

        component Wave: Shape {
            id: wave
            property int delay: 0
            property alias spread: spreading
            anchors.fill: parent
            opacity: 0
            ShapePath {
                strokeWidth: -1
                fillGradient: RadialGradient {
                    centerX: 36; centerY: 36; centerRadius: 36; focalX: 36; focalY: 36
                    GradientStop { position: 0; color: "#30ff7a00" }
                    GradientStop { position: 0.55; color: "#70ff7a00" }
                    GradientStop { position: 0.8; color: "#c0ff8c1a" }
                    GradientStop { position: 1; color: "#00ff7a00" }
                }
                PathAngleArc { centerX: 36; centerY: 36; radiusX: 36; radiusY: 36; startAngle: 0; sweepAngle: 360 }
            }
            SequentialAnimation {
                id: spreading
                PropertyAction { target: wave; property: "opacity"; value: 0 }
                PauseAnimation { duration: wave.delay }
                ParallelAnimation {
                    NumberAnimation { target: wave; property: "scale"; from: 0.12; to: 1; duration: 620; easing.type: Easing.OutCubic }
                    NumberAnimation { target: wave; property: "opacity"; from: ring.ready ? 1 : 0; to: 0; duration: 620; easing.type: Easing.InQuad }
                }
            }
        }
        Wave { id: first }
        Wave { id: second; delay: 220 }
    }

    property QtObject pillWindow: QuickWindow.Window {
        id: pill

        property bool ready: false
        property string app
        property string doing
        readonly property bool shown: ready && glow.owned && doing !== ""
        readonly property rect area: KWin.Workspace.clientArea(KWin.Workspace.MaximizeArea,
            KWin.Workspace.screenAt(KWin.Workspace.cursorPos) ?? KWin.Workspace.activeScreen,
            KWin.Workspace.currentDesktop)
        property real top: area.y

        function dodge() {
            // Below the blue bar of the background work, if there is one. KWin does not tell when that moves.
            top = KWin.Workspace.stackingOrder.filter(w => String(w.resourceClass) === "skytux"
                && w.keepAbove && w.skipTaskbar && !w.deleted
                && Math.abs(w.frameGeometry.x + w.frameGeometry.width / 2 - area.x - area.width / 2) < 3)
                .reduce((y, w) => Math.max(y, w.frameGeometry.y + w.frameGeometry.height - 4), area.y);
        }

        width: 640
        height: 64
        x: Math.round(area.x + (area.width - width) / 2)
        y: Math.round(top)
        title: "skytux-pill"
        color: "transparent"
        flags: glow.flags
        visible: false

        Rectangle {
            id: body
            anchors.horizontalCenter: parent.horizontalCenter
            y: pill.shown ? 12 : 2
            width: Math.min(row.implicitWidth + 26, pill.width - 8)
            height: 40
            radius: 20
            color: "#f0181a20"
            border { width: 1; color: "#80ff7a00" }
            opacity: pill.shown ? 1 : 0
            clip: true
            Behavior on y { NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }
            Behavior on opacity { NumberAnimation { duration: 220; easing.type: Easing.InOutQuad } }
            Behavior on width { NumberAnimation { duration: 160; easing.type: Easing.OutCubic } }

            Row {
                id: row
                x: 8
                anchors.verticalCenter: parent.verticalCenter
                spacing: 8

                // A penguin that blinks, in front of the light that also surrounds the mouse.
                Item {
                    width: 28
                    height: 28
                    anchors.verticalCenter: parent.verticalCenter
                    Rectangle {
                        anchors.fill: parent
                        radius: 14
                        color: "#ff7a00"
                        SequentialAnimation on opacity {
                            running: pill.shown
                            loops: Animation.Infinite
                            NumberAnimation { to: 0.45; duration: 800; easing.type: Easing.InOutSine }
                            NumberAnimation { to: 1; duration: 800; easing.type: Easing.InOutSine }
                        }
                    }
                    Rectangle { x: 4; y: 3; width: 20; height: 22; radius: 10; color: "#14161b" }
                    Rectangle { x: 6; y: 8; width: 9; height: 11; radius: 4.5; color: "white" }
                    Rectangle { x: 13; y: 8; width: 9; height: 11; radius: 4.5; color: "white" }
                    Rectangle { x: 8; y: 13; width: 12; height: 10; radius: 5; color: "white" }
                    Repeater {
                        model: [10, 15]
                        Rectangle {
                            required property int modelData
                            x: modelData; y: 11; width: 3; height: 4; radius: 1.5; color: "#14161b"
                            transform: Scale { origin.y: 2; yScale: blink.closed ? 0.2 : 1 }
                        }
                    }
                    Rectangle { x: 11; y: 16; width: 6; height: 4; radius: 2; color: "#ff9d2e" }
                    Timer {
                        id: blink
                        property bool closed: false
                        interval: closed ? 130 : 2600
                        repeat: true
                        running: pill.shown
                        onTriggered: closed = !closed
                    }
                }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    width: Math.min(implicitWidth, 200)
                    text: pill.app
                    textFormat: Text.PlainText
                    elide: Text.ElideRight
                    maximumLineCount: 1
                    color: "white"
                    font { pixelSize: 14; weight: Font.DemiBold }
                }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    width: Math.min(implicitWidth, 370)
                    text: pill.doing
                    textFormat: Text.PlainText
                    elide: Text.ElideRight
                    maximumLineCount: 1
                    color: "#ffb066"
                    font.pixelSize: 14
                }
            }
        }
    }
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
    """Tells the desktop when to show the light.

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
                self._prepare()  # the desktop asks as soon as there is an owner
                self._bus.call(_DBUS, "/org/freedesktop/DBus", _DBUS, "RequestName", "(su)", (_NAME, 0), short)
                self._draw(short)
            except (self._bus.glib.Error, OSError, KeyError, Stop):
                pass

    def _prepare(self):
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


class Sign(Light):
    """Also says what the assistant is doing. In GNOME the extension asks for that and draws the pill and the wave."""

    def __init__(self, bus):
        super().__init__(bus)
        self._state = "", "", False
        self._note = ""
        self._ring = 0, 0, 0
        self._served = False
        self._words = words()
        self.note = None  # the pill in which the user can write, if there is one. Then this draws none.

    def _noted(self):
        return self.note if self.note is not None and self.note.alive else None

    def _shown(self):
        """What the desktop draws."""
        return ("", "", self._state[2]) if self._noted() else self._state

    def tell(self, doing, app=None, mouse=True, note="", point=None):
        """Say what the assistant does now, in which application, and whether it moves the mouse for that.

        Without an application it is still the last one, and so is the note that says it better than the kind of step.
        An empty one means the whole screen. The point is where the mouse is about to press.
        """
        if app is not None:
            self._note = plain(note, 60).strip()
        if point is not None:
            self._ring = self._ring[0] + 1, *map(round, point)
        if app is None:
            app = self._state[0]
        else:
            app = apps.label(app) or self._words["screen"]
        self._state = app, self._note or self._words[doing], mouse
        if note := self._noted():
            note.tell(*self._state[:2])

    def off(self, now=False):
        # After an action comes the picture of its result, and the assistant looks at that.
        self._state = self._state[0], self._words["look"], self._state[2]
        if note := self._noted():
            note.tell(*self._state[:2])
        super().off(now)

    def _release(self):
        super()._release()
        if note := self._noted():
            note.idle()

    def _serve(self):
        """Answer the desktop's questions on a thread of their own, because the others are busy with the work."""
        glib, connection = self._bus.glib, self._bus.connection
        interface = self._bus.gio.DBusNodeInfo.new_for_xml(_STATE_XML).interfaces[0]
        context = glib.MainContext.new()

        def answer(_connection, _sender, _path, _interface, _method, _params, invocation, *_user_data):
            invocation.return_value(glib.Variant("(ssbiii)", self._shown() + self._ring))

        context.push_thread_default()
        try:
            connection.register_object(_PATH, interface, answer, None, None)
        finally:
            context.pop_thread_default()
        threading.Thread(target=glib.MainLoop.new(context, False).run, daemon=True).start()
        self._served = True

    def _prepare(self):
        if not self._served:
            self._serve()


class Glow(Sign):
    """Has KWin draw the light, the pill and the wave."""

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
