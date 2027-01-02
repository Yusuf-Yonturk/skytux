import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from skytux import apps, consent, hidden, panel, settings
from skytux.hidden import Hands, Pictures, Session, Shell
from skytux.mcp import Server
from skytux.model import Job, Stop
from skytux.policy import Policy
from tests.test_pilot import OTHER, TARGET, Desktop, rule

KEY = [{"do": "key", "key": "End"}]


class Behind(Desktop):
    """Stands in for the hidden desktop."""

    job = None
    alone = True
    told = True
    done = None
    touched = False

    def wait(self, job):
        while getattr(self, "held", False):
            job.sleep(0.01)

    def close(self, files=None):
        super().close()
        self.done = files
        return files is not None and self.told


class Front(Desktop):
    def __init__(self):
        super().__init__()
        self.behind = []

    def hide(self, stopped):
        self.behind.append(Behind())
        self.behind[-1].opens = (OTHER,)
        self.stop = stopped
        return self.behind[-1]


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"XDG_RUNTIME_DIR": self.enterContext(tempfile.TemporaryDirectory())}))
        self.enterContext(patch.dict(os.environ, {"XDG_CONFIG_HOME": self.enterContext(tempfile.TemporaryDirectory())}))

        def check(path):
            if "missing" in path:
                raise Stop("There is no such file. Give the full path.")

        self.enterContext(patch("skytux.apps.check_file", check))
        self.front = Front()
        self.server = Server(lambda: self.front, rule(), None, None)

    def call(self, name, **arguments):
        params = {"name": name, "arguments": arguments}
        self.assertTrue(self.server._valid_call(params))
        result = self.server._call(params, None)
        return result.get("isError", False), result["content"][0]["text"]

    def test_only_open_starts_it_and_the_users_desktop_is_left_alone(self):
        for name, arguments in (("windows", {}), ("screenshot", {}), ("act", {"window": TARGET.id, "steps": KEY})):
            self.assertIn("no background desktop", self.call(name, background=True, **arguments)[1])
        self.assertEqual(self.front.behind, [])
        with patch("skytux.mcp.session_lock", side_effect=AssertionError):  # other sessions can go on
            self.assertFalse(self.call("open", app="Other", background=True)[0])
            self.assertFalse(self.call("act", window=TARGET.id, steps=KEY, background=True)[0])
            self.assertFalse(self.call("open", app="Other", background=True)[0])
        behind, = self.front.behind
        self.assertIn(("key", "End"), behind.trace)
        self.assertEqual(self.front.trace, [])
        self.call("act", window=TARGET.id, steps=KEY)
        self.assertIn(("key", "End"), self.front.trace)

    def test_the_mouse_of_the_user_does_not_matter_there(self):
        self.server._taken = True
        self.assertTrue(self.call("open", app="Other")[0])
        self.assertFalse(self.call("open", app="Other", background=True)[0])

    def test_finish_closes_it_and_leaves_the_files_to_the_bar(self):
        self.assertIn("no background desktop", self.call("finish")[1])
        self.call("open", app="Other", background=True)
        self.assertTrue(self.call("finish", files=["/a", "/missing"])[0])
        self.assertNotIn("close", self.front.behind[0].trace)
        failed, text = self.call("finish", files=["/a", "/b"])
        self.assertFalse(failed)
        self.assertIn("asks whether to open", text)
        self.assertEqual(self.front.behind[0].done, ["/a", "/b"])
        settings.set_opens(True)
        self.call("open", app="Other", background=True)
        self.assertIn("as they have chosen", self.call("finish", files=["/a"])[1])
        self.call("open", app="Other", background=True)
        self.front.behind[-1].told = False  # its bar has crashed
        self.assertIn("could not tell the user", self.call("finish", files=["/a"])[1])
        self.assertTrue(self.call("windows", background=True)[0])
        for files in ("/a", [1], ["/a"] * 6, ["a\0b"]):
            self.assertFalse(self.server._valid_call({"name": "finish", "arguments": {"files": files}}))
        self.assertFalse(self.server._valid_call({"name": "windows", "arguments": {"background": 1}}))

    def test_the_users_stop_ends_the_running_call_and_holds(self):
        self.call("open", app="Other", background=True)
        behind = self.front.behind[0]

        def stop():
            self.front.stop()
            behind.job.cancelled.set()

        behind.during_hook = stop
        for name, arguments in (("act", {"window": TARGET.id, "steps": KEY}), ("open", {"app": "Other"}), ("windows", {})):
            failed, text = self.call(name, background=True, **arguments)
            self.assertTrue(failed)
            self.assertIn("The user has stopped the background work", text)
        self.assertIn("The user has stopped", self.call("finish")[1])
        self.assertEqual((behind.trace[-1], len(self.front.behind)), ("close", 1))
        self.assertFalse(self.call("windows")[0])  # the user's own desktop is another matter
        self.assertFalse(self.call("open", app="Other", background=True, go_on=True)[0])
        self.assertEqual(len(self.front.behind), 2)

    def test_the_assistant_waits_while_the_user_takes_part(self):
        self.call("open", app="Other", background=True)
        behind = self.front.behind[0]
        image = json.loads(self.call("screenshot", window=TARGET.id, background=True)[1])["image"]

        def hold():
            behind.during_hook = None
            behind.held = behind.touched = True
            behind.job.cancelled.set()
            threading.Timer(0.3, setattr, (behind, "held", False)).start()

        behind.during_hook = hold
        failed, text = self.call("act", image=image, steps=KEY, background=True)
        self.assertTrue(failed)
        self.assertIn("has taken over", text)
        start = time.monotonic()
        failed, text = self.call("act", image=image, steps=KEY, background=True)  # it does not know what has changed
        self.assertGreater(time.monotonic() - start, 0.1)
        self.assertTrue(failed)
        self.assertIn("Take a new screenshot", text)
        self.assertTrue(self.call("act", image=image, steps=KEY, background=True)[0])  # the old one is of no use
        image = json.loads(self.call("screenshot", window=TARGET.id, background=True)[1])["image"]
        self.assertFalse(self.call("act", image=image, steps=KEY, background=True)[0])
        behind.held = behind.touched = True
        threading.Timer(0.3, setattr, (behind, "held", False)).start()
        start = time.monotonic()
        self.assertFalse(self.call("finish")[0])
        self.assertGreater(time.monotonic() - start, 0.2)

    def test_a_desktop_that_has_ended_is_replaced_by_open_only(self):
        self.call("open", app="Other", background=True)
        self.front.behind[0].usable = False
        self.assertIn("no background desktop", self.call("windows", background=True)[1])
        self.assertFalse(self.call("open", app="Other", background=True)[0])
        self.assertEqual(len(self.front.behind), 2)


    def test_a_program_that_moves_the_hidden_mouse_is_not_the_user(self):
        self.call("open", app="Other", background=True)
        behind = self.front.behind[0]
        behind.during_hook = lambda: setattr(behind, "pointer", (65, 5))
        failed, text = self.call("act", window=TARGET.id, steps=KEY, background=True)
        self.assertTrue(failed)
        self.assertIn("The application moved it", text)
        self.assertNotIn("go_on", text)
        self.assertFalse(self.call("windows")[0])
        self.assertFalse(self.server._taken)

    def test_the_hidden_mouse_is_not_where_the_user_points(self):
        self.call("open", app="Other", background=True)
        self.assertNotIn("pointer", self.call("screenshot", window=TARGET.id, background=True)[1])
        self.assertNotIn("pointer", self.call("windows", background=True)[1])
        self.assertIn("pointer", self.call("windows")[1])

    def test_news_about_a_version_comes_there_too(self):
        self.server._update = SimpleNamespace(take=iter(["news"]).__next__)
        params = {"name": "open", "arguments": {"app": "Other", "background": True}}
        self.assertEqual(self.server._call(params, None)["content"][-1]["text"], "news")

    def test_it_does_not_start_from_a_desktop_that_was_lost(self):
        self.call("windows")
        old, self.front.usable = self.front, False
        self.front = Front()
        self.assertFalse(self.call("open", app="Other", background=True)[0])
        self.assertEqual((len(old.behind), len(self.front.behind)), (0, 1))
        self.assertEqual(old.trace[-1], "close")

    def test_a_stop_while_it_starts_is_told_as_such(self):
        def hide(stopped):
            stopped()
            raise RuntimeError("The connection is closed")

        self.front.hide = hide
        failed, text = self.call("open", app="Other", background=True)
        self.assertTrue(failed)
        self.assertIn("The user has stopped", text)

    def test_what_the_user_takes_back_in_the_settings_counts_at_once(self):
        self.server._policy = policy = Policy(("given",), set())
        self.server._saved = consent.load
        consent.remember("One")
        consent.remember("Two")
        self.call("windows")
        self.assertEqual(policy.allowed_apps, {"given", "one", "two"})
        policy.keep("three")  # allowed in the middle of a call
        consent.remember("Three")
        consent.forget("ONE")
        consent.forget("three")
        self.call("windows")
        self.assertEqual(policy.allowed_apps, {"given", "two"})

    def test_the_settings_open_only_once(self):
        window = SimpleNamespace(poll=lambda: None)
        with patch("skytux.settings.show", return_value=window) as show:
            self.assertIn("settings are open", self.call("settings")[1])
            self.assertIn("already open", self.call("settings")[1])
            window.poll = lambda: 0
            self.call("settings")
        self.assertEqual(show.call_count, 2)

    def test_the_question_says_how_to_stop_the_background(self):
        asked = []
        self.enterContext(patch("skytux.consent.load", set))
        with patch("skytux.consent.ask", lambda *args, **options: asked.append(options)):
            for background in (True, False):
                self.server._policy.allowed_apps.clear()
                self.call("open", app="Other", background=True)
                self.server._policy.refused.clear()
                self.call("screenshot", window=TARGET.id, background=background)
        self.assertEqual(asked, [{"behind": True}, {}])


class ProgramTests(unittest.TestCase):
    def info(self, categories="", name="app.desktop", command="/nowhere/app %U"):
        return SimpleNamespace(get_categories=lambda: categories, get_id=lambda: name, get_commandline=lambda: command,
                               get_startup_wm_class=lambda: None, get_executable=lambda: command.split()[0])

    def test_what_would_open_on_the_users_screen_is_refused(self):
        shell = Shell.__new__(Shell)
        windows = []
        shell._front = SimpleNamespace(look=lambda job: SimpleNamespace(windows=windows))
        for info in (self.info("Network;WebBrowser;"), self.info(name="firefox.desktop")):
            with self.assertRaisesRegex(Stop, "Browsers"):
                shell.refuse(Job(), info)
        shell.refuse(Job(), self.info("Office;"))
        windows.append(SimpleNamespace(app="org.example.App"))
        with self.assertRaisesRegex(Stop, "has this application running"):
            shell.refuse(Job(), self.info("Office;"))
        shell.refuse(Job(), self.info("Qt;KDE;Office;"))  # the message bus keeps these apart
        windows.clear()
        program = shutil.copy(shutil.which("sleep"), self.enterContext(tempfile.TemporaryDirectory()))
        process = subprocess.Popen([program, "20"])
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        with self.assertRaisesRegex(Stop, "has this application running"):  # as in the tray, without a window
            shell.refuse(Job(), self.info(command=f"env A=1 {program} %U"))
        with self.assertRaisesRegex(Stop, "Flatpak"):
            shell.refuse(Job(), self.info("KDE;", command="/usr/bin/flatpak run org.x"))

    def test_a_web_page_installed_as_an_application_is_a_browser(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in ("browse", "browse-stable"):
            (folder / name).write_text("#!/bin/sh\n")
            (folder / name).chmod(0o755)
        browser = self.info("Network;WebBrowser;", "some.desktop", str(folder / "browse-stable"))
        page = self.info("", "browse-abc-Default.desktop", f"{folder}/browse --app=https://x")
        shell = Shell.__new__(Shell)
        with patch("gi.repository.Gio.AppInfo.get_all", return_value=[browser, page]):
            with self.assertRaisesRegex(Stop, "web applications"):
                shell.refuse(Job(), page)

    def test_a_program_that_shares_its_interpreter_is_told_apart(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in ("one.py", "two.py"):
            (folder / name).write_text("import time; time.sleep(20)")
        process = subprocess.Popen([sys.executable, str(folder / "one.py")])
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        runs = [hidden._runs(*hidden._program(self.info(command=f"{sys.executable} {folder / name}")))
                for name in ("one.py", "two.py")]
        self.assertEqual(runs, [True, False])

    def test_a_script_leads_to_the_program_it_starts(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        script = folder / "app"
        script.write_text(f"#!/bin/sh\nexec /opt/some/Program\n")
        script.chmod(0o755)
        self.assertFalse(hidden._runs(str(script)))
        real = os.readlink
        with patch("skytux.hidden.os.readlink", lambda path: "/opt/some/Program" if str(path).endswith("/exe") else real(path)):
            self.assertTrue(hidden._runs(str(script)))

    def test_the_file_takes_its_place_in_the_command(self):
        info = SimpleNamespace(get_name=lambda: "App", get_filename=lambda: "/x.desktop")
        path = "/home/x/100% c%f.txt"
        for line, expected in ((["app", "%f"], ["app", path]), (["app", "%U", "-x"], ["app", "file:///home/x/100%25%20c%25f.txt", "-x"]),
                               (["app"], ["app", path])):
            self.assertEqual(apps._expand(line, info, path), expected)
        self.assertEqual(apps._expand(["app", "%U", "%%", "%c"], info), ["app", "%", "App"])

    def test_programs_and_missing_files_are_not_opened(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (folder / "a.desktop").write_text("[Desktop Entry]\nType=Application\nName=a\nExec=true\n")
        (folder / "a.sh").write_text("#!/bin/sh\n")
        shutil.copy("/bin/true", folder / "a.txt.bin")
        for name in ("a.vbs", "a.bat", "a.reg", "a.msi", "a.url", "a.py", "a.docm"):
            (folder / name).write_text("x")
        for path in ("a.desktop", "a.sh", "a.txt.bin", "a.vbs", "a.bat", "a.reg", "a.msi", "a.url", "a.py", "a.docm"):
            with self.subTest(path=path), self.assertRaisesRegex(Stop, "is no document"):
                apps.for_file(str(folder / path))
        for path in (str(folder / "none"), str(folder), "relative.txt"):
            with self.subTest(path=path), self.assertRaisesRegex(Stop, "no such file"):
                apps.for_file(path)


class PanelTests(unittest.TestCase):
    def open(self, code):
        real = subprocess.Popen
        self.stopped = threading.Event()
        with patch("skytux.panel.subprocess.Popen", lambda command, **options: real([sys.executable, "-c", code], **options)):
            bar = panel.Panel(self.stopped.set)
        self.addCleanup(bar.close)
        self.addCleanup(bar._process.stdout.close)
        return bar

    def test_it_hears_what_is_done_and_its_button_stops_the_work(self):
        out = Path(self.enterContext(tempfile.TemporaryDirectory()), "out")
        bar = self.open(f"""print("ready", flush=True)
line = input(); open({str(out)!r}, "w").write(line); print("stop", flush=True); input()""")
        bar.tell("look", "nobody-knows-this", note="reading\nnotes")
        self.assertTrue(self.stopped.wait(5))
        self.assertEqual(out.read_text(), '{"app": "nobody-knows-this", "doing": "reading notes"}')

    def test_it_says_when_the_user_takes_part(self):
        heard = []
        self.addCleanup(setattr, panel.Panel.__init__, "__defaults__", panel.Panel.__init__.__defaults__)
        panel.Panel.__init__.__defaults__ = ("", "", heard.append)
        self.open("print('ready\\nheld\\nfree\\nstop', flush=True); input()")
        self.assertTrue(self.stopped.wait(5))
        self.assertEqual(heard, [True, False])

    def test_closing_it_is_no_stop_but_a_crash_is(self):
        bar = self.open("""print("ready", flush=True)
import sys; sys.stdin.read()""")
        bar.close()
        self.assertFalse(self.stopped.wait(0.2))
        self.open("""print("ready", flush=True)""")
        self.assertTrue(self.stopped.wait(5))

    def test_a_very_quick_stop_counts(self):
        with self.assertRaisesRegex(Stop, "has stopped"):
            self.open("print('stop', flush=True)")
        self.assertTrue(self.stopped.is_set())

    def test_the_bar_takes_over_when_the_work_is_done(self):
        bar = self.open("""import json, sys
print("ready", flush=True)
files = json.loads(sys.stdin.readline())["done"]
print("done", flush=True)
sys.stdin.read()
open(files[0], "w").write("shown")""")
        path = Path(self.enterContext(tempfile.TemporaryDirectory()), "file")
        self.assertTrue(bar.finish([str(path)]))
        bar.close()
        self.assertFalse(path.exists())  # it does not end with the background desktop
        bar._process.stdin.close()
        bar._process.wait(5)
        self.assertEqual(path.read_text(), "shown")
        self.assertFalse(self.stopped.is_set())

    def test_a_stop_at_the_last_moment_opens_nothing(self):
        bar = self.open("import sys; print('ready', flush=True); sys.stdin.readline(); print('stop', flush=True)")
        self.assertFalse(bar.finish(["/a"]))
        self.assertTrue(self.stopped.wait(5))

    def test_without_it_there_is_no_background_work(self):
        with self.assertRaisesRegex(Stop, "could not be opened"):
            self.open("pass")


@unittest.skipUnless(shutil.which("kwin_wayland") and shutil.which("dbus-run-session") and os.environ.get("XDG_RUNTIME_DIR"),
                     "needs KWin")
class RealTests(unittest.TestCase):
    """Starts a hidden desktop. Nothing of this is on the screen."""

    def test_the_bar_asks_and_then_opens_without_asking(self):
        """The real bar, on a hidden desktop."""
        self.enterContext(patch.dict(os.environ, {"XDG_CONFIG_HOME": self.enterContext(tempfile.TemporaryDirectory())}))
        session = Session(Job(20))
        self.addCleanup(session.close)
        shell, hands = Shell(session, None, None), Hands(session)
        hands.connect(Job(5))
        folder, root = session.folder, Path(__file__).resolve().parents[1]
        (folder / "bar.py").write_text(f"""import sys
sys.path.insert(0, {str(root)!r})
from skytux import apps, panel
from skytux.kwin import KWin
panel_locked = iter([True, False, False])
KWin.locked = lambda self, job: open({str(folder / "asked")!r}, "a").write("x") and next(panel_locked)
apps.start = lambda bus, job, info, path: open({str(folder / "opened")!r}, "a").write(path + "\\n")
panel._NEWS = 1
panel.main()""")
        file = str(root / "README.md")

        def until(true):
            end = time.monotonic() + 8
            while not (result := true()):
                self.assertLess(time.monotonic(), end)
                time.sleep(0.03)
            return result

        def bar(number):
            fifo, out = folder / f"in{number}", folder / f"out{number}"
            os.mkfifo(fifo)
            session.run("/bin/sh", ["sh", "-c", f"{sys.executable} -B {folder}/bar.py < {fifo} > {out}"], None)
            pipe = open(fifo, "w", buffering=1)
            self.addCleanup(pipe.close)
            until(lambda: out.exists() and "ready" in out.read_text())
            pipe.write(json.dumps({"done": [file]}) + "\n")
            until(lambda: "done" in out.read_text())
            return pipe

        opened = folder / "opened"
        first = bar(1)
        first.close()  # it no longer needs the server
        window = until(lambda: next((w for w in shell.look(Job(5)).windows if w.frame.height > 100 and w.frame.y < 20), None))
        self.assertFalse(opened.exists())
        time.sleep(0.3)
        for x in (24, window.frame.width - 40):  # not "Ask every time", and then "OK"
            hands.move((window.frame.x + x, window.frame.y + 80), Job(5))
            hands.button(272, 1, Job(5))
            hands.button(272, 0, Job(5))
            time.sleep(0.4)
        until(opened.exists)
        self.assertTrue(settings.opens())
        until(lambda: not shell.look(Job(5)).windows)
        bar(2)
        until(lambda: opened.read_text().count(file) == 2)
        until(lambda: not shell.look(Job(5)).windows)  # and it goes by itself
        self.assertEqual((folder / "asked").read_text(), "xxx")  # but not while nobody could see it
        settings.set_opens(False)
        bar(3)  # asks again, but does not offer the choice again
        window = until(lambda: next((w for w in shell.look(Job(5)).windows if 60 < w.frame.height < 95 and w.frame.y < 20), None))
        time.sleep(0.3)
        hands.move((window.frame.x + window.frame.width - 40, window.frame.y + 55), Job(5))
        hands.button(272, 1, Job(5))
        hands.button(272, 0, Job(5))
        until(lambda: opened.read_text().count(file) == 3)
        self.assertFalse(settings.opens())

    def test_the_user_can_watch_until_the_work_is_done(self):
        """The real bar and the real window, on the hidden desktop that they show."""
        session = Session(Job(20))
        self.addCleanup(session.close)
        shell, hands = Shell(session, None, None), Hands(session)
        hands.connect(Job(5))
        folder, root = session.folder, Path(__file__).resolve().parents[1]
        fifo, out = folder / "in", folder / "out"
        os.mkfifo(fifo)
        session.run("/bin/sh", ["sh", "-c", f"cd {root}; exec {sys.executable} -B -m skytux.panel $DBUS_SESSION_BUS_ADDRESS "
                                f"$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY < {fifo} > {out}"], None)
        pipe = open(fifo, "w", buffering=1)
        self.addCleanup(pipe.close)

        def until(true):
            end = time.monotonic() + 8
            while not (result := true()):
                self.assertLess(time.monotonic(), end)
                time.sleep(0.03)
            return result

        def press(x, y):
            hands.move((x, y), Job(5))
            hands.button(272, 1, Job(5))
            hands.button(272, 0, Job(5))

        def watching():
            return [window for window in shell.look(Job(5)).windows if window.frame.height > 200]

        until(lambda: "ready" in out.read_text())
        bar, = shell.look(Job(5)).windows
        button = bar.frame.x + bar.frame.width - 110, bar.frame.y + bar.frame.height / 2
        press(*button)
        first, = until(watching)
        press(*button)  # brings it to the front, and does not open a second one
        second, = until(lambda: [window for window in watching() if window.pid != first.pid])
        self.assertEqual(len(watching()), 1)
        self.assertNotIn("stop", out.read_text())
        # It shows the mouse of that desktop, which the picture for the assistant does not.
        pictures = Pictures(shell.bus)
        views = []
        for x in (200, 1200):
            hands.move((x, 850), Job(5))
            time.sleep(0.8)
            frame = second.frame
            views.append(pictures.picture(Job(5)).crop((int(frame.x) + 8, int(frame.y) + 60, int(frame.x + frame.width) - 8,
                                                        int(frame.y + frame.height) - 14)).tobytes())
        self.assertNotEqual(*views)
        # The picture moves the window, a double click enlarges it, and the cross is there while the mouse is over it.
        middle = frame.x + frame.width / 2, frame.y + frame.height / 2
        hands.move(middle, Job(5))
        hands.button(272, 1, Job(5))
        for step in range(1, 6):
            hands.move((middle[0] + 10 * step, middle[1] + 8 * step), Job(5))
            time.sleep(0.03)
        hands.button(272, 0, Job(5))
        moved = until(lambda: next((window.frame for window in watching() if window.frame.x > frame.x + 20), None))
        self.assertEqual((moved.width, moved.height), (frame.width, frame.height))
        time.sleep(0.6)  # or the next click would count together with this one
        for _ in range(2):
            press(moved.x + moved.width / 2, moved.y + moved.height / 2)
        until(lambda: watching()[0].frame.width == 1440)
        time.sleep(0.6)
        picture = (900 - 72) * 1.6
        cross = (1440 + picture) / 2 + 6 - 26 - 18
        for x in (cross - 60, cross - 30, cross - 81):
            hands.move((x, 18), Job(5))
            time.sleep(0.15)
        press(cross - 81, 18)  # the switch
        until(lambda: "held" in out.read_text())
        press(cross, 18)
        until(lambda: not watching())
        until(lambda: out.read_text().split() == ["ready", "held", "free"])  # closing it hands the work back
        self.assertNotIn("stop", out.read_text())  # the work goes on
        press(*button)
        until(watching)
        pipe.write(json.dumps({"done": []}) + "\n")
        until(lambda: not watching())

    def test_nothing_is_left_when_the_server_dies_while_it_starts(self):
        code = """
import sys, threading, time
from skytux import hidden
from skytux.model import Job
real = hidden.subprocess.Popen
def start(*args, **options):
    process = real(*args, **options)
    print(process.pid, flush=True)
    return process
hidden.subprocess.Popen = start
hidden.Session(Job(20))
time.sleep(30)"""
        servers = []
        for delay in (0, 0.1, 0.5):
            server = subprocess.Popen([sys.executable, "-B", "-c", code], stdout=subprocess.PIPE, text=True)
            box = int(server.stdout.readline())
            time.sleep(delay)
            server.kill()
            server.wait()
            server.stdout.close()
            servers.append(box)
        until = time.monotonic() + 12
        while (running := [box for box in servers if subprocess.run(["pgrep", "-s", str(box)], capture_output=True).stdout]
               ) and time.monotonic() < until:
            time.sleep(0.2)
        self.assertEqual(running, [])

    def test_the_folder_of_a_dead_server_is_removed_but_no_other(self):
        with tempfile.TemporaryDirectory() as runtime:
            old, new, used = (Path(runtime, f"skytux-hidden-{name}") for name in ("old", "new", "used"))
            for folder in (old, new, used):
                folder.mkdir()
                (folder / "x").write_text("x")
            os.utime(old, (1, 1))
            os.utime(used, (1, 1))
            session = Session.__new__(Session)
            held = Session._hold(used)
            session._sweep(runtime)
            os.close(held)
            self.assertEqual((old.exists(), new.exists(), used.exists()), (False, True, True))

    def test_mouse_keyboard_and_picture(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (home / ".mozilla").mkdir()
        (home / ".mozilla/secret").write_text("x")
        (home / "document").write_text("x")
        self.enterContext(patch.dict(os.environ, {"HOME": str(home), "SOME_TOKEN": "secret"}))
        before = dict(os.environ)
        session = Session(Job(20))
        self.addCleanup(session.close)
        self.assertEqual(dict(os.environ), before)
        seen = session.folder / "seen"
        session.run("/bin/sh", ["sh", "-c", f"""env > {seen}.new; ls -A ~ ~/.mozilla {session.folder.parent} >> {seen}.new
nohup sleep 31415 > /dev/null 2>&1 &
setsid sleep 31416 & mv {seen}.new {seen}; sleep 31417"""], None)
        until = time.monotonic() + 5
        while not seen.exists() and time.monotonic() < until:
            time.sleep(0.02)
        seen = seen.read_text().splitlines()
        for word in ("SOME_TOKEN=", "KWIN_", "secret"):  # neither keys, nor rights, nor the browser's files
            self.assertFalse([line for line in seen if line.startswith(word)], word)
        self.assertIn("document", seen)
        self.assertEqual([line for line in seen if line == "bus" or line.startswith(("skytux", "wayland"))],
                         [session.folder.name])  # the user's desktop is out of reach
        self.assertNotEqual(session.address, os.environ.get("DBUS_SESSION_BUS_ADDRESS"))
        shell = Shell(session, None, None)
        hands = Hands(session)
        hands.connect(Job())
        code = """
import gi, sys
gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk
GLib.set_prgname("hidden-test")
window = Gtk.Window(); window.set_default_size(400, 300); entry = Gtk.Entry(); window.add(entry)
style = Gtk.CssProvider(); style.load_from_data(b"entry { background: #ff7a00; border: none; }")
entry.get_style_context().add_provider(style, 900)
entry.connect("changed", lambda e: open(sys.argv[1], "w").write(e.get_text()))
window.show_all(); Gtk.main()"""
        out = session.folder / "typed"
        session.run(sys.executable, [sys.executable, "-c", code, str(out)], None)
        until = time.monotonic() + 10
        while not (found := [w for w in shell.look(Job()).windows if w.app == "hidden-test"]):
            self.assertLess(time.monotonic(), until)
            time.sleep(0.1)
        frame = found[0].frame
        middle = frame.x + frame.width / 2, frame.y + frame.height / 2
        hands.move(middle, Job())
        self.assertEqual(shell.look(Job()).pointer, middle)
        for state in (1, 0):
            hands.button(272, state, Job())
        for char in "ab":
            for state in (1, 0):
                hands.key(ord(char), state, Job())
        time.sleep(0.3)
        self.assertEqual(out.read_text(), "ab")
        image = Pictures(shell.bus).picture(Job())
        self.assertEqual(image.size, hidden._SIZE)
        red, green, blue = image.getpixel((round(middle[0]) + 100, round(middle[1]) + 60))
        self.assertTrue(red > 230 and 90 < green < 150 and blue < 40, (red, green, blue))
        folder = session.folder
        session.close()
        self.assertFalse(hands.usable)
        self.assertFalse(folder.exists())
        left = subprocess.run(["pgrep", "-f", "sleep 3141[567]"], capture_output=True, text=True).stdout
        self.assertEqual(left, "")
        with self.assertRaisesRegex(Stop, "has ended"):
            hands.connect(Job())



class HiddenTests(unittest.TestCase):
    """The whole hidden desktop, only without the bar, which would be on the user's screen."""

    def setUp(self):
        self.trace = []
        self.front = SimpleNamespace(raise_own=lambda job: self.trace.append("raise"))

        class Bar:
            def __init__(bar, stopped, address, display, hold):
                self.stop, self.hold = stopped, hold

            def close(bar):
                self.trace.append("close")

            def finish(bar, files):
                self.trace.append(files)
                return True

            def off(bar, now=False):
                pass

        self.enterContext(patch("skytux.hidden.Panel", Bar))

    def test_stop_ends_it_in_the_middle_of_a_call_and_leaves_no_connection(self):
        hidden.Hidden(self.front, None, None).close()
        self.trace.clear()
        stopped = threading.Event()
        before = len(os.listdir("/proc/self/fd"))
        desktop = hidden.Hidden(self.front, None, stopped.set)
        desktop.job = Job(20)
        folder = desktop._session.folder
        threading.Timer(0.2, self.stop).start()
        with self.assertRaises(Stop):
            desktop.job.sleep(10)
        self.assertTrue(stopped.wait(1))
        self.assertFalse(desktop.close())
        self.assertFalse(folder.exists() or desktop.usable)
        self.assertEqual(self.trace, ["close"])
        self.assertLessEqual(len(os.listdir("/proc/self/fd")), before)

    def test_a_call_ends_when_the_user_takes_part_and_the_next_one_waits(self):
        desktop = hidden.Hidden(self.front, None, None)
        self.addCleanup(desktop.close)
        desktop.job = Job(20)
        self.hold(True)
        self.assertTrue(desktop.job.cancelled.is_set() and desktop.touched)
        with self.assertRaises(Stop):
            desktop.wait(Job(0.3))
        threading.Timer(0.2, self.hold, (False,)).start()
        desktop.wait(Job(5))
        self.assertTrue(desktop.touched)  # until the assistant has looked

    def test_the_bar_hears_that_the_work_is_done_after_the_programs_have_ended(self):
        desktop = hidden.Hidden(self.front, None, None)
        session = desktop._session
        with patch.object(desktop._panel, "finish", lambda files: not session.running and files == ["/a"]):
            self.assertTrue(desktop.close(["/a"]))
        self.assertEqual(self.trace, [])

    def test_a_failure_while_it_starts_leaves_nothing(self):
        started = []
        real = hidden.Session
        with (patch("skytux.hidden.Session", lambda job, keyboard=None: started.append(real(job)) or started[-1]),
              patch("skytux.hidden.Shell", side_effect=RuntimeError), self.assertRaises(RuntimeError)):
            hidden.Hidden(self.front, None, None)
        self.assertFalse(started[0].running or started[0].folder.exists())
        self.assertEqual(self.trace, ["close"])


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"XDG_CONFIG_HOME": self.enterContext(tempfile.TemporaryDirectory())}))

    def test_files_open_without_a_question_only_once_the_user_wants_that(self):
        self.assertFalse(settings.opens() or settings.offered())
        settings.set_opens(True)
        self.assertTrue(settings.opens() and settings.offered())
        self.assertEqual(settings._file().stat().st_mode & 0o777, 0o600)
        settings.set_opens(False)
        self.assertFalse(settings.opens())


if __name__ == "__main__":
    unittest.main()
