import os
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from skytux import update
from skytux.model import Stop


def git(folder, *args):
    env = os.environ | {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
    subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.org", *args],
                   env=env, check=True, capture_output=True)


class UpdateTests(unittest.TestCase):
    """Against real repositories in a folder that stands in for GitHub."""

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source, self.copy = root / "source", root / "my copy"
        self.source.mkdir()
        git(self.source, "init", "-q", "-b", "main")
        self.commit(self.source)
        git(root, "clone", "-q", str(self.source), str(self.copy))
        self.enterContext(patch.object(update, "_SOURCE", str(self.source)))
        self.enterContext(patch.dict(os.environ, {"XDG_CONFIG_HOME": str(root / "config")}))
        os.environ.pop("SKYTUX_UPDATES", None)

    def commit(self, folder):
        git(folder, "commit", "-q", "--allow-empty", "-m", f"change in {folder.name}")

    def test_the_latest_version_is_up_to_date_also_with_own_changes(self):
        self.assertEqual(update.check(self.copy), update._CURRENT)
        self.commit(self.copy)
        self.assertEqual(update.check(self.copy), update._CURRENT)

    def test_hears_about_a_newer_version_until_it_is_there(self):
        self.commit(self.source)
        self.assertEqual(update.check(self.copy), update._NEWER)
        git(self.copy, "fetch", "-q")  # known, but not installed
        self.assertEqual(update.check(self.copy), update._NEWER)
        git(self.copy, "pull", "--ff-only", "origin", "main")
        self.assertEqual(update.check(self.copy), update._CURRENT)

    def test_a_branch_without_the_newer_version_hears_about_it(self):
        git(self.copy, "switch", "-q", "-c", "trial")
        self.commit(self.source)
        self.assertEqual(update.check(self.copy), update._NEWER)

    def head(self, folder):
        return (folder / ".git/refs/heads/main").read_text()

    def test_installs_only_when_asked_to(self):
        old = self.head(self.copy)
        self.commit(self.source)
        self.assertEqual(update.check(self.copy), update._NEWER)
        self.assertEqual(self.head(self.copy), old)
        self.assertEqual(update.check(self.copy, install=True), update._INSTALLED)
        self.assertEqual(self.head(self.copy), self.head(self.source))
        self.assertEqual(update.check(self.copy, install=True), update._CURRENT)

    def test_says_when_the_gnome_extension_changed(self):
        for desktop, expected in (("ubuntu:GNOME", update._INSTALLED + update._EXTENSION), ("KDE", update._INSTALLED)):
            (self.source / "gnome-extension").mkdir(exist_ok=True)
            (self.source / "gnome-extension/extension.js").write_text(desktop)
            git(self.source, "add", ".")
            self.commit(self.source)
            with patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": desktop}):
                self.assertEqual(update.check(self.copy, install=True), expected)
        self.assertEqual((self.copy / "gnome-extension/extension.js").read_text(), "KDE")
        self.commit(self.source)  # leaves the extension as it is
        with patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "GNOME"}):
            self.assertEqual(update.check(self.copy, install=True), update._INSTALLED)

    def assert_blocked(self):
        command = f"git -C '{self.copy}' pull --ff-only origin main"
        self.assertEqual(update.check(self.copy, install=True), update._BLOCKED.format(command=command))

    def test_leaves_a_copy_with_own_work_alone(self):
        self.commit(self.source)
        old = self.head(self.copy)
        note = self.copy / "note"
        note.write_text("mine")
        self.assert_blocked()
        self.assertEqual((note.read_text(), self.head(self.copy)), ("mine", old))
        note.unlink()
        git(self.copy, "switch", "-q", "-c", "trial")
        self.assert_blocked()
        git(self.copy, "switch", "-q", "main")
        self.commit(self.copy)
        own = self.head(self.copy)
        self.assert_blocked()
        self.assertEqual(self.head(self.copy), own)

    def test_two_sessions_can_install_at_once(self):
        self.commit(self.source)
        with ThreadPoolExecutor() as pool:
            news = list(pool.map(lambda _: update.check(self.copy, install=True), range(4)))
        self.assertLessEqual(set(news), {update._INSTALLED, update._CURRENT, update._BLOCKED.format(
            command=f"git -C '{self.copy}' pull --ff-only origin main")})
        self.assertEqual(self.head(self.copy), self.head(self.source))
        self.assertEqual(update.check(self.copy), update._CURRENT)

    def test_silent_when_it_cannot_tell(self):
        with patch.object(update, "_SOURCE", str(self.source / "missing")):
            self.assertIsNone(update.check(self.copy))
        for error in (FileNotFoundError(), subprocess.TimeoutExpired("git", 10)):
            with patch.object(update.subprocess, "run", side_effect=error):
                self.assertIsNone(update.check(self.copy))
        inside = self.copy / "installed"
        inside.mkdir()  # inside a repository that is not SkyTux's own
        with patch.object(update.subprocess, "run", side_effect=AssertionError):
            self.assertIsNone(update.check(inside))

    def test_never_asks_for_a_password_or_reads_the_requests(self):
        with (patch.dict(os.environ, {"GIT_DIR": "/elsewhere"}),
              patch.object(update.subprocess, "run", side_effect=OSError) as run):
            update.check(self.copy)
        options = run.call_args.kwargs
        self.assertEqual((options["stdin"], options["env"]["GIT_TERMINAL_PROMPT"], options["env"]["GIT_ASKPASS"]),
                         (subprocess.DEVNULL, "0", "true"))
        self.assertNotIn("GIT_DIR", options["env"])

    def start(self, **env):
        """A session of the copy, with its check done."""
        with patch.dict(os.environ, env), patch.object(update.threading, "Thread") as thread:
            news = update.Update()
            news._folder = self.copy
            if thread.called:
                self.assertTrue(thread.call_args.kwargs["daemon"])
                self.assertIsNone(news.take())
                thread.call_args.kwargs["target"](*thread.call_args.kwargs["args"])
        return news

    def test_asks_until_the_user_has_decided(self):
        news = self.start()
        self.assertEqual((news.take(), news.take()), (update._CURRENT + update._UNDECIDED, None))
        self.commit(self.source)
        self.assertEqual(self.start().take(), update._NEWER + update._UNDECIDED)

    def test_yes_installs_now_and_from_then_on(self):
        self.commit(self.source)
        news = self.start()
        self.assertEqual(news.choose("auto"), update._INSTALLED + " Automatic updates: on.")
        self.assertIsNone(news.take())
        self.assertEqual(update._file().stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.start().take(), update._CURRENT)
        self.commit(self.source)
        self.assertEqual(self.start().take(), update._INSTALLED)
        self.assertEqual(self.head(self.copy), self.head(self.source))

    def test_no_asks_about_each_newer_version(self):
        old = self.head(self.copy)
        self.commit(self.source)
        self.assertEqual(self.start().choose("ask"), update._NEWER + " Automatic updates: off.")
        news = self.start()
        self.assertEqual(news.take(), update._NEWER + " Automatic updates: off.")
        self.assertEqual(self.head(self.copy), old)
        self.assertEqual(news.choose("install"), update._INSTALLED)
        self.assertEqual(self.start().take(), update._CURRENT)  # nothing to ask about
        self.commit(self.source)
        self.assertEqual(self.start().take(), update._NEWER + " Automatic updates: off.")

    def test_the_configuration_of_the_server_decides_first(self):
        self.commit(self.source)
        update._remember("auto")
        self.assertEqual(self.start(SKYTUX_UPDATES="ask").take(), update._NEWER + " Automatic updates: off.")
        off = self.start(SKYTUX_UPDATES="0")
        self.assertIsNone(off.take())
        with patch.dict(os.environ, {"SKYTUX_UPDATES": "0"}), self.assertRaisesRegex(Stop, "already decides"):
            off.choose("auto")
        self.assertEqual(self.start(SKYTUX_UPDATES="auto").take(), update._INSTALLED)

    def test_a_damaged_choice_counts_as_none(self):
        update._remember("auto")
        update._file().write_bytes(b"\xff\n")
        self.assertEqual(self.start().take(), update._CURRENT + update._UNDECIDED)

    def test_an_answer_without_github_is_still_remembered(self):
        with patch.object(update, "_SOURCE", str(self.source / "missing")):
            news = self.start()
            self.assertIsNone(news.take())
            self.assertEqual(news.choose("auto"), update._UNKNOWN + " Automatic updates: on.")
        self.assertEqual(self.start().take(), update._CURRENT)


if __name__ == "__main__":
    unittest.main()
