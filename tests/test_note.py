import io
import os
import tempfile
import threading
import unittest
import unittest.mock
from unittest.mock import patch

from skytux.glow import Glow
from skytux.mcp import Server
from skytux.model import Taken
from skytux.note import Note, _others
from tests.test_pilot import Desktop, TARGET, rule


class FakeNote:
    """The user's side of the pill."""

    def __init__(self):
        self.texts, self.log = [], []
        self.open = False
        self.alive = True
        self.arrives = []  # what the user does while the server waits

    def _let(self):
        if self.arrives:
            self.arrives.pop(0)()

    def through(self, on):
        self.log.append(on)

    def expect(self, on, stopped=False):
        pass

    def begin(self):
        pass

    end = begin

    def show(self):
        self.log.append("show")

    @property
    def busy(self):
        return self.open or bool(self.texts)

    def hide(self):
        self.log.append("hide")

    def close(self):
        self.alive = False

    def take(self):
        texts, self.texts = self.texts, []
        return texts

    def wait(self, seconds, going=lambda: True):
        self._let()
        return bool(self.texts or self.open)

    def written(self, seconds, going=lambda: True):
        while self.open and self.arrives:
            self._let()
        return not self.open

    def send(self, text):
        self.texts.append(text)
        self.open = False


class ServerTests(unittest.TestCase):
    def setUp(self):
        runtime = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"XDG_RUNTIME_DIR": runtime}))
        self.desktop, self.note = Desktop(), FakeNote()
        self.desktop.note = lambda last: self.note
        self.server = Server(lambda: self.desktop, rule(), None, None)

    def call(self, name="act", **args):
        if name == "act":
            args = {"window": TARGET.id, "steps": [{"do": "key", "key": "End"}]} | args
        result = self.server._call({"name": name, "arguments": args}, None)
        self.assertNotIn("taken", result)
        return result.get("isError", False), " ".join(part.get("text", "") for part in result["content"])

    def test_clicks_go_through_the_pill_only_during_a_call(self):
        self.assertFalse(self.call()[0])
        self.assertEqual(self.note.log, [True, False])

    def test_a_text_comes_before_the_next_steps(self):
        self.call()
        self.note.send("no, the other one")
        with patch.object(self.server, "_perform") as perform:
            failed, text = self.call()
            perform.assert_not_called()
        self.assertFalse(failed)
        self.assertIn("Nothing was done", text)
        self.assertIn("The user typed in the box: no, the other one", text)
        self.assertFalse(self.call()[0])

    def test_a_picture_comes_with_the_text(self):
        self.call()
        self.note.send("look here")
        failed, text = self.call("screenshot", window=TARGET.id)
        self.assertFalse(failed)
        self.assertIn("look here", text)
        self.assertIn('"image"', text)

    def test_taking_the_mouse_to_write_replaces_go_on(self):
        self.call()
        self.note.arrives = [lambda: setattr(self.note, "open", True), lambda: self.note.send("make it blue")]
        with patch.object(self.server, "_run_tool", side_effect=Taken("The user moved the mouse.")):
            failed, text = self.call()
        self.assertFalse(failed)
        self.assertIn("make it blue", text)
        self.assertNotIn("do nothing until", text)
        self.assertFalse(self.call()[0])  # without go_on

    def test_taking_the_mouse_without_writing_still_stops(self):
        self.call()
        with patch.object(self.server, "_run_tool", side_effect=Taken("The user moved the mouse.")):
            self.assertTrue(self.call()[0])
        self.assertIn("go_on", self.call()[1])

    def test_nothing_is_done_while_the_user_writes(self):
        self.call()
        self.note.open = True
        for name, args in (("act", {}), ("screenshot", {"window": TARGET.id}), ("listen", {})):
            with self.subTest(name=name), patch.object(self.server, "_perform") as perform:
                failed, text = self.call(name, **args)
                perform.assert_not_called()
                self.assertTrue(failed)
                self.assertIn("still writing", text)

    def test_nothing_is_done_if_the_user_begins_to_write_as_the_call_starts(self):
        self.call()
        through = self.note.through
        self.note.through = lambda on: (through(on), setattr(self.note, "open", on))
        with patch.object(self.server, "_use") as use:
            failed, text = self.call()
            use.assert_not_called()
        self.assertTrue(failed)
        self.assertIn("begun to write", text)

    def test_a_cancelled_call_leaves_the_text_to_the_next_one(self):
        self.call()
        self.server._taken = True
        gone = threading.Event()
        gone.set()
        self.note.send("do it in blue")
        for name, args in (("act", {"window": TARGET.id, "steps": []}), ("listen", {"quiet": True})):
            result = self.server._call({"name": name, "arguments": args}, gone)
            self.assertNotIn("blue", str(result))
        self.assertTrue(self.server._taken)
        self.assertIn("do it in blue", self.call()[1])

    def test_the_text_of_a_pill_that_has_ended_still_arrives(self):
        self.call()
        self.note.send("important")
        self.note.alive, last = False, self.note
        self.note = FakeNote()
        self.assertIn("important", self.call("screenshot", window=TARGET.id)[1])
        self.assertEqual(last.texts, [])

    def test_a_new_desktop_gets_the_pill_at_once(self):
        self.call()
        given = []
        self.desktop.note = lambda last: given.append(last) or last
        self.server._pilot = None
        self.call("windows")
        self.assertEqual(given, [self.note])

    def test_quiet_listening_gets_the_text_at_once(self):
        self.note.arrives = [lambda: None, lambda: self.note.send("open my mail")]
        self.assertEqual(self.call("listen", quiet=True), (False, "The user typed in the box: open my mail"))
        self.assertNotIn("hide", self.note.log)
        self.assertIn("show", self.note.log)
        with open(os.path.join(os.environ["XDG_RUNTIME_DIR"], "skytux.lock"), encoding="ascii") as file:
            self.assertEqual(file.read(), str(os.getpid()))  # or it would make room for the session before this one

    def test_the_box_takes_the_place_of_the_pill(self):
        self.call()
        self.desktop.listen = lambda *_: "hello"
        self.assertIn("hello", self.call("listen")[1])
        self.assertEqual(self.note.log[-1], "hide")

    def test_a_desktop_without_the_pill_works_as_before(self):
        del self.desktop.note
        self.assertFalse(self.call()[0])
        self.assertTrue(self.call("listen", quiet=True)[0])

    def test_a_pill_that_does_not_open_is_given_up(self):
        opened = []
        self.note.alive = False
        self.desktop.note = lambda last: opened.append(1) or self.note
        for _ in range(5):
            self.assertFalse(self.call()[0])
        self.assertEqual(len(opened), 3)


class PipeTests(unittest.TestCase):
    def test_the_pill_stays_wide_until_the_call_is_over(self):
        process = unittest.mock.Mock(stdin=io.StringIO(), stdout=iter(['{"ready": 0}\n']))
        block = threading.Event()
        self.addCleanup(block.set)
        process.stdout = (line if line else block.wait() and "" for line in ('{"ready": 0}\n', ""))
        with patch("skytux.note.subprocess.Popen", return_value=process):
            note = Note()
        self.assertTrue(note.alive)
        note.begin()
        note.tell("KWrite", "writing")
        note.idle()
        self.assertEqual(process.stdin.getvalue().count("\n"), 1)
        note.end()
        self.assertIn('{"app": "", "doing": ""}', process.stdin.getvalue())


class GlowTests(unittest.TestCase):
    def test_the_pill_says_it_instead_of_the_desktop(self):
        said = []
        glow = Glow(None)
        glow.tell("click", "org.kde.kwrite")
        self.assertTrue(glow._shown()[1])
        glow.note = type("Pill", (), {"alive": True, "tell": lambda _, *words: said.append(words)})()
        glow.tell("click", "org.kde.kwrite", note="writing")
        self.assertEqual(said[-1][1], "writing")
        self.assertEqual(glow._shown()[:2], ("", ""))
        glow.note.alive = False
        self.assertEqual(glow._shown()[1], "writing")


class PlaceTests(unittest.TestCase):
    def test_the_pill_makes_room_for_another_session(self):
        runtime = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"XDG_RUNTIME_DIR": runtime}))
        self.assertFalse(_others("7"))
        for content, others in (("", False), ("7", False), ("71", True)):
            with open(os.path.join(runtime, "skytux.lock"), "w", encoding="ascii") as file:
                file.write(content)
            self.assertEqual(_others("7"), others)


if __name__ == "__main__":
    unittest.main()
