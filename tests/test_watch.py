import tempfile
import unittest

from PIL import Image

from skytux import watch
from skytux.hidden import Track


class PainterTests(unittest.TestCase):
    size = 160, 100

    def setUp(self):
        self.painter = watch.Painter(self.size)
        self.picture = Image.new("RGB", self.size, (10, 200, 90))
        self.whole = 0, 0, *self.size

    def pixels(self, box=None):
        box = box or self.whole
        return Image.frombytes("RGBA", (box[2] - box[0], box[3] - box[1]), self.painter.part(box), "raw", "BGRA")

    def start(self):
        self.assertEqual(self.painter.paint(self.painter.take(self.picture, 20), []), self.whole)

    def test_only_what_is_new_is_drawn(self):
        self.start()
        self.assertIsNone(self.painter.paint(self.painter.take(self.picture.copy(), 20), []))
        changed = self.picture.copy()
        changed.paste((255, 255, 255), (70, 40, 80, 45))
        self.assertEqual(self.painter.paint(self.painter.take(changed, 20), []), (70, 40, 80, 45))

    def test_corners_are_round_in_each_part(self):
        self.start()
        whole = self.pixels()
        for corner in ((0, 0), (159, 0), (0, 99), (159, 99)):
            self.assertEqual(whole.getpixel(corner), (0, 0, 0, 0))
        self.assertEqual(whole.getpixel((80, 50))[3], 255)
        for box in ((0, 0, 9, 9), (150, 3, 160, 60), (5, 90, 155, 100)):
            self.assertEqual(self.pixels(box).tobytes(), whole.crop(box).tobytes())

    def test_marks_come_and_leave_nothing_behind(self):
        self.start()
        clean = self.pixels().tobytes()
        light = self.painter.marks((80, 50, 10, 80, 50, 10), 10.1)
        self.assertEqual(len(light), 2)
        self.assertIsNotNone(self.painter.paint(None, light))
        red, green, _, alpha = self.pixels().getpixel((80, 50))
        self.assertGreater(red, 100)
        self.assertEqual(alpha, 255)
        self.assertIsNone(self.painter.paint(None, light))  # the same again
        self.assertEqual(self.painter.marks((80, 50, 10, 80, 50, 10), 20), [])
        self.assertIsNotNone(self.painter.paint(None, []))
        self.assertEqual(self.pixels().tobytes(), clean)

    def test_a_mark_may_reach_over_the_edge(self):
        self.start()
        for x, y in ((0, 0), (159, 99), (-500, 5000)):
            self.painter.paint(None, self.painter.marks((x, y, 10, x, y, 10), 10.1))
        self.assertEqual(self.pixels().getpixel((0, 0)), (0, 0, 0, 0))


class TrackTests(unittest.TestCase):
    def test_it_says_where_the_mouse_is_and_pressed(self):
        with tempfile.TemporaryDirectory() as folder:
            written = Track(folder, write=True)
            read = Track(folder)
            self.assertEqual(read.read(), (0,) * 6)
            written.moved(5, 6)
            written.pressed()
            written.moved(7, 8)
            x, y, moved, down_x, down_y, pressed = read.read()
            self.assertEqual((x, y, down_x, down_y), (7, 8, 5, 6))
            self.assertGreaterEqual(moved, pressed)
