import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from skytux import box
from skytux.model import Job, Stop


class BoxTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.text, self.enabled = "", True
        self.happens = {}  # what the user does at which second
        self.signals = {}
        self.addCleanup(setattr, box, "_draft", "")
        entry = MagicMock()
        entry.get_text.side_effect = lambda: self.text
        entry.set_text.side_effect = lambda text: setattr(self, "text", text)
        entry.get_sensitive.side_effect = lambda: self.enabled
        entry.set_sensitive.side_effect = lambda on: setattr(self, "enabled", on)
        entry.connect.side_effect = lambda name, call: self.signals.update({name: call})
        gtk, glib = MagicMock(), MagicMock()
        gtk.init_check.return_value = (True,)
        gtk.Entry.return_value = entry
        glib.Error = RuntimeError
        glib.MainContext.default.return_value.iteration.return_value = False
        repository = SimpleNamespace(Gtk=gtk, GLib=glib, Gdk=MagicMock(), GdkPixbuf=MagicMock())
        self.enterContext(patch.dict(sys.modules, {"gi": MagicMock(repository=repository), "gi.repository": repository}))
        self.enterContext(patch("skytux.box.time.monotonic", lambda: self.now))
        self.job = Job()
        self.job.cancelled = SimpleNamespace(wait=self.wait, is_set=lambda: False)

    def wait(self, seconds):
        self.now += seconds
        for due in [second for second in self.happens if second <= self.now]:
            self.happens.pop(due)()

    def type(self, text):
        if self.enabled:
            self.text += text

    def ask(self, seconds=1500, waiting=lambda: True, busy=lambda: False):
        return box.ask(self.job, "", seconds, lambda: True, waiting, busy)

    def test_return_sends_the_text(self):
        self.happens = {1: lambda: self.type(" open my mail "), 2: lambda: self.signals["activate"](None)}
        self.assertEqual(self.ask(), "open my mail")

    def test_a_forgotten_text_does_not_keep_the_box_open_and_is_there_again(self):
        asked = []
        self.happens = {1: lambda: self.type("half a")}
        self.assertIsNone(self.ask(waiting=lambda: asked.append(1) or self.now < 1.5))
        self.assertAlmostEqual(self.now, 1 + box._PAUSE, delta=1)
        self.assertGreater(len(asked), 1000)  # so sharing the screen ends as always
        self.text = ""
        self.happens = {self.now + 1: lambda: self.type(" line"), self.now + 2: lambda: self.signals["activate"](None)}
        self.assertEqual(self.ask(), "half a line")
        self.text = ""
        self.assertIsNone(self.ask(seconds=1))
        self.assertEqual(self.text, "")

    def test_a_cancelled_text_is_there_again(self):
        self.happens = {1: lambda: self.type("half"),
                        2: lambda: setattr(self.job, "cancelled", SimpleNamespace(is_set=lambda: True))}
        with self.assertRaises(Stop):
            self.ask()
        self.assertEqual(box._draft, "half")

    def test_a_blank_does_not_count_as_writing(self):
        self.happens = {1: lambda: self.type(" ")}
        self.assertIsNone(self.ask(seconds=3))
        self.assertLess(self.now, 4)

    def test_nothing_gets_in_while_another_session_works(self):
        self.happens = {1.5: lambda: self.type("secret of the other one"), 3.5: lambda: self.type("mine"),
                        4: lambda: self.signals["activate"](None)}
        self.assertEqual(self.ask(busy=lambda: 1 < self.now < 3), "mine")


if __name__ == "__main__":
    unittest.main()
