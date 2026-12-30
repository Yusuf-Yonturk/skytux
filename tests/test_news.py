import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from skytux import news


class NewsTests(unittest.TestCase):
    def setUp(self):
        self.config = Path(self.enterContext(tempfile.TemporaryDirectory())) / "config"
        self.enterContext(patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.config)}))

    def test_comes_once_for_each_version(self):
        with patch.object(news, "__version__", "0.9.0"):
            self.assertIn("New in SkyTux 0.9.0", news.take())
            self.assertIsNone(news.take())
        with patch.object(news, "__version__", "0.10.0"):
            self.assertIn("0.10.0", news.take())
        with patch.object(news, "__version__", "0.9.0"):  # a chat that has been open since before the update
            self.assertIsNone(news.take())
        with patch.object(news, "__version__", "0.10.0"):
            self.assertIsNone(news.take())

    def test_only_one_of_several_chats_says_it(self):
        with ThreadPoolExecutor(8) as pool:
            self.assertEqual(sum(text is not None for text in pool.map(lambda _: news.take(), range(24))), 1)

    def test_says_nothing_if_it_cannot_remember_that(self):
        self.config.write_text("in the way")
        self.assertIsNone(news.take())


if __name__ == "__main__":
    unittest.main()
