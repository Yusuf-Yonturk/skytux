import json
import os
import socket
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import gi

gi.require_version("Gdk", "3.0")

from skytux import hyprland
from skytux.desktop import Desktop
from skytux import __main__, consent, halo
from skytux.halo import _STEPS, Halo, _pixels
from skytux.hyprland import Hands, Hyprland, Keyboard, Pictures, Socket
from skytux.model import Job, Rect, Stop, Taken, Window
from skytux.pilot import Pilot
from skytux.policy import Policy, tier
from skytux.wayland import Wayland, uints


def client(address, name, at, size, workspace="1", **changes):
    return {"address": address, "mapped": True, "hidden": False, "at": at, "size": size, "floating": False,
            "workspace": {"address": workspace, "type": "normal", "id": int(workspace), "name": workspace},
            "class": name, "title": name.upper(), "pid": 10, "pinned": False, "fullscreen": 0,
            "allowedOverFullscreen": False, "stableId": "18", "acceptsInput": True, "monitor": 0} | changes


def monitor(**changes):
    return {"id": 0, "name": "DP-1", "x": 0, "y": 0, "width": 1280, "height": 800, "scale": 1.25, "transform": 0, "disabled": False,
            "activeWorkspace": {"address": "1"}, "specialWorkspace": {"address": ""}} | changes


class FakeLink:
    """Answers like Hyprland's command socket."""

    display = "/nowhere"

    def __init__(self):
        self.data = {"version": {"version": "0.57.2"}, "clients": [], "layers": {}, "monitors": [monitor()],
                     "activewindow": {}, "cursorpos": {"x": 5, "y": 6}, "locked": {"locked": False},
                     "getoption ecosystem:enforce_permissions": {"bool": False}, "binds": [], "getoption animations:enabled": {"bool": False}, "animations": [[]]}
        self.keyboard = {}
        self.sent = []
        self.on_dispatch = lambda action: None

    def read(self, job, *queries):
        return [self.data[query] for query in queries]

    def ask(self, command, job=None):
        assert command.startswith("repl ")
        return " ".join(f"{address}={mode}" for address, mode in self.keyboard.items()) + "\n"

    def dispatch(self, job, *actions):
        for action in actions:
            self.sent.append(action)
            self.on_dispatch(action)


def layer(address, x, y, w, h, namespace="panel"):
    return {"address": address, "x": x, "y": y, "w": w, "h": h, "namespace": namespace, "pid": 3, "alpha": 1}


class SceneTests(unittest.TestCase):
    def setUp(self):
        self.link = FakeLink()
        self.shell = Hyprland(self.link)

    def names(self):
        return [w.app for w in self.shell.look(Job()).windows]

    def test_only_new_enough_versions(self):
        for version in ("0.56.2", "0.9.0", "unknown", None):
            self.link.data["version"] = {"version": version}
            with self.subTest(version=version), self.assertRaises(Stop):
                Hyprland(self.link)
        for version in ("0.57.0", "0.60.1", "1.0.0"):
            self.link.data["version"] = {"version": version}
            Hyprland(self.link)

    def test_windows_come_bottom_to_top(self):
        self.link.data["clients"] = [
            client("0x1", "pinned", [0, 0], [9, 9], floating=True, pinned=True),
            client("0x2", "floating", [0, 0], [9, 9], floating=True),
            client("0x3", "tiled", [0, 0], [9, 9]),
            client("0x4", "full", [0, 0], [9, 9], fullscreen=2),
            client("0x5", "above", [0, 0], [9, 9], floating=True, allowedOverFullscreen=True)]
        self.link.data["layers"] = {"DP-1": {"levels": {
            "0": [layer("0x9", 0, 0, 99, 99, "wallpaper")], "2": [layer("0x7", 0, 0, 99, 9)],
            "3": [layer("0x8", 0, 0, 9, 9, "launcher"), layer("0xa", 0, 0, 99, 99, "skytux-glow")]}}}
        self.assertEqual(self.names(), ["tiled", "floating", "full", "above", "pinned", "panel", "launcher"])

    def test_only_windows_on_a_visible_workspace_are_shown(self):
        self.link.data["clients"] = [
            client("0x1", "here", [0, 0], [9, 9]), client("0x2", "elsewhere", [0, 0], [9, 9], "2"),
            client("0x3", "everywhere", [0, 0], [9, 9], "2", pinned=True),
            client("0x4", "tab", [0, 0], [9, 9], acceptsInput=False), client("0x5", "drawer", [0, 0], [9, 9], "7")]
        self.link.data["monitors"] = [monitor(specialWorkspace={"address": "7"})]
        shown = {w.app: w.shown for w in self.shell.look(Job()).windows}
        self.assertEqual(shown, {"here": True, "elsewhere": False, "everywhere": True, "tab": False, "drawer": True})

    def test_screens_are_logical(self):
        self.link.data["monitors"] = [monitor(), monitor(name="DP-2", x=1024, width=1500, height=1000, scale=1.6666666,
                                                         transform=1), monitor(name="off", disabled=True)]
        self.assertEqual(self.shell.look(Job()).screens, (Rect(0, 0, 1024, 640), Rect(1024, 0, 600, 900)))

    def test_a_layer_can_never_be_allowed(self):
        self.link.data["layers"] = {"DP-1": {"levels": {"3": [layer("0x8", 0, 0, 9, 9, "launcher")]}}}
        window, = self.shell.look(Job()).windows
        self.assertFalse(Policy({"*"}, set()).allows(window))

    def test_a_layer_that_takes_the_keyboard_takes_the_focus(self):
        self.link.data["clients"] = [client("0x1", "a", [0, 0], [9, 9])]
        self.link.data["activewindow"] = {"address": "0x1"}
        panel, launcher = layer("0x7", 0, 0, 1024, 30), layer("0x8", 300, 200, 400, 300)
        for used, mode, active in ((panel, 0, "0x1"), (panel, 2, None), (panel, 1, None),
                                   (launcher, 0, "0x1"), (launcher, 2, None), (launcher, 1, None), (panel, None, None)):
            self.link.data["layers"] = {"DP-1": {"levels": {"2": [used]}}}
            self.link.keyboard = {} if mode is None else {used["address"]: mode}
            with self.subTest(layer=used["address"], mode=mode):
                self.assertEqual(self.shell.look(Job()).active, active)

    def test_clearing_takes_the_keyboard_back_from_panels_that_were_there(self):
        self.link.data["clients"] = [client("0x1", "a", [0, 0], [9, 9])]
        self.link.data["activewindow"] = {"address": "0x1"}
        panel, late, strict = layer("0x7", 0, 0, 1024, 30), layer("0x8", 0, 99, 9, 9), layer("0x9", 0, 99, 9, 9)
        self.link.keyboard = {"0x7": 2, "0x8": 2, "0x9": 1}
        self.link.data["cursorpos"] = {"x": 500, "y": 400}
        self.link.data["layers"] = {"DP-1": {"levels": {"2": [panel]}}}
        with patch("skytux.hyprland.take_keyboard") as take:
            self.shell.clear(Job())
        take.assert_called_once_with("/nowhere")
        self.assertEqual(self.shell.look(Job()).active, "0x1")
        self.link.data["cursorpos"] = {"x": 500, "y": 10}  # the mouse on it gives it the keyboard again
        self.assertIsNone(self.shell.look(Job()).active)
        self.link.data["cursorpos"] = {"x": 500, "y": 400}
        for more in (late, strict):
            self.link.data["layers"]["DP-1"]["levels"]["2"] = [panel, more]
            self.assertIsNone(self.shell.look(Job()).active)
        with patch("skytux.hyprland.take_keyboard") as take, self.assertRaisesRegex(Stop, "has the keyboard"):
            self.shell.clear(Job())  # the user's launcher stays as it is
        self.link.data["layers"] = {}
        self.link.data["locked"] = {"locked": True}
        with patch("skytux.hyprland.take_keyboard", take), self.assertRaisesRegex(Stop, "has the keyboard"):
            self.shell.clear(Job())
        take.assert_not_called()

    def test_a_lock_screen_takes_the_focus(self):
        self.link.data["clients"] = [client("0x1", "a", [0, 0], [9, 9])]
        self.link.data["activewindow"] = {"address": "0x1"}
        self.link.data["locked"] = {"locked": True}
        self.assertIsNone(self.shell.look(Job()).active)

    def test_hidden_panels_and_decoration_cover_nothing(self):
        for changes, mode, covers in (({"alpha": 0}, 0, False), ({}, 0, True), ({"w": 1024, "h": 640}, 0, False),
                                      ({"w": 1024, "h": 640}, 2, True), ({"w": 1024, "h": 600}, 0, True)):
            self.link.data["layers"] = {"DP-1": {"levels": {"3": [layer("0x7", 0, 0, 1024, 30) | changes]}}}
            self.link.keyboard = {"0x7": mode}
            with self.subTest(changes=changes, mode=mode):
                self.assertEqual(bool(self.shell.look(Job()).windows), covers)

    def test_the_users_animations_decide_how_long_windows_move(self):
        def entry(name, speed=0, overridden=False, enabled=True):
            return {"name": name, "speed": speed, "overridden": overridden, "enabled": enabled}

        names = ("windowsMove", "windowsIn", "workspaces", "workspacesIn", "specialWorkspace")
        self.link.data["getoption animations:enabled"] = {"bool": True}
        for extra, seconds in (((entry("windows"), entry("global", 8, True)), 0.85),
                               ((entry("windows", 12, True), entry("global", 3, True)), 1.25),
                               ((entry("windows"), entry("global", 8, True, False)), 0.05),
                               ((entry("windows", 90, True), entry("global", 8, True)), 1.5)):
            self.link.data["animations"] = [[*map(entry, names), *extra], []]
            with self.subTest(seconds=seconds):
                self.assertAlmostEqual(Hyprland(self.link)._settling, seconds)

    def test_moving_windows_are_reported_for_a_moment(self):
        self.link.data["clients"] = [client("0x1", "a", [0, 0], [9, 9])]
        self.assertFalse(self.shell.look(Job()).effects)
        self.link.data["clients"] = [client("0x1", "a", [50, 0], [9, 9])]
        self.assertTrue(self.shell.look(Job()).effects)
        self.shell._settling = 0
        self.assertFalse(self.shell.look(Job()).effects)

    def test_incomplete_answers_stop_the_work(self):
        self.link.data["clients"] = [{"address": "0x1"}]
        with self.assertRaises(Stop):
            self.shell.look(Job())
        for answer in ({}, [], {"locked": "no"}, {"locked": None}):
            self.link.data["locked"] = answer
            with self.subTest(answer=answer), self.assertRaises(Stop):
                self.shell.locked(Job())

    def test_activate_uses_only_real_window_ids(self):
        self.link.data["clients"] = [client("0x1", "a", [0, 0], [9, 9])]
        for window in ('0x1" }) os.exit() --', "layer 0x8", "", "0x2"):
            with self.subTest(window=window), self.assertRaises(Stop):
                self.shell.activate(Job(), window)
        self.assertEqual(self.link.sent, [])
        self.shell.activate(Job(), "0x1")
        self.assertEqual(self.link.sent, ['focus({ window = "address:0x1" })',
                                          'window.alter_zorder({ mode = "top", window = "address:0x1" })'])

    def test_activate_opens_the_workspace_of_a_hidden_window_that_has_the_focus(self):
        self.link.data["clients"] = [client("0x1", "a", [0, 0], [9, 9], "2")]
        self.link.data["activewindow"] = {"address": "0x1"}
        self.shell.activate(Job(), "0x1")
        self.assertEqual(self.link.sent[0], "focus({ workspace = 2 })")

    def test_start_leaves_nothing_for_lua_or_the_shell_to_read(self):
        self.shell.start(Job(), "/usr/bin/x", ["x", 'a"); os.exit() --', "$(id)"], "/a b")
        sent, = self.link.sent
        self.assertRegex(sent, r'^exec_cmd\("([a-zA-Z0-9]|\\\d{3})*"\)$')
        text = sent[10:-2]
        plain = bytearray()
        while text:
            plain.append(int(text[1:4]) if text[0] == "\\" else ord(text[0]))
            text = text[4 if text[0] == "\\" else 1:]
        self.assertEqual(plain.decode(), "cd '/a b'; exec /usr/bin/x 'a\"); os.exit() --' '$(id)'")

    def test_dialogs_of_the_desktop_are_off_limits(self):
        for app in ("hyprland-dialog", "hyprland-share-picker", "hyprpolkitagent", "org.hyprland.xdg-desktop-portal-hyprland"):
            self.assertEqual(tier(app), "never", app)


class SocketTests(unittest.TestCase):
    def serve(self, answer):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        home = Path(folder.name, "hypr", "sig")
        home.mkdir(parents=True)
        (home / "hyprland.lock").write_text("123\nwayland-7\n")
        server = socket.socket(socket.AF_UNIX)
        self.addCleanup(server.close)
        server.bind(str(home / ".socket.sock"))
        server.listen()
        self.asked = []

        def run():
            while True:
                try:
                    connection, _ = server.accept()
                except OSError:
                    return
                with connection:
                    self.asked.append(connection.recv(4096).decode())
                    connection.sendall(answer)

        threading.Thread(target=run, daemon=True).start()
        environment = patch.dict(os.environ, {"XDG_RUNTIME_DIR": folder.name, "HYPRLAND_INSTANCE_SIGNATURE": "sig"})
        environment.start()
        self.addCleanup(environment.stop)
        return folder.name

    def test_several_answers_come_from_one_request(self):
        runtime = self.serve(b'\n{\n "x": 1\n}\n\n\n\n[{"title": "a;b\n{"}]\n')
        link = Socket()
        self.assertEqual(link.display, f"{runtime}/wayland-7")
        self.assertEqual(link.read(Job(), "cursorpos", "clients"), [{"x": 1}, [{"title": "a;b\n{"}]])
        self.assertEqual(self.asked, ["[[BATCH]]j/cursorpos;j/clients"])

    def test_broken_answers_and_refusals_stop_the_work(self):
        self.serve(b"unknown request")
        with self.assertRaises(Stop):
            Socket().read(Job(), "clients")
        with self.assertRaises(Stop):
            Socket().dispatch(Job(), "focus({})")

    def test_a_session_that_is_gone_does_not_count(self):
        with patch.dict(os.environ, {"XDG_RUNTIME_DIR": "/nowhere", "HYPRLAND_INSTANCE_SIGNATURE": "old"}):
            self.assertIsNone(hyprland.running())
            self.assertEqual(hyprland.read_shortcuts(), set())
        with patch.dict(os.environ):
            os.environ.pop("HYPRLAND_INSTANCE_SIGNATURE", None)
            self.assertIsNone(hyprland.running())

    def test_shortcuts(self):
        link = FakeLink()
        link.data["binds"] = [{"modmask": 5, "key": "K", "keycode": 0}, {"modmask": 0, "key": "", "keycode": 67},
                              {"modmask": 4, "key": "", "keycode": 38}, {"modmask": 0, "key": "", "keycode": 0}]
        with patch("skytux.hyprland.running", return_value=link):
            self.assertEqual(hyprland.read_shortcuts(), {
                (frozenset(("shift", "ctrl")), "k"), (frozenset(), "f1"), (frozenset(("ctrl",)), "a")})


class KeyboardTests(unittest.TestCase):
    def test_letters_of_a_normal_keyboard_and_turkish_need_no_change(self):
        keyboard = Keyboard()
        self.assertFalse(keyboard.learn("Merhaba dünya, şğıİöçĞÜŞ €?!"))
        self.assertEqual(keyboard.find("a"), (30, 0))
        self.assertEqual(keyboard.find("A"), (30, 1))
        self.assertEqual(keyboard.find(" "), (57, 0))
        self.assertGreaterEqual(keyboard.find("ş")[1], 128)

    def test_every_character_of_a_text_gets_a_key_of_its_own(self):
        keyboard = Keyboard()
        text = "".join(map(chr, range(0x4e00, 0x4e00 + 94)))
        self.assertTrue(keyboard.learn(text))
        self.assertEqual(len({keyboard.find(char) for char in text}), 94)
        self.assertFalse(keyboard.learn(text))

    def test_what_a_text_needs_is_not_thrown_out_for_the_rest_of_it(self):
        keyboard = Keyboard()
        text = "ş" + "".join(map(chr, range(0x4e00, 0x4e00 + 90)))
        keyboard.learn(text)
        for char in text:
            keyboard.find(char)

    def test_layout_names_each_character(self):
        keyboard = Keyboard()
        keyboard.learn("Ж😀")
        layout = keyboard.layout()
        self.assertIn("U0416", layout)
        self.assertIn("U1F600", layout)
        self.assertEqual(layout.count("FOUR_LEVEL"), 47)


class FakeWayland:
    def __init__(self, path=None):
        self.sent = []
        self.files = []
        self.names = {}
        self.late = []  # events that arrive with the next answer
        self.callbacks = {}
        self.closed = self.broken = False
        self.last = 10

    def new(self, callback=None):
        self.last += 1
        self.callbacks[self.last] = callback
        return self.last

    def bind(self, interface, version, callback=None, index=0):
        self.names[interface] = self.new(callback)
        if interface == "wl_output":
            self.late.append(lambda: callback(4, uints(5) + b"DP-1\0\0\0\0"))
        return self.names[interface]

    def count(self, interface):
        return 1

    def pump(self):
        pass

    def to(self, interface):
        return [(opcode, payload) for target, opcode, payload in self.sent if target == self.names[interface]]

    def send(self, target, opcode, payload=b"", fd=None):
        if self.broken:
            raise Stop("lost")
        self.sent.append((target, opcode, payload))
        if fd is not None:
            self.files.append((target, opcode, os.pread(fd, 1 << 24, 0)))
        if target == self.names.get("zwlr_layer_shell_v1"):
            self.layer, = struct.unpack_from("=I", payload)
        elif opcode == 6 and hasattr(self, "layer") and self.callbacks.get(self.layer):
            event = self.callbacks.pop(self.layer)
            self.late.append(lambda: event(0, uints(77, 1024, 640)))

    def sync(self):
        if self.broken:
            raise Stop("lost")
        while self.late:
            self.late.pop(0)()

    def close(self):
        self.closed = True


class HandsTests(unittest.TestCase):
    def setUp(self):
        self.link = FakeLink()
        self.link.data["monitors"] = [monitor(x=-100, y=50), monitor(name="DP-2", x=924, y=0, width=1000, scale=1)]
        self.wayland = FakeWayland()
        started = patch("skytux.hyprland.Wayland", return_value=self.wayland)
        started.start()
        self.addCleanup(started.stop)
        self.hands = Hands(self.link, Hyprland(self.link))
        self.hands.connect(Job())
        self.wayland.sent.clear()

    def keys(self):
        return [struct.unpack("=3I", payload)[1:] if opcode == 1 else ("mods", struct.unpack("=4I", payload)[0])
                for target, opcode, payload in self.wayland.sent if target == self.hands._keys and opcode in (1, 2)]

    def test_the_mouse_moves_over_all_monitors_together(self):
        self.assertEqual(self.hands.monitor, Rect(-100, 0, 2024, 800))
        self.hands.move((-100, 0), Job())
        self.hands.move((912, 400), Job())
        moves = [struct.unpack("=5I", payload)[1:] for _, opcode, payload in self.wayland.sent if opcode == 1]
        self.assertEqual(moves, [(0, 0, 202400, 80000), (101200, 40000, 202400, 80000)])

    def test_devices_are_made_for_the_seat(self):
        self.hands.pause()
        self.hands.connect(Job())
        seat = self.wayland.names["wl_seat"]
        self.assertEqual(self.wayland.to("zwlr_virtual_pointer_manager_v1"), [(0, uints(seat, self.hands._mouse))])
        self.assertEqual(self.wayland.to("zwp_virtual_keyboard_manager_v1"), [(0, uints(seat, self.hands._keys))])
        target, opcode, data = self.wayland.files[-1]
        self.assertEqual((target, opcode), (self.hands._keys, 0))
        self.assertTrue(data.startswith(b"xkb_keymap {") and data.endswith(b"\0"))
        self.assertIn((self.hands._keys, 0, uints(1, len(data))), self.wayland.sent)

    def test_buttons_and_wheel(self):
        self.hands.button(273, 1, Job())
        self.hands.axis(0, 2, Job())
        self.hands.axis(1, -1, Job())
        sent = [(opcode, payload) for _, opcode, payload in self.wayland.sent]
        self.assertEqual(sent[0][0], 2)
        self.assertEqual(struct.unpack("=3I", sent[0][1])[1:], (273, 1))
        wheel = [struct.unpack("=2I2i", payload)[1:] for opcode, payload in sent if opcode == 7]
        self.assertEqual(wheel, [(0, 30 * 256, 2), (1, -15 * 256, -1)])
        self.assertEqual([opcode for opcode, _ in sent], [2, 4, 5, 7, 4, 5, 7, 4])

    def test_a_cancelled_call_sends_nothing(self):
        job = Job()
        job.cancelled.set()
        with self.assertRaises(Stop):
            self.hands.button(272, 1, job)
        self.assertEqual(self.wayland.sent, [])

    def test_a_shortcut_holds_its_modifier_and_lets_go(self):
        from gi.repository import Gdk

        for state in (1, 0):
            for name in (("Control_L", "a") if state else ("a", "Control_L")):
                self.hands.key(Gdk.keyval_from_name(name), state, Job() if state else None)
        self.assertEqual(self.keys(), [("mods", 4), (29, 1), ("mods", 4), (30, 1), (30, 0), ("mods", 4), (29, 0), ("mods", 0)])

    def test_a_letter_from_the_upper_levels_leaves_no_modifier_behind(self):
        from gi.repository import Gdk

        code = Gdk.unicode_to_keyval(ord("ş"))
        self.hands.key(code, 1, Job())
        self.hands.key(code, 0, None)
        pressed = self.keys()
        self.assertTrue(pressed[0][1] & 128)
        self.assertEqual(pressed[-1], ("mods", 0))
        self.assertEqual(pressed[1][0], pressed[2][0])

    def test_a_lost_connection_ends_the_session(self):
        self.wayland.broken = True
        with self.assertRaises(Stop):
            self.hands.move((0, 60), Job())
        self.assertFalse(self.hands.usable)
        with self.assertRaises(Stop):
            self.hands.connect(Job())

    def test_pause_gives_the_devices_up(self):
        self.assertTrue(self.hands.pause())
        self.assertTrue(self.wayland.closed)
        self.assertFalse(self.hands.pause())
        self.hands.connect(Job())

    def test_no_picture_is_asked_for_when_nobody_could_answer(self):
        self.hands.pause()
        self.link.data["getoption ecosystem:enforce_permissions"] = {"bool": True}
        with patch("skytux.hyprland.shutil.which", return_value=None), self.assertRaisesRegex(Stop, "guiutils"):
            self.hands.connect(Job())


class ShowTests(unittest.TestCase):
    """Giving a window the focus, with a mouse that Hyprland throws around."""

    def setUp(self):
        self.link = FakeLink()
        self.shell = Hyprland(self.link)
        self.shell.glow = None
        self.follow = True
        test = self

        class Mouse:
            usable, monitor = True, Rect(0, 0, 1024, 640)

            def connect(self, job):
                pass

            def move(self, point, job):
                test.moves.append(point)
                test.place(point)

        self.moves = []
        self.desktop = Desktop(shell=self.shell, portal=Mouse(), camera=SimpleNamespace(rest=lambda: None))
        self.link.data["clients"] = [client("0x1", "a", [0, 0], [500, 600]), client("0x2", "b", [510, 0], [500, 600])]
        self.link.data["activewindow"] = {"address": "0x2"}
        self.link.data["cursorpos"] = {"x": 900, "y": 300}
        self.link.on_dispatch = self.dispatched

    def place(self, point):
        self.link.data["cursorpos"] = {"x": int(point[0]), "y": int(point[1])}
        under = self.shell.look(Job()).at(point)
        if self.follow and under is not None:
            self.link.data["activewindow"] = {"address": under.id}

    def dispatched(self, action):
        if action.startswith("focus({ window"):
            address = action.split("address:")[1].split('"')[0]
            window = next(c for c in self.link.data["clients"] if c["address"] == address)
            self.link.data["monitors"][0]["activeWorkspace"] = {"address": window["workspace"]["address"]}
            self.link.data["activewindow"] = {"address": address}
            self.place([start + size / 2 for start, size in zip(window["at"], window["size"])])

    def focused(self):
        return self.link.data["activewindow"]["address"]

    def test_the_mouse_glides_in_and_nothing_throws_it(self):
        self.desktop.show(Job(), "0x1")
        self.assertEqual(self.focused(), "0x1")
        self.assertGreater(len(self.moves), 5)
        self.assertFalse([action for action in self.link.sent if action.startswith("focus")])

    def test_where_the_focus_does_not_follow_the_mouse(self):
        self.follow = False
        self.desktop.show(Job(), "0x1")
        self.assertEqual(self.focused(), "0x1")

    def test_a_window_above_the_middle_does_not_catch_the_focus(self):
        self.link.data["clients"].append(client("0x3", "c", [150, 200], [200, 200], floating=True))
        self.desktop.show(Job(), "0x1")
        self.assertEqual(self.focused(), "0x1")

    def test_a_window_on_another_workspace(self):
        self.link.data["clients"][0]["workspace"] = {"address": "4", "type": "normal", "id": 4, "name": "4"}
        self.desktop.show(Job(), "0x1")
        self.assertEqual(self.focused(), "0x1")

    def test_a_user_who_moves_the_mouse_stops_it(self):
        self.place = lambda point: self.link.data.update(cursorpos={"x": 5, "y": 600})
        with self.assertRaises(Taken):
            self.desktop.show(Job(), "0x1")

    def test_there_is_no_picture_of_the_whole_monitor(self):
        with self.assertRaisesRegex(Stop, "single windows"):
            self.desktop.picture(Job())


class PictureTests(unittest.TestCase):
    def setUp(self):
        self.link = FakeLink()
        self.link.data["clients"] = [client("0x1", "a", [0, 0], [2, 1])]
        self.link.data["monitors"] = [monitor(scale=1)]
        self.window = Window("0x1", "a", "A", 10, Rect(0, 0, 2, 1), True)

    def test_grim_draws_the_window_by_its_stable_id(self):
        result = SimpleNamespace(returncode=0, stdout=b"P6\n2 1\n255\n\x01\x02\x03\x04\x05\x06")
        with patch("skytux.hyprland.subprocess.run", return_value=result) as run:
            image = Pictures(self.link).picture(Job(), self.window)
        self.assertEqual((image.size, image.getpixel((1, 0))), ((2, 1), (4, 5, 6)))
        self.assertEqual(run.call_args.args[0], ["grim", "-t", "ppm", "-T", "18", "-"])

    def test_a_picture_from_the_middle_of_a_resize_is_not_used(self):
        pictures = [SimpleNamespace(returncode=0, stdout=b"P6\n%d 1\n255\n" % width + bytes(3 * width)) for width in (9, 6, 2)]
        with patch("skytux.hyprland.subprocess.run", side_effect=pictures) as run:
            self.assertEqual(Pictures(self.link).picture(Job(), self.window).size, (2, 1))
        self.assertEqual(run.call_count, 3)

    def test_problems_are_explained(self):
        for problem in (FileNotFoundError(), OSError(), SimpleNamespace(returncode=1, stdout=b""),
                        SimpleNamespace(returncode=0, stdout=b"?")):
            with self.subTest(problem=problem), self.assertRaises(Stop):
                with patch("skytux.hyprland.subprocess.run", side_effect=[problem]):
                    Pictures(self.link).picture(Job(), self.window)
        self.link.data["clients"] = []
        with self.assertRaises(Stop):
            Pictures(self.link).picture(Job(), self.window)


class WiringTests(unittest.TestCase):
    """The parts put together the way the program does it."""

    def setUp(self):
        self.link = FakeLink()
        self.link.data["clients"] = [client("0x1", "a", [100, 50], [400, 300]), client("0x2", "b", [510, 0], [500, 600])]
        self.link.data["activewindow"] = {"address": "0x1"}
        self.link.data["cursorpos"] = {"x": 300, "y": 200}
        self.wayland = FakeWayland()
        for name, value in (("skytux.desktop.running", self.link), ("skytux.hyprland.Wayland", self.wayland),
                            ("skytux.hyprland.Halo.on", None), ("skytux.hyprland.Halo.off", None)):
            change = patch(name, return_value=value)
            change.start()
            self.addCleanup(change.stop)
        bus = patch("skytux.desktop.SessionBus")
        bus.start()
        self.addCleanup(bus.stop)
        cleared = patch("skytux.hyprland.take_keyboard")
        self.cleared = cleared.start()
        self.addCleanup(cleared.stop)
        grim = SimpleNamespace(returncode=0, stdout=b"P6\n500 375\n255\n" + b"\xc8" * 500 * 375 * 3)
        run = patch("skytux.hyprland.subprocess.run", return_value=grim)
        run.start()
        self.addCleanup(run.stop)
        self.desktop = Desktop()
        self.pilot = Pilot(self.desktop, Policy({"a"}, set()))
        move = Hands.move

        def moved(hands, point, job):
            move(hands, point, job)
            self.link.data["cursorpos"] = {"x": int(point[0]), "y": int(point[1])}

        moving = patch.object(Hands, "move", moved)
        moving.start()
        self.addCleanup(moving.stop)

    def picture(self):
        return json.loads(self.pilot.screenshot(Job(), "a")[0]["text"])

    def test_hyprland_is_chosen(self):
        self.assertIsInstance(self.desktop._shell, Hyprland)
        self.assertIsInstance(self.desktop._portal, Hands)
        self.assertIsInstance(self.desktop._camera, Pictures)

    def test_a_click_lands_where_the_picture_shows_it(self):
        info = self.picture()
        self.assertEqual((info["width"], info["height"]), (500, 375))
        self.pilot.act(Job(), info["image"], [{"do": "click", "x": 250, "y": 125}])
        self.assertEqual(self.link.data["cursorpos"], {"x": 300, "y": 150})

    def test_only_a_menu_of_its_own_stays_open(self):
        info = self.picture()
        click = [{"do": "click", "x": 250, "y": 125}]
        info = json.loads(self.pilot.act(Job(), info["image"], click)[0]["text"])
        self.assertEqual(self.cleared.call_count, 1)
        info = json.loads(self.pilot.act(Job(), info["image"], click)[0]["text"])
        self.assertEqual(self.cleared.call_count, 1)
        self.link.data["cursorpos"] = {"x": 200, "y": 80}  # the user was here
        info = json.loads(self.pilot.act(Job(), info["image"], click)[0]["text"])
        self.assertEqual(self.cleared.call_count, 2)
        self.pilot.act_unseen(Job(), "a", [{"do": "key", "key": "End"}])
        self.assertEqual(self.cleared.call_count, 3)

    def test_the_mouse_goes_into_the_window_before_anything_is_typed(self):
        info = self.picture()
        self.link.data["cursorpos"] = {"x": 700, "y": 200}
        self.pilot.act(Job(), info["image"], [{"do": "key", "key": "End"}])
        point = self.link.data["cursorpos"]
        self.assertTrue(Rect(100, 50, 400, 300).contains((point["x"], point["y"])))
        self.assertEqual(self.pilot._left, (point["x"], point["y"]))

    def test_typing_stops_when_the_screen_locks(self):
        info = self.picture()
        key, letters = Hands.key, []

        def pressed(hands, keysym, state, job):
            key(hands, keysym, state, job)
            letters.append(state)
            if sum(letters) == 5 and state:
                self.link.data["locked"] = {"locked": True}

        with patch.object(Hands, "key", pressed), self.assertRaises(Stop):
            self.pilot.act(Job(), info["image"], [{"do": "type", "text": "x" * 50}])
        self.assertEqual(letters, [1, 0] * 5)

    def test_text_is_prepared_in_one_go(self):
        info = self.picture()
        self.desktop._missing = lambda text: self.fail("Hyprland types with a keyboard of its own")
        with patch.object(Hands, "prepare", autospec=True, side_effect=Hands.prepare) as prepare:
            self.pilot.act(Job(), info["image"], [{"do": "type", "text": "Жщю"}])
        self.assertEqual(prepare.call_args_list[0].args[1], "Жщю")
        self.assertEqual(len(self.wayland.files), 2)

    def test_open_lets_hyprland_start_it_and_keeps_out_of_a_new_window(self):
        def started(action):
            self.link.data["clients"].append(client("0x3", "new", [0, 0], [300, 300]))

        self.link.on_dispatch = started
        with patch("skytux.apps.find"), patch("skytux.apps.names", return_value=("new",)), \
                patch("skytux.apps.command", return_value=("/bin/new", ["new"], None)):
            result = self.pilot.open(Job(), "new")
        self.assertEqual(result[0]["text"], "Its window is open.")
        self.assertEqual(len(self.link.sent), 1)
        self.assertTrue(self.link.sent[0].startswith("exec_cmd("))
        self.assertEqual(self.link.data["cursorpos"], {"x": 300, "y": 200})

    def test_the_question_comes_to_the_front_without_moving_the_mouse(self):
        self.link.data["clients"].append(client("0x5", "skytux", [0, 0], [300, 300], pid=os.getpid()))
        self.desktop.raise_own(Job())
        self.assertEqual(self.link.sent, ['window.alter_zorder({ mode = "top", window = "address:0x5" })'])

    def test_a_light_inside_another_does_not_put_it_out(self):
        with patch.object(self.desktop._shell, "glow") as glow:
            with self.desktop.glowing(Job()):
                with self.desktop.glowing(Job()):
                    pass
                glow.off.assert_not_called()
            glow.off.assert_called_once()

    def test_the_users_shortcuts_reach_the_rules(self):
        self.link.data["binds"] = [{"modmask": 4, "key": "K", "keycode": 0}]
        with (patch("skytux.hyprland.running", return_value=self.link), patch("skytux.__main__.Server") as server,
              patch("skytux.__main__.sys.stdin"), patch("skytux.__main__.sys.argv", ["skytux"]),
              patch("skytux.__main__.session.join"),
              patch("skytux.__main__.read_shortcuts", return_value=set()),
              patch("skytux.__main__.read_gnome_shortcuts", return_value=set())):
            __main__.main()
        self.assertEqual(server.call_args.args[1].taken_shortcuts, {(frozenset(("ctrl",)), "k")})


class LightTests(unittest.TestCase):
    def setUp(self):
        self.link = FakeLink()
        self.link.data["cursorpos"] = {"x": 200, "y": 100}
        self.wayland = FakeWayland()
        change = patch("skytux.halo.Wayland", return_value=self.wayland)
        change.start()
        self.addCleanup(change.stop)

    def surfaces(self):
        """Each surface with whether it has got the empty input region."""
        made = [struct.unpack("=I", payload)[0] for opcode, payload in self.wayland.to("wl_compositor") if opcode == 0]
        regions = {payload for opcode, payload in self.wayland.to("wl_compositor") if opcode == 1}
        return [any(target == surface and opcode == 5 and payload in regions
                    for target, opcode, payload in self.wayland.sent) for surface in made]

    def test_it_follows_the_mouse_and_goes_out(self):
        light = Halo(self.link)
        light.on(Job())
        thread = light._thread
        until = time.monotonic() + 3
        while light._thread and len([1 for _, opcode, payload in self.wayland.sent if opcode == 1]) < 20 \
                and time.monotonic() < until:
            time.sleep(0.01)
        self.assertIsNotNone(light._thread)
        self.assertIn(uints(200 + 5 - 52, 100 + 8 - 52), [payload for _, _, payload in self.wayland.sent])
        self.assertEqual(self.surfaces(), [True, True])
        light.off(now=True)
        thread.join(2)
        self.assertIsNone(light._thread)
        self.assertTrue(self.wayland.closed)

    def test_a_problem_only_costs_the_light(self):
        self.wayland.broken = True
        light = Halo(self.link)
        light.on(Job())
        thread = light._thread
        if thread:
            thread.join(2)
        self.assertIsNone(light._thread)

    def test_taking_the_keyboard_asks_for_it_and_gives_it_back(self):
        halo.take_keyboard("/x")
        requests = [(opcode, payload) for target, opcode, payload in self.wayland.sent if target == self.wayland.layer]
        self.assertIn((4, uints(1)), requests)
        self.assertEqual(requests[-1], (7, b""))
        self.assertIn((6, uints(77)), requests)
        self.assertTrue(self.wayland.closed)

    def test_the_question_floats_on_hyprland(self):
        import inspect

        self.assertRegex(inspect.getsource(consent.ask), r'"HYPRLAND_INSTANCE_SIGNATURE"\):\n\s+dialog\.set_resizable\(False\)')


class WaylandTests(unittest.TestCase):
    def test_the_compositors_answers_are_read_in_any_pieces(self):
        ours, theirs = socket.socketpair(socket.AF_UNIX)
        self.addCleanup(theirs.close)

        def serve():
            def say(target, opcode, payload):
                for byte in struct.pack("=IHH", target, opcode, 8 + len(payload)) + payload:
                    theirs.sendall(bytes([byte]))

            theirs.recv(4096)
            name = b"wl_seat\0"
            say(2, 0, uints(7, len(name)) + name + uints(9))
            say(3, 0, uints(0))

        thread = threading.Thread(target=serve)
        thread.start()
        fake = SimpleNamespace(settimeout=ours.settimeout, connect=lambda path: None, sendall=ours.sendall,
                               recv=ours.recv, close=ours.close, fileno=ours.fileno)
        with patch("skytux.wayland.socket.socket", return_value=fake):
            wayland = Wayland("/x")
        thread.join()
        self.assertEqual(wayland.count("wl_seat"), 1)
        with self.assertRaisesRegex(Stop, "zwlr_layer_shell_v1"):
            wayland.bind("zwlr_layer_shell_v1", 4)
        theirs.sendall(struct.pack("=IHH", 1, 0, 8))
        with self.assertRaises(Stop):
            wayland.pump()
        wayland.close()

    def test_light_is_orange_in_the_middle_and_clear_at_the_edge(self):
        pictures = _pixels(16)
        self.assertEqual(len(pictures), _STEPS)
        blue, green, red, alpha = pictures[-1][(8 * 16 + 8) * 4:][:4]
        self.assertGreater(alpha, 100)
        self.assertTrue(blue < green < red == alpha)
        self.assertEqual(pictures[-1][:4], bytes(4))
        self.assertLess(pictures[0][(8 * 16 + 8) * 4 + 3], alpha)


if __name__ == "__main__":
    unittest.main()
