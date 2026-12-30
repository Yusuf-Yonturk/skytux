import unittest
from types import SimpleNamespace
from unittest.mock import patch

from skytux import box, frost
from skytux.model import Stop


class FrostTests(unittest.TestCase):
    def test_round_corners_are_covered_by_rectangles(self):
        covered = set()
        for x, y, width, height in frost._rows(10, 20, 40, 30, 8):
            cells = {(column, row) for column in range(x, x + width) for row in range(y, y + height)}
            self.assertFalse(cells & covered)
            covered |= cells
        self.assertEqual({column for column, _ in covered}, set(range(10, 50)))
        self.assertEqual({row for _, row in covered}, set(range(20, 50)))
        for corner in ((10, 20), (49, 20), (10, 49), (49, 49)):
            self.assertNotIn(corner, covered)
        self.assertEqual({(59 - column, 69 - row) for column, row in covered}, covered)

    def test_the_rim_leaves_out_the_middle(self):
        whole, rim = ({(column, row) for x, y, width, height in frost._rows(0, 0, 60, 50, 8, *more)
                       for column in range(x, x + width) for row in range(y, y + height)} for more in ((), (3,)))
        self.assertEqual(whole - rim, {(column, row) for column in range(3, 57) for row in range(8, 42)})

    def test_without_wayland_there_is_none(self):
        display = SimpleNamespace(get_default=lambda: object())
        with patch("gi.repository.Gdk.Display", display), self.assertRaises(Stop):
            frost.Frost(None)


class IconTests(unittest.TestCase):
    def test_the_penguin_is_written_once_and_a_full_disk_is_no_trouble(self):
        import os
        import tempfile
        from pathlib import Path

        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with patch.dict(os.environ, {"XDG_DATA_HOME": str(folder)}):
            box.register()
            files = sorted((folder / "applications").iterdir())
            self.assertEqual([file.name for file in files], ["skytux.desktop", "skytux.svg"])
            self.assertIn(f"Icon={files[1]}\n", files[0].read_text())
            before = [file.stat().st_ino for file in files]
            box.register()
            self.assertEqual([file.stat().st_ino for file in files], before)
        with patch.dict(os.environ, {"XDG_DATA_HOME": "/dev/null/x"}):
            box.register()


if __name__ == "__main__":
    unittest.main()
