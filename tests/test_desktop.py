import json
import math
import os
import queue
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import unittest
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from skytux import apps
from skytux.camera import Camera
from skytux.desktop import Desktop
from skytux.glow import _ENGLISH, _TURKISH, Glow
from skytux.gnome import Gnome, Pill
from skytux.keys import parse
from skytux.kwin import _SCENE, KWin
from skytux.model import Job, Rect, Scene, Stop, Taken, Window
from skytux.policy import _FIELDS
from skytux.portal import Portal


class Variant:
    def __init__(self, signature, value):
        self.signature = signature
        self.value = value

    def unpack(self):
        return self.value


class Context:
    current = threading.local()

    def __init__(self):
        self.events = queue.Queue()

    def push_thread_default(self):
        self.previous = getattr(self.current, "context", None)
        self.current.context = self

    def pop_thread_default(self):
        self.current.context = self.previous

    def iteration(self, block):
        try:
            callback = self.events.get(block)
        except queue.Empty:
            return False
        callback()
        return True


class Loop:
    def __init__(self, context, running):
        self.context = context
        self.running = running

    def run(self):
        self.running = True
        while self.running:
            self.context.iteration(True)

    def quit(self):
        self.running = False


class IdleSource:
    def set_callback(self, callback):
        self.callback = callback

    def attach(self, context):
        context.events.put(self.callback)


class Invocation:
    def __init__(self):
        self.accepted = False

    def return_value(self, value):
        self.accepted = True

    def return_dbus_error(self, _name, _message):
        self.accepted = False


class BusError(Exception):
    pass


class FakeBus:
    def __init__(self):
        self.gio = SimpleNamespace(
            DBusNodeInfo=SimpleNamespace(new_for_xml=lambda _: SimpleNamespace(interfaces=[None])),
            DBusSignalFlags=SimpleNamespace(NONE=0),
            DBusCallFlags=SimpleNamespace(NO_AUTO_START=0),
            DBusError=SimpleNamespace(get_remote_error=str),
        )
        self.glib = SimpleNamespace(
            Error=BusError, Variant=Variant, MainContext=SimpleNamespace(new=Context),
            MainLoop=SimpleNamespace(new=Loop), idle_source_new=IdleSource,
        )
        self.connection = self
        self.calls = []
        self.subscriptions = {}
        self.denied = False
        self.devices = 3
        self.reply = True
        self.checked_replies = []
        self.closed_event = threading.Event()

    def get_unique_name(self):
        return ":1.12"

    def owner(self, service, _job):
        return {"org.kde.KWin": ":1.2", "org.freedesktop.portal.Desktop": ":1.3"}[service]

    def register_object(self, _path, _info, callback, *_):
        self.registered_context = Context.current.context
        self.reply_method = callback
        return 1

    def unregister_object(self, _id):
        self.reply_method = None

    def signal_subscribe(self, sender, interface, member, path, _arg0, _flags, callback):
        self.subscriptions[path] = (sender, interface, member, Context.current.context, callback)
        return path

    def signal_unsubscribe(self, path):
        del self.subscriptions[path]

    def emit(self, path, params, sender=None):
        owner, interface, member, context, callback = self.subscriptions[path]

        def dispatch():
            callback(self, sender or owner, path, interface, member, params, None)
            if member == "Closed":
                self.closed_event.set()

        context.events.put(dispatch)

    def call(self, destination, path, interface, method, signature, args, job=None):
        self.calls.append((destination, path, interface, method, signature, args))
        if job:
            job.check()
        if method == "Get":
            return (["blur"],)
        if method == "loadScript":
            self.script_file, self.script_name = args
            self.script_mode = stat.S_IMODE(os.stat(self.script_file).st_mode)
            self.script = Path(self.script_file).read_text()
            return (7,)
        if method == "run":
            nonce = self.script_name.removeprefix("skytux_").rsplit("_", 1)[0]
            attempts = [
                (":1.91", nonce, "spoof"), (":1.2", "wrong", "spoof"),
            ]
            if self.reply:
                scene = {"windows": [], "active": None, "pointer": [10, 20], "screens": [[0, 0, 9, 9]]}
                attempts.extend([(":1.2", nonce, json.dumps(scene)), (":1.2", nonce, "replay")])

            def respond():
                for sender, token, data in attempts:
                    invocation = Invocation()
                    self.reply_method(self, sender, path, "", "", Variant("(ss)", (token, data)), invocation)
                    self.checked_replies.append(invocation.accepted)

            self.registered_context.events.put(respond)
            return ()
        if method in ("CreateSession", "SelectDevices", "SelectSources", "Start"):
            options = args[-1]
            request = f"/org/freedesktop/portal/desktop/request/1_12/{options['handle_token'].value}"
            if method == "CreateSession":
                token = options["session_handle_token"].value
                self.session_path = f"/org/freedesktop/portal/desktop/session/1_12/{token}"
            result = {
                "CreateSession": {"session_handle": self.session_path},
                "Start": {"devices": self.devices, "streams": [(7, {"position": (-1700, 100), "size": (2048, 1152)})],
                          "restore_token": "new-token"},
            }.get(method, {})
            status = 1 if self.denied and method == "Start" else 0
            self.emit(request, Variant("(ua{sv})", (status, result)))
            return (request,)
        return ()

    def call_with_unix_fd_list_sync(self, owner, path, interface, method, params, *_):
        self.calls.append((owner, path, interface, method, params.signature, params.value))
        return Variant("(h)", (0,)), SimpleNamespace(get=lambda handle: 42 + handle)


class KWinTests(unittest.TestCase):
    def test_reply_requires_owner_nonce_and_one_use(self):
        bus = FakeBus()
        kwin = KWin(bus)
        target = 'id";\nthrow "untrusted"'
        self.assertEqual(kwin._run(Job(), "return target;", target)["pointer"], [10, 20])
        self.assertIn(f"const target = {json.dumps(target)};", bus.script)
        self.assertEqual(bus.checked_replies, [False, False, True, False])
        self.assertEqual(bus.script_mode, 0o600)
        self.assertFalse(Path(bus.script_file).exists())
        self.assertIsNone(bus.reply_method)
        self.assertEqual([call[3] for call in bus.calls], ["loadScript", "run", "unloadScript"])
        self.assertTrue(all(call[0] == ":1.2" for call in bus.calls))
        scene = kwin.look(Job())
        self.assertEqual((scene.pointer, scene.screens, scene.effects), ((10, 20), (Rect(0, 0, 9, 9),), {"blur"}))

    def test_a_script_number_taken_by_another_script_is_not_waited_for(self):
        bus = FakeBus()
        bus.reply = False
        call = bus.call

        def second_runs(owner, path, interface, method, *rest):
            if method == "loadScript":
                bus.reply = "loadScript" in [entry[3] for entry in bus.calls]
            return call(owner, path, interface, method, *rest)

        bus.call = second_runs
        self.assertEqual(KWin(bus).look(Job()).pointer, (10, 20))
        self.assertEqual([entry[3] for entry in bus.calls].count("unloadScript"), 2)

    @unittest.skipUnless(shutil.which("node"), "needs a JavaScript interpreter")
    def test_only_the_light_itself_is_left_out_of_the_windows(self):
        light = {"pid": -1, "excludeFromCapture": True, "caption": "skytux-glow"}
        others = [light | change for change in ({"caption": "skytux-pill"}, {"caption": "skytux-ring"}, {"pid": 0}, {"pid": 9},
                                                {"excludeFromCapture": False}, {"caption": "x"})]
        rule = next(line for line in _SCENE.splitlines() if line.startswith("const light"))
        code = f"{rule} console.log(JSON.stringify({json.dumps([light, *others])}.map(light)))"
        answer = subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True).stdout
        self.assertEqual(json.loads(answer), [True, True, True, False, False, False, False])
        self.assertIn(".filter(w => !light(w) && !note(w))", _SCENE)
        rule = next(line for line in _SCENE.splitlines() if line.startswith("const note"))
        through = {"pid": 7, "caption": "skytux-note-through"}
        pills = [through, through | {"caption": "skytux-note"}, through | {"pid": 8}]
        for target, left_out in ((7, [True, False, False]), (None, [False] * 3)):
            code = f"const target = {json.dumps(target)}; {rule} console.log(JSON.stringify({json.dumps(pills)}.map(w => !!note(w))))"
            answer = subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True).stdout
            self.assertEqual(json.loads(answer), left_out)

    def test_timeout_still_unloads_and_removes_script(self):
        bus = FakeBus()
        bus.reply = False
        with self.assertRaises(Stop):
            KWin(bus).look(Job(0.05))
        self.assertEqual(bus.checked_replies, [False, False])
        self.assertEqual(bus.calls[-1][3], "unloadScript")
        self.assertFalse(Path(bus.script_file).exists())
        self.assertIsNone(bus.reply_method)


class GnomeTests(unittest.TestCase):
    def setUp(self):
        self.scene = {"windows": [{"id": "5", "app": "org.gnome.Nautilus", "title": "Home", "pid": 7,
                                   "frame": [1, 2, 3, 4], "shown": True, "popup": False, "parent": None, "opacity": 1}],
                      "screens": [[0, 0, 9, 9]], "active": "5", "pointer": [3, 4], "effects": ["overview"]}
        self.replies = {"Look": json.dumps(self.scene), "Activate": True, "Type": "done", "Locked": False}
        self.calls = []

        def call(*args):
            self.calls.append(args[:6])
            reply = self.replies[args[3]]
            if isinstance(reply, Exception):
                raise reply
            return (reply,)

        bus = FakeBus()
        bus.call = call
        self.gnome = Gnome(bus)

    def test_the_hidden_desktop_gets_the_users_keyboard_layouts(self):
        values = {"mru-sources": [("xkb", "us")], "xkb-options": ["caps:swapescape", "bad\nline"],
                  "sources": [("xkb", "tr+f"), ("ibus", "anthy"), ("xkb", "us"), ("xkb", "x\n[Other]")]}
        settings = SimpleNamespace(get_value=lambda key: SimpleNamespace(unpack=lambda: values[key]), get_strv=values.get)
        source = SimpleNamespace(lookup=lambda name, all: True)
        self.gnome.bus.gio = SimpleNamespace(SettingsSchemaSource=SimpleNamespace(get_default=lambda: source),
                                             Settings=SimpleNamespace(new=lambda name: settings))
        self.assertEqual(self.gnome.keyboard(), "[Layout]\nUse=true\nLayoutList=us,tr\nVariantList=,f\n"
                                                "ResetOldOptions=true\nOptions=caps:swapescape\n")
        values.update({"mru-sources": [], "sources": [("ibus", "anthy")]})
        self.assertIsNone(self.gnome.keyboard())
        source.lookup = lambda name, all: None  # GNOME's settings are not installed
        self.assertIsNone(self.gnome.keyboard())

    def test_only_hyprland_has_no_background(self):
        with patch("skytux.hidden.Hidden") as made:
            desktop = Desktop(shell=self.gnome, portal=SimpleNamespace(), camera=SimpleNamespace())
            self.assertIs(desktop.hide(print), made.return_value)
            made.assert_called_once_with(desktop, self.gnome, print)
            desktop = Desktop(shell=SimpleNamespace(), portal=SimpleNamespace(), camera=SimpleNamespace())
            with self.assertRaisesRegex(Stop, "only work in the background on KDE Plasma and GNOME"):
                desktop.hide(print)

    def test_scene_comes_from_the_shell_itself(self):
        scene = self.gnome.look(Job())
        self.assertEqual(scene.windows, (Window("5", "org.gnome.Nautilus", "Home", 7, Rect(1, 2, 3, 4), True, opacity=1),))
        self.assertEqual((scene.active, scene.pointer, scene.screens, scene.effects),
                         ("5", (3, 4), (Rect(0, 0, 9, 9),), {"overview"}))
        self.assertEqual(self.calls[0][0], "org.gnome.Shell")
        self.gnome.activate(Job(), "5")
        self.assertEqual(self.calls[-1][3:], ("Activate", "(s)", ("5",)))
        self.assertFalse(self.gnome.locked(Job()))

    def test_the_extension_shows_the_light_while_the_name_is_taken(self):
        self.replies |= {"RequestName": 1, "ReleaseName": 1}
        self.gnome.glow.on(Job())
        self.gnome.glow.off(now=True)
        self.assertEqual([call[3:] for call in self.calls],
                         [("RequestName", "(su)", ("org.skytux.Glow", 0)), ("ReleaseName", "(s)", ("org.skytux.Glow",))])
        self.replies["RequestName"] = OSError()
        self.gnome.glow.on(Job())  # the work goes on without the light

    def test_the_box_is_placed_by_the_extension_and_an_old_one_is_named(self):
        self.replies["Place"] = True
        self.assertTrue(self.gnome.place(Job(), True))
        self.gnome.place(Job(), False)
        self.assertEqual([call[3:] for call in self.calls], [("Place", "(s)", ("focus",)), ("Place", "(s)", ("",))])
        self.replies["Place"] = BusError("org.freedesktop.DBus.Error.UnknownMethod")
        desktop = Desktop(shell=self.gnome, portal=SimpleNamespace(usable=True), camera=SimpleNamespace())
        with patch("skytux.desktop.box.ask") as ask, self.assertRaisesRegex(Stop, "older than SkyTux"):
            desktop.listen(Job(), "", 1, lambda: True, True, lambda: False)
        ask.assert_not_called()

    def pill(self, *heard, last=None):
        """One whose extension answers to Hear with these, and then no more."""
        self.said, answers = [], iter(heard)
        bus, call = self.gnome.bus, self.gnome.bus.call

        def note(*args):
            if args[3] not in ("Say", "Hear"):
                return call(*args)
            said = json.loads(args[5][0])
            if args[3] == "Say":
                self.said.append(said)
                answer = self.replies.get("Say", {"number": 1, "open": False, "texts": []})
            else:
                answer = next(answers, BusError("org.freedesktop.DBus.Error.UnknownMethod"))
            if isinstance(answer, Exception):
                raise answer
            return (json.dumps(answer),)

        bus.call = note
        return Pill(self.gnome, last)

    def test_the_extension_tells_what_the_user_writes_and_each_text_comes_once(self):
        first = {"number": 5, "open": False, "texts": [[4, "one"]]}
        pill = self.pill({"number": 3, "open": True, "texts": []}, first, first,
                         {"number": 2, "open": True, "texts": [[4, "one"], [6, "two"]]})  # late
        end = time.monotonic() + 2
        while pill.alive and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual((pill.take(), pill.open, pill.alive), (["one", "two"], False, False))
        self.assertIn("hint", self.said[0]["words"])
        after = self.pill(last=pill)
        self.assertEqual(self.said[0]["got"], 6)  # so the extension forgets what has arrived
        self.assertFalse(after.old)

    def test_what_the_user_has_just_opened_is_known_when_clicks_go_through(self):
        block = threading.Event()
        self.addCleanup(block.set)
        with patch.object(Pill, "_listen", lambda _: block.wait(5)):
            pill = self.pill()
            self.replies["Say"] = {"number": 2, "open": True, "texts": []}
            pill.through(True)
            self.assertTrue(pill.open)
            self.assertEqual(self.said[-1]["through"], True)
            pill.close()
            self.assertEqual((pill.alive, self.said[-1]["gone"]), (False, True))

    def test_an_old_extension_goes_on_without_the_pill(self):
        desktop = Desktop(shell=self.gnome, portal=SimpleNamespace(usable=True), camera=SimpleNamespace())
        self.replies["Say"] = BusError("org.freedesktop.DBus.Error.UnknownMethod")
        self.assertTrue(self.pill().old)
        self.assertIsNone(desktop.note(None))
        self.assertIsNone(self.gnome.glow.note)
        self.replies["Say"] = BusError("org.freedesktop.DBus.Error.NoReply")  # only slow
        with patch.object(Pill, "_listen", lambda _: None):
            pill = desktop.note(None)
            pill.through(False)
        self.assertEqual((pill.old, self.said[-1]["through"]), (False, False))

    def test_text_goes_to_the_field_or_falls_back_to_keys(self):
        keys, seen, moves = [], [], []
        portal = SimpleNamespace(usable=True, connect=lambda job: None, key=lambda code, state, job: keys.append(state),
                                 move_by=lambda distance, job: moves.append(distance))
        desktop = Desktop(shell=self.gnome, portal=portal, camera=SimpleNamespace(rest=lambda: None))
        desktop.type(Job(), "şğ", lambda scene, phase: seen.append(phase))
        self.assertEqual((self.calls[-2][3:], keys, seen), (("Type", "(ss)", ("şğ", "5")), [1, 0], ["before", "during"]))
        self.assertEqual(moves, [(1, 0), (-1, 0)])
        keys.clear()  # the first key only wakes GNOME's keyboard
        self.replies["Type"] = "keys"
        desktop.type(Job(), "ab", lambda *_: None)
        self.assertEqual(keys, [1, 0, 1, 0])

        def moved(*_):
            raise Stop("moved")

        self.calls.clear()
        with self.assertRaisesRegex(Stop, "moved"):
            desktop.type(Job(), "ab", moved)
        self.assertNotIn("Type", [call[3] for call in self.calls])
        keys.clear()
        self.replies["Type"] = "moved"
        with self.assertRaisesRegex(Stop, "moved to another window"):
            desktop.type(Job(), "ab", lambda *_: None)
        self.assertEqual(keys, [])

    def test_window_is_checked_after_the_focus_had_time_to_move(self):
        portal = SimpleNamespace(usable=True, connect=lambda job: None, key=lambda *_: None, move_by=lambda *_: None)
        desktop = Desktop(shell=self.gnome, portal=portal, camera=SimpleNamespace(rest=lambda: None))
        desktop.connect(Job())
        times = []
        start = time.monotonic()
        desktop.type(Job(), "ab", lambda scene, phase: times.append(time.monotonic() - start))
        self.assertGreaterEqual(times[0], 0.1)

    def test_missing_extension_closed_window_and_bad_answer(self):
        self.replies["Look"] = BusError("org.freedesktop.DBus.Error.UnknownMethod")
        with self.assertRaisesRegex(Stop, "extension is not running"):
            self.gnome.look(Job())
        self.replies.update(Look="{", Activate=False, Locked=BusError("org.freedesktop.DBus.Error.NoReply"))
        for action in (lambda: self.gnome.look(Job()), lambda: self.gnome.activate(Job(), "5"),
                       lambda: self.gnome.locked(Job())):
            with self.assertRaises(Stop):
                action()


class AppTests(unittest.TestCase):
    def info(self, program, **changes):
        values = {"id": f"{program}.desktop", "startup_wm_class": None, "executable": f"/usr/bin/{program}", "name": program.title(),
                  "display_name": program.title(), "commandline": f"{program} --new %U", "string": "", "filename": None} | changes
        return SimpleNamespace(should_show=lambda: True, get_boolean=lambda key: values.get(key, False),
                               **{f"get_{key}": (lambda *_, value=value: value) for key, value in values.items()})

    def find(self, name, *infos):
        from gi.repository import Gio

        with patch.object(Gio.AppInfo, "get_all", return_value=list(infos)):
            return apps.find(name)

    def test_find(self):
        writer, viewer = self.info("writer"), self.info("viewer")
        self.assertIs(self.find("Writer", writer, viewer), writer)
        self.assertIs(self.find("view", writer, viewer), viewer)
        self.assertIs(self.find("writer", writer, self.info("writer-pro")), writer)
        for name, message in (("er", "Several.*viewer, writer"), ("other", "No installed"), (" ", "Which")):
            with self.assertRaisesRegex(Stop, message):
                self.find(name, writer, viewer)
        steam, game = self.info("steam"), self.info("Half-Life", executable="/usr/bin/steam")
        self.assertIs(self.find("steam", game, steam), steam)
        fox, flat = self.info("firefox"), self.info("org.mozilla.firefox", name="Firefox", display_name="Firefox")
        with self.assertRaisesRegex(Stop, "names: firefox, org.mozilla.firefox"):
            self.find("fire", fox, flat)
        self.assertIs(self.find("firefox", fox, flat), fox)
        self.assertIs(self.find("org.mozilla.firefox.desktop", fox, flat), flat)
        for blocked in (self.info("keepassxc"), self.info("x", startup_wm_class="claude")):
            with self.assertRaisesRegex(Stop, "off limits"):
                self.find(blocked.get_name(), blocked)

    def test_start_runs_the_program_as_its_own_unit(self):
        from gi.repository import GLib

        calls = []
        bus = SimpleNamespace(glib=GLib, call=lambda *args: calls.append(args))
        apps.start(bus, Job(), self.info("app", commandline="env A=1 app --rate 100%% %U"))
        self.assertEqual(calls[0][3], "StartTransientUnit")
        name, mode, properties, _ = calls[0][5]
        GLib.Variant(calls[0][4], calls[0][5])
        (_, line, _), = dict(properties)["ExecStart"].unpack()
        self.assertEqual(line, ["env", "A=1", "app", "--rate", "100%"])
        self.assertEqual(dict(properties)["ExitType"].unpack(), "cgroup")
        self.assertNotIn("WorkingDirectory", dict(properties))
        calls.clear()
        apps.start(bus, Job(), self.info("app", commandline="env --file=%f -t %c 'a$b' %%c %i", string="/some/where"))
        properties = dict(calls[0][5][2])
        (_, line, _), = properties["ExecStart"].unpack()
        self.assertEqual(line, ["env", "--file=", "-t", "App", "a$$b", "%c"])
        self.assertEqual(properties["WorkingDirectory"].unpack(), "-/some/where")
        for bad in (self.info("app", Terminal=True), self.info("app", commandline="/missing/program")):
            with self.assertRaises(Stop):
                apps.start(bus, Job(), bad)
        self.assertEqual(len(calls), 1)

        def missing(*_):
            raise BusError("org.freedesktop.DBus.Error.ServiceUnknown")

        bus = SimpleNamespace(glib=SimpleNamespace(Error=BusError, Variant=GLib.Variant, shell_parse_argv=GLib.shell_parse_argv,
                                                   find_program_in_path=GLib.find_program_in_path),
                              gio=FakeBus().gio, call=missing)
        with self.assertRaisesRegex(Stop, "needs a systemd user session"):
            apps.start(bus, Job(), self.info("app", commandline="env"))


class PortalTests(unittest.TestCase):
    def setUp(self):
        state = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"XDG_STATE_HOME": state, "SKYTUX_REMEMBER": "0"}))
        self.token = Path(state, "skytux", "portal-token")
        self.bus = FakeBus()
        self.portal = Portal(self.bus)
        self.addCleanup(self.portal.close)

    def options(self, method):
        return next(call[-1][-1] for call in self.bus.calls if call[3] == method)

    def close_signal(self, sender=None):
        self.bus.closed_event.clear()
        self.bus.emit(self.bus.session_path, Variant("(a{sv})", ({},)), sender)
        self.assertTrue(self.bus.closed_event.wait(0.5))

    def test_opt_out_of_persistence_and_logical_stream_offsets(self):
        self.portal.connect(Job())
        self.assertEqual(self.options("SelectDevices")["persist_mode"].value, 0)
        self.assertNotIn("restore_token", self.options("SelectDevices"))
        self.assertFalse(self.token.parent.exists())
        self.assertEqual(self.portal.monitor, Rect(-1700, 100, 2048, 1152))
        physical = (2560, 1440)
        self.assertEqual(physical[0] / self.portal.monitor.width, 1.25)
        self.portal.move((-1675, 130), Job())
        self.assertEqual(self.bus.calls[-1][-2:], ("(oa{sv}udd)", (self.bus.session_path, {}, 7, 25.0, 30.0)))
        self.assertEqual(self.portal.pipewire_fd(Job()), 42)

    def test_remember_secure_token_and_delete_on_closed(self):
        del os.environ["SKYTUX_REMEMBER"]
        self.token.parent.mkdir(mode=0o700)
        self.token.write_text("old-token")
        self.token.chmod(0o600)
        self.portal.connect(Job())
        self.assertEqual(self.options("SelectDevices")["persist_mode"].value, 2)
        self.assertEqual(self.options("SelectDevices")["restore_token"].value, "old-token")
        self.assertEqual(self.token.read_text(), "new-token")
        self.assertEqual(stat.S_IMODE(self.token.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.token.stat().st_mode), 0o600)
        self.close_signal(":1.99")
        self.assertTrue(self.portal.usable)
        self.assertTrue(self.token.exists())
        self.close_signal()
        self.assertFalse(self.token.exists())
        self.assertFalse(self.portal.usable)
        before = len(self.bus.calls)
        for event in (
            lambda: self.portal.connect(Job()), lambda: self.portal.pipewire_fd(Job()),
            lambda: self.portal.move((0, 0), Job()), lambda: self.portal.button(272, 1, Job()),
            lambda: self.portal.axis(0, 10, Job()), lambda: self.portal.key(65, 1, Job()),
        ):
            with self.assertRaises(Stop):
                event()
        self.assertEqual(len(self.bus.calls), before)

    def test_pause_closes_the_session_only_if_it_comes_back_without_a_question(self):
        self.portal.connect(Job())
        self.assertFalse(self.portal.pause())  # SKYTUX_REMEMBER=0
        del os.environ["SKYTUX_REMEMBER"]
        self.assertFalse(self.portal.pause())  # no stored answer
        self.assertIsNotNone(self.portal.session)
        self.portal.close()
        self.portal = Portal(self.bus)
        self.portal.connect(Job())
        self.assertTrue(self.portal.pause())
        self.assertEqual(self.bus.calls[-1][3], "Close")
        self.assertIsNone(self.portal.session)
        self.assertFalse(self.portal.pause())
        self.assertTrue(self.token.exists())
        self.bus.calls.clear()
        self.portal.connect(Job())
        self.assertEqual(self.options("SelectDevices")["restore_token"].value, "new-token")
        self.assertIsNotNone(self.portal.session)

    def test_token_symlink_is_replaced_without_following(self):
        del os.environ["SKYTUX_REMEMBER"]
        self.token.parent.mkdir(mode=0o700)
        outside = self.token.parent.parent / "unchanged"
        outside.write_text("keep")
        self.token.symlink_to(outside)
        self.portal.connect(Job())
        self.assertNotIn("restore_token", self.options("SelectDevices"))
        self.assertFalse(self.token.is_symlink())
        self.assertEqual(self.token.read_text(), "new-token")
        self.assertEqual(outside.read_text(), "keep")

    def test_session_survives_when_the_answer_cannot_be_stored(self):
        del os.environ["SKYTUX_REMEMBER"]
        self.token.parent.mkdir(mode=0o755)
        self.token.parent.chmod(0o755)
        self.portal.connect(Job())
        self.assertTrue(self.portal.usable)
        self.assertFalse(self.token.exists())

    def test_answer_is_stored_below_a_linked_home(self):
        del os.environ["SKYTUX_REMEMBER"]
        link = Path(self.enterContext(tempfile.TemporaryDirectory()), "home")
        link.symlink_to(os.environ["XDG_STATE_HOME"])
        os.environ["XDG_STATE_HOME"] = str(link)
        self.portal.connect(Job())
        self.assertEqual(self.token.read_text(), "new-token")

    def test_keys_come_up_after_a_failed_call(self):
        self.portal.connect(Job())
        keys = []

        def call(destination, path, interface, method, signature, args, job=None):
            if method == "NotifyKeyboardKeysym":
                keys.append(args[-2:])
                if len(keys) == 2:
                    raise BusError("NoReply")
            return ()

        desktop = Desktop(shell=SimpleNamespace(look=lambda job: Scene((), None, (0, 0)), locked=lambda job: False),
                          portal=self.portal, camera=SimpleNamespace(rest=lambda: None))
        with patch.object(self.bus, "call", side_effect=call):
            with self.assertRaisesRegex(Stop, "was lost"):
                desktop.press(Job(), "ctrl+a", lambda *_: None)
        self.assertEqual([state for _, state in keys], [1, 1, 0, 0])
        self.assertEqual([code for code, _ in keys], [keys[0][0], keys[1][0], keys[1][0], keys[0][0]])

    def test_lost_portal_service_makes_the_session_unusable(self):
        self.portal.connect(Job())
        with patch.object(self.bus, "call", side_effect=BusError("ServiceUnknown")):
            with self.assertRaisesRegex(Stop, "was lost"):
                self.portal.move((-1675, 130), Job())
        self.assertFalse(self.portal.usable)

    def test_screen_without_input_is_not_accepted(self):
        del os.environ["SKYTUX_REMEMBER"]
        self.bus.devices = 0
        with self.assertRaisesRegex(Stop, "allow remote interaction"):
            self.portal.connect(Job())
        self.assertFalse(self.token.exists())
        self.assertEqual(self.bus.calls[-1][3], "Close")

    def test_denial_closes_candidate_session(self):
        self.bus.denied = True
        with self.assertRaisesRegex(Stop, "declined or cancelled"):
            self.portal.connect(Job())
        self.assertIsNone(self.portal.session)
        self.assertEqual(self.bus.calls[-1][3], "Close")
        self.assertFalse(self.bus.subscriptions)
        self.assertTrue(self.portal.usable)


class GlowTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.script = 7
        self.error = None

        def call(destination, path, interface, method, signature, args, job=None):
            self.calls.append((method, *args[1:]) if method == "loadDeclarativeScript" else (method, *args))
            if self.error:
                raise self.error
            return (self.script if method == "loadDeclarativeScript" else 1,)

        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        for change in (patch.dict(os.environ, XDG_RUNTIME_DIR=self.folder.name), patch("skytux.glow._LINGER", 0.05),
                       patch.object(Glow, "_serve"), patch("skytux.glow.apps.label", str.upper)):
            change.start()
            self.addCleanup(change.stop)
        self.glow = Glow(SimpleNamespace(glib=SimpleNamespace(Error=OSError), call=call))

    def test_the_light_goes_out_a_moment_after_the_last_action(self):
        self.glow.on(Job())
        self.assertEqual(self.calls, [("RequestName", "org.skytux.Glow", 0), ("loadDeclarativeScript", "skytux-glow"),
                                      ("run",)])
        self.script = -1  # still on
        self.glow.off()
        self.glow.on(Job())
        time.sleep(0.15)
        self.assertNotIn("ReleaseName", [call[0] for call in self.calls])
        self.assertEqual([call[0] for call in self.calls].count("run"), 1)
        self.glow.off()
        time.sleep(0.15)
        self.assertEqual(self.calls[-1], ("ReleaseName", "org.skytux.Glow"))

    def failed_run(self):
        """The calls made when KWin loads the light but does not start it."""
        call = self.glow._bus.call

        def fail(*args):
            if args[3] == "run":
                raise OSError("x")
            return call(*args)

        self.error = None
        self.calls.clear()
        with patch.object(self.glow._bus, "call", fail):
            self.glow.on(Job())
        return self.calls

    def test_the_light_goes_out_at_once_when_asked(self):
        self.glow.off(now=True)
        self.assertEqual(self.calls, [("ReleaseName", "org.skytux.Glow")])

    def test_a_failing_light_does_not_stop_the_work(self):
        for self.error in (OSError("x"), Stop("x")):
            self.glow.on(Job())
            self.glow.off(now=True)
        self.assertIn(("unloadScript", "skytux-glow"), self.failed_run())
        self.error = None
        with patch.dict(os.environ):
            del os.environ["XDG_RUNTIME_DIR"]
            self.glow.on(Job())


    def test_the_pill_tells_the_application_and_the_kind_of_step(self):
        with patch.dict(os.environ, LC_ALL="tr_TR.UTF-8"):
            glow = Glow(self.glow._bus)
        glow.tell("look", "brave")
        self.assertEqual(glow._state, ("BRAVE", "Bakıyor", True))
        glow.tell("type")
        self.assertEqual(glow._state, ("BRAVE", "Yazıyor", True))
        glow.off(now=True)
        self.assertEqual(glow._state[1], "Bakıyor")
        glow.tell("look", "", mouse=False)
        self.assertEqual(glow._state, ("Ekran", "Bakıyor", False))

    def test_a_note_says_it_better_than_the_kind_of_step(self):
        self.glow.tell("look", "brave", note="filling in\nthe search box" + "x" * 60)
        self.glow.tell("type")
        self.assertTrue(self.glow._state[1].startswith("filling in the search box"))
        self.assertEqual(len(self.glow._state[1]), 63)
        self.glow.off(now=True)
        self.assertIn(self.glow._state[1], (_ENGLISH["look"], _TURKISH["look"]))
        self.glow.tell("look", "kwrite")
        self.assertNotIn("search", self.glow._state[1])

    def test_every_press_gets_its_own_ring(self):
        for _ in range(2):
            self.glow.tell("click", point=(10.4, 20.6))
        self.glow.tell("type")
        self.assertEqual(self.glow._ring, (2, 10, 21))

    def test_every_step_has_words_in_both_languages(self):
        self.assertEqual(_ENGLISH.keys(), _TURKISH.keys())
        self.assertLessEqual(set(_FIELDS), _ENGLISH.keys())


class FakeDesktopBackend:
    wheel = 10
    relative = False
    warps = False
    glow = None

    def __init__(self):
        self.usable = True
        self.monitor = Rect(-1700, 100, 2048, 1152)
        self.pointer = (15, 150)
        self.events = []
        self.screens = (self.monitor,)
        self.after_event = lambda event: None

    def look(self, job):
        job.check()
        return Scene((), None, self.pointer, self.screens)

    def connect(self, job):
        job.check()

    def move(self, point, job):
        self.pointer = point
        self.record("move", point)

    def move_by(self, distance, job):
        self.pointer = tuple(a + b for a, b in zip(self.pointer, distance))
        self.record("move_by", distance)

    def button(self, button, state, job):
        self.record("button", button, state)

    def axis(self, axis, steps, job):
        self.record("axis", axis, steps)

    def key(self, code, state, job):
        self.record("key", code, state)

    def record(self, *event):
        self.events.append(event)
        self.after_event(event)


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.backend = FakeDesktopBackend()
        self.desktop = Desktop(shell=self.backend, portal=self.backend)
        self.desktop._gdk = lambda: SimpleNamespace(keyval_from_name=lambda name: name, unicode_to_keyval=chr)
        self.desktop._missing = lambda text: ""
        self.start = (20, 160)
        self.end = (260, 400)
        self.guards = []

    def guard(self, scene, phase):
        self.guards.append((scene.pointer, phase))

    def move_user(self):
        self.backend.pointer = (300, 500)

    def test_mouse_moved_after_motion_prevents_click(self):
        self.backend.after_event = lambda event: self.move_user() if event[0] == "move" else None
        with self.assertRaisesRegex(Stop, "The user moved the mouse."):
            self.desktop.click(Job(), self.start, "left", 1, self.guard)
        self.assertEqual(self.backend.events, [("move", self.start)])

    def test_mouse_moved_after_first_click_prevents_second_press(self):
        self.backend.after_event = lambda event: self.move_user() if event == ("button", 272, 0) else None
        with self.assertRaisesRegex(Stop, "The user moved the mouse."):
            self.desktop.click(Job(), self.start, "left", 2, self.guard)
        self.assertEqual(self.backend.events, [("move", self.start), ("button", 272, 1), ("button", 272, 0)])

    def test_the_mouse_is_lit_while_it_works_and_goes_dark_at_once_when_the_user_takes_it(self):
        seen = []
        self.backend.glow = SimpleNamespace(on=lambda job: seen.append("on"), off=lambda now=False: seen.append(now))
        with self.desktop.glowing(Job()):
            self.assertEqual(seen, ["on"])
        for error in (Stop("x"), Taken("x")):
            with self.assertRaises(type(error)), self.desktop.glowing(Job()):
                raise error
        self.assertEqual(seen, ["on", False, "on", False, "on", True])
        self.backend.close = lambda: None
        self.desktop.close()
        self.assertEqual(seen[-2:], [True, True])

    def test_work_without_the_mouse_is_told_too_but_not_on_every_desktop(self):
        seen = []
        glow = SimpleNamespace(on=lambda job: seen.append("on"), off=lambda now=False: seen.append(now))
        self.backend.glow = glow
        with self.desktop.telling(Job(), "look", "brave"):
            self.desktop.tell("click")
        self.assertEqual(seen, [])
        glow.tell = lambda *what: seen.append(what)
        with self.assertRaises(Stop), self.desktop.telling(Job(), "ask", "brave", brief=True):
            raise Stop("x")
        self.assertEqual(seen, [("ask", "brave", False), "on", True])

    def test_the_box_needs_a_desktop_that_can_place_it(self):
        with self.assertRaisesRegex(Stop, "KDE Plasma"):
            self.desktop.listen(Job(), "", 1, lambda: True, True, lambda: False)

    def test_the_box_replaces_the_pill_and_goes_to_its_place(self):
        seen = []
        self.backend.locked = lambda job: False
        self.backend.glow = SimpleNamespace(off=lambda now=False: seen.append(now))
        self.backend.place = lambda job, focus: seen.append(focus) or True

        def ask(job, say, seconds, place, waiting, busy):
            seen.append(place())
            return say

        with patch("skytux.desktop.box.ask", ask):
            self.assertEqual(self.desktop.listen(Job(), "Done.", 1, lambda: True, False, lambda: False), "Done.")
        self.assertEqual(seen, [False, True, False, True])

    def test_a_paused_desktop_takes_the_monitor_layout_again(self):
        self.backend.pause = lambda: True
        self.desktop._camera = SimpleNamespace(rest=lambda: None)
        self.desktop.connect(Job())
        self.desktop.pause()
        self.backend.screens = (Rect(0, 0, 800, 600),)
        self.desktop.connect(Job())
        self.desktop.look(Job())
        self.assertTrue(self.desktop.usable)

    def test_mouse_travels_to_a_distant_point(self):
        start = time.monotonic()
        self.desktop.click(Job(), (-1500, 900), "left", 1, self.guard)
        self.assertLess(time.monotonic() - start, 0.6)
        moves = [event[1] for event in self.backend.events if event[0] == "move"]
        self.assertGreater(len(moves), 10)
        self.assertEqual(moves[-1], (-1500, 900))
        self.assertTrue(all(b[0] <= a[0] and b[1] >= a[1] for a, b in zip(moves, moves[1:])))

    def test_user_can_grab_the_mouse_on_the_way(self):
        def grab(_):
            if len(self.backend.events) == 5:
                self.backend.pointer = (300, 1000)

        self.backend.after_event = grab
        with self.assertRaisesRegex(Stop, "The user moved the mouse."):
            self.desktop.click(Job(), (-1500, 900), "left", 1, self.guard)
        self.assertEqual({event[0] for event in self.backend.events}, {"move"})
        self.assertEqual(len(self.backend.events), 5)

    def test_a_push_that_the_next_step_of_the_way_undoes_still_counts(self):
        look, pushes = self.backend.look, []

        def push(job):
            # Every step puts the mouse back on its way, so it is never far off.
            if 5 <= len(self.backend.events) < 15:
                pushes.append(1)
                self.backend.pointer = (self.backend.pointer[0], self.backend.pointer[1] + 8)
            return look(job)

        self.backend.look = push
        with self.assertRaisesRegex(Taken, "The user moved the mouse."):
            self.desktop.click(Job(), (-1500, 900), "left", 1, self.guard)
        self.assertLess(len(pushes), 6)
        self.assertEqual({event[0] for event in self.backend.events}, {"move"})

    def test_a_desktop_that_answers_late_is_not_the_user(self):
        look, late = self.backend.look, []

        def slow(job):
            if self.backend.events and len(late) < 2:
                late.append(1)
                if len(late) == 1:
                    return Scene((), None, (10, 150), self.backend.screens)  # still the old place
                job.sleep(0.3)
            return look(job)

        self.backend.look = slow
        self.desktop.click(Job(), self.start, "left", 1, self.guard)
        self.assertEqual([event[0] for event in self.backend.events], ["move", "button", "button"])

    def test_connecting_tells_whether_it_was_needed(self):
        self.assertEqual([self.desktop.connect(Job()) for _ in range(2)], [True, False])

    def test_gnome_gets_relative_motion_and_single_wheel_steps(self):
        self.backend.wheel, self.backend.relative = 1, True
        for target in ((-1500, 900), (-1490, 905)):
            self.desktop.scroll(Job(), target, "down", 3, self.guard)
            self.assertLess(math.dist(self.backend.pointer, target), 0.01)
            self.assertEqual(self.backend.events[-1], ("axis", 0, 3))
        self.desktop.drag(Job(), (-1490, 905), (-1000, 500), self.guard)
        self.assertLess(math.dist(self.backend.pointer, (-1000, 500)), 0.01)
        self.assertNotIn("move", {event[0] for event in self.backend.events})

    def test_guard_rejection_before_any_initial_event(self):
        def deny(_scene, _phase):
            raise Stop("Denied.")

        for do in (
            lambda: self.desktop.click(Job(), self.start, "left", 1, deny),
            lambda: self.desktop.drag(Job(), self.start, self.end, deny),
            lambda: self.desktop.scroll(Job(), self.start, "up", 1, deny),
            lambda: self.desktop.type(Job(), "a", deny),
            lambda: self.desktop.press(Job(), "ctrl+a", deny),
        ):
            with self.assertRaisesRegex(Stop, "Denied."):
                do()
        self.assertEqual(self.backend.events, [])

    def test_drag_checks_intermediate_and_end_point_and_releases(self):
        for moved_at in ((80, 220), self.end):
            with self.subTest(point=moved_at):
                self.backend.events.clear()
                self.guards.clear()
                def disturb(event):
                    if event == ("move", moved_at):
                        self.move_user()

                self.backend.after_event = disturb
                with self.assertRaisesRegex(Stop, "The user moved the mouse."):
                    self.desktop.drag(Job(), self.start, self.end, self.guard)
                self.assertEqual(self.backend.events[-2:], [("move", moved_at), ("button", 272, 0)])
                self.assertNotIn(((300, 500), "during"), self.guards)
                self.assertTrue(self.desktop.usable)

    def test_drag_has_24_steps_checked_before_release(self):
        self.desktop.drag(Job(), self.start, self.end, self.guard)
        moves = [event[1] for event in self.backend.events if event[0] == "move"]
        self.assertEqual(len(moves), 25)
        self.assertEqual(moves[0], self.start)
        self.assertEqual(moves[-1], self.end)
        self.assertEqual(self.guards[-1], (self.end, "during"))

    def test_scroll_notches(self):
        self.desktop.scroll(Job(), self.start, "up", 3, self.guard)
        self.assertEqual(self.backend.events, [("move", self.start), ("axis", 0, -30)])
        self.assertEqual([phase for _, phase in self.guards], ["before", "during"])

    @patch("skytux.desktop._RECHECK", 0)
    def test_typing_stops_mid_text_and_releases_held_character(self):
        def guard(scene, phase):
            self.guard(scene, phase)
            if len(self.guards) == 3:
                raise Stop("Focus changed.")

        with self.assertRaisesRegex(Stop, "Focus changed."):
            self.desktop.type(Job(), "aşc", guard)
        self.assertEqual(self.backend.events, [
            ("key", "a", 1), ("key", "a", 0), ("key", "ş", 1), ("key", "ş", 0),
        ])
        self.assertEqual([phase for _, phase in self.guards], ["before", "during", "during"])

    def test_key_that_closes_the_window_is_not_an_error(self):
        def guard(scene, phase):
            if ("key", "w", 1) in self.backend.events:
                raise Stop("The target window closed.")

        self.desktop.press(Job(), "ctrl+w", guard)
        self.assertEqual(self.backend.events[-2:], [("key", "w", 0), ("key", "Control_L", 0)])
        self.assertTrue(self.desktop.usable)

    def test_typing_maps_newline_and_tab(self):
        self.desktop.type(Job(), "\n\t", self.guard)
        self.assertEqual(self.backend.events, [
            ("key", "Return", 1), ("key", "Return", 0), ("key", "Tab", 1), ("key", "Tab", 0),
        ])

    def test_text_with_characters_the_layout_lacks_is_refused_as_a_whole(self):
        keycodes = {"a": [38], "b": [56], "@": [11], "€": [443], "£": [443, 12]}
        keymap = SimpleNamespace(get_entries_for_keyval=lambda key: (
            key in keycodes, [SimpleNamespace(keycode=code) for code in keycodes.get(key, ())]))
        display = SimpleNamespace(sync=lambda: None)
        gdk = SimpleNamespace(keyval_from_name=lambda name: name, unicode_to_keyval=chr,
                              Display=SimpleNamespace(get_default=lambda: display),
                              Keymap=SimpleNamespace(get_for_display=lambda _: keymap))
        self.desktop._gdk = lambda: gdk
        del self.desktop._missing
        with self.assertRaisesRegex(Stop, r"no key for: é€🙂\. Do not"):
            self.desktop.type(Job(), "aéb€é🙂", self.guard)
        self.assertEqual((self.backend.events, self.guards), ([], []))
        self.desktop.type(Job(), "a@£\n\t", self.guard)
        self.assertEqual([event[1] for event in self.backend.events[::2]], ["a", "@", "£", "Return", "Tab"])
        display = None
        self.assertEqual(self.desktop._missing("é"), "")

    def test_keys_released_in_reverse_order_on_cancellation(self):
        job = Job()
        self.backend.after_event = lambda event: job.cancelled.set() if event == ("key", "a", 1) else None
        with self.assertRaisesRegex(Stop, "Cancelled."):
            self.desktop.press(job, "ctrl+shift+a", self.guard)
        self.assertEqual(self.backend.events, [
            ("key", "Control_L", 1), ("key", "Shift_L", 1), ("key", "a", 1),
            ("key", "a", 0), ("key", "Shift_L", 0), ("key", "Control_L", 0),
        ])
        self.assertTrue(self.desktop.usable)

    def test_failed_release_invalidates_desktop(self):
        def fail(event):
            if event[2] == 0:
                raise Stop("Release failed.")

        self.backend.after_event = fail
        with self.assertRaisesRegex(Stop, "Release failed."):
            self.desktop.press(Job(), "a", self.guard)
        self.assertFalse(self.desktop.usable)
        with self.assertRaises(Stop):
            self.desktop.look(Job())

    def test_failed_button_release_invalidates_desktop(self):
        def fail(event):
            if event == ("button", 272, 0):
                raise Stop("Release failed.")

        self.backend.after_event = fail
        with self.assertRaisesRegex(Stop, "Release failed."):
            self.desktop.click(Job(), self.start, "left", 1, self.guard)
        self.assertEqual(self.backend.events.count(("button", 272, 0)), 2)
        self.assertFalse(self.desktop.usable)

    def test_changed_monitor_layout_ends_the_session(self):
        self.desktop.connect(Job())
        self.desktop.look(Job())
        self.backend.screens = (Rect(0, 0, 1706, 960),)
        with self.assertRaisesRegex(Stop, "layout changed"):
            self.desktop.click(Job(), self.start, "left", 1, self.guard)
        self.assertEqual(self.backend.events, [])
        self.assertFalse(self.desktop.usable)

    def test_show_accepts_focus_on_the_windows_own_dialog(self):
        window = Window("w", "app", "", 10, self.backend.monitor, True)
        dialog = Window("d", "chooser", "", 11, self.backend.monitor, True, parent="w")
        with (patch.object(self.backend, "activate", create=True),
              patch.object(self.backend, "look", return_value=Scene((window, dialog), "d", (0, 0)))):
            self.desktop.show(Job(), "w")

    def test_show_waits_for_visible_and_active(self):
        window = Window("w", "app", "", 10, self.backend.monitor, True)
        hidden = Window("w", "app", "", 10, self.backend.monitor, False)
        scenes = iter((
            Scene((hidden,), "w", (0, 0)), Scene((window,), None, (0, 0)), Scene((window,), "w", (0, 0)),
        ))
        with patch.object(self.backend, "activate", create=True) as activate:
            with patch.object(self.backend, "look", side_effect=lambda job: next(scenes)) as look:
                self.desktop.show(Job(), "w")
        self.assertEqual(activate.call_args.args[1], "w")
        self.assertEqual(look.call_count, 3)


class KeyTests(unittest.TestCase):
    def test_named_keysyms_and_punctuation(self):
        self.assertEqual(parse("ctrl+alt+Page_Up"), ("Control_L", "Alt_L", "Page_Up"))
        self.assertEqual(parse("shift+;"), ("Shift_L", "semicolon"))
        self.assertEqual(parse("super+F12"), ("Super_L", "F12"))
        self.assertEqual(parse("\\"), ("backslash",))
        self.assertEqual(parse("Ctrl+A"), ("Control_L", "a"))
        self.assertEqual(parse("pagedown"), ("Page_Down",))

    def test_invalid_keys(self):
        for key in ("", "A", "ctrl", "ctrl++a", "ctrl+ctrl+a", "A+ctrl", "F13", "å", None):
            with self.subTest(key=key), self.assertRaises(Stop):
                parse(key)


class FakeSink:
    def __init__(self, first):
        self.queued = deque([first])
        self.scheduled = None

    def emit(self, signal, timeout):
        if signal != "try-pull-sample":
            raise AssertionError(signal)
        if self.queued:
            return self.queued.popleft()
        seconds = timeout / 1_000_000_000
        if self.scheduled is not None:
            arrival, sample = self.scheduled
            wait = max(0, arrival - time.monotonic())
            if wait <= seconds:
                time.sleep(wait)
                self.scheduled = None
                return sample
        time.sleep(seconds)
        return None


class FakeCamera(Camera):
    def __init__(self):
        super().__init__(None)
        self._gst = SimpleNamespace(SECOND=1_000_000_000, State=SimpleNamespace(NULL="null"))
        self.opens = 0
        self.closed = []

    def _start(self, _job):
        self.opens += 1
        self._pipeline = SimpleNamespace(set_state=self.closed.append)
        self._sink = FakeSink(f"first {self.opens}")

    def _rgb(self, sample):
        return sample


class CameraTests(unittest.TestCase):
    def setUp(self):
        self.camera = FakeCamera()
        self.addCleanup(self.camera.rest)

    def test_static_screen_returns_last_frame_promptly(self):
        self.assertEqual(self.camera.picture(Job()), "first 1")
        start = time.monotonic()
        self.assertEqual(self.camera.picture(Job()), "first 1")
        self.assertLess(time.monotonic() - start, 0.35)

    def test_old_queued_frame_is_drained_before_fresh_wait(self):
        self.camera.picture(Job())
        self.camera._sink.queued.append("old")
        self.camera._sink.scheduled = time.monotonic() + 0.06, "fresh"
        self.assertEqual(self.camera.picture(Job()), "fresh")
        self.camera._sink.queued.append("fallback")
        start = time.monotonic()
        self.assertEqual(self.camera.picture(Job()), "fallback")
        self.assertGreaterEqual(time.monotonic() - start, 0.19)
        start = time.monotonic()
        self.assertEqual(self.camera.picture(Job(), 0.06), "fallback")
        self.assertLess(time.monotonic() - start, 0.15)

    def test_rest_reopens_video(self):
        self.assertEqual(self.camera.picture(Job()), "first 1")
        self.camera.rest()
        self.camera.rest()
        self.assertEqual(self.camera.closed, ["null"])
        self.assertEqual(self.camera.picture(Job()), "first 2")

    def test_rgb_conversion_honors_stride_and_offset(self):
        camera = Camera(None)
        info = SimpleNamespace(width=2, height=2, finfo=SimpleNamespace(name="BGRA"))
        camera._video = SimpleNamespace(
            VideoInfo=SimpleNamespace(new_from_caps=lambda _: info),
            buffer_get_video_meta=lambda _: SimpleNamespace(offset=[2], stride=[12]),
        )
        camera._gst = SimpleNamespace(MapFlags=SimpleNamespace(READ=1))
        raw = bytes([9, 9, 0, 0, 255, 0, 0, 255, 0, 0, 9, 9, 9, 9, 255, 0, 0, 0, 1, 2, 3, 0])
        unmapped = []
        buffer = SimpleNamespace(map=lambda _: (True, SimpleNamespace(data=raw)), unmap=unmapped.append)
        sample = SimpleNamespace(get_buffer=lambda: buffer, get_caps=lambda: None)
        image = camera._rgb(sample)
        self.assertEqual(image.mode, "RGB")
        self.assertEqual(image.size, (2, 2))
        self.assertEqual([image.getpixel(point) for point in ((0, 0), (1, 0), (0, 1), (1, 1))],
                         [(255, 0, 0), (0, 255, 0), (0, 0, 255), (3, 2, 1)])
        self.assertEqual(len(unmapped), 1)
