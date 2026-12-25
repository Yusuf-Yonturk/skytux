"""Asks GitHub once whether there is a newer SkyTux, and installs it only if the user wants that."""

import os
import shlex
import subprocess
import threading
from pathlib import Path

from .model import Stop

_SOURCE = "https://github.com/Yusuf-Yonturk/skytux.git"
# Only facts: assistants rightly ignore orders in results. What to do with them is in the instructions of the server.
_CURRENT = "SkyTux version: up to date with GitHub."
_NEWER = "SkyTux version: a newer one is on GitHub."
_BLOCKED = (_NEWER + " SkyTux cannot install it, because this copy has changes or is not on the main branch. "
            "Command: {command}")
_INSTALLED = "SkyTux version: a newer one has been installed. It works once the user starts a new chat."
_EXTENSION = " Its GNOME extension has changed too, see Update in the README."
_UNKNOWN = "SkyTux version: GitHub did not answer, or this copy did not come from git."
_UNDECIDED = " Automatic updates: not decided yet."
_MODES = {"auto": " Automatic updates: on.", "ask": " Automatic updates: off."}


def _file():
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "skytux" / "updates"


def _mode():
    """"auto" or "ask" as the user chose, "0" if they turned the check off, None if they have not chosen yet."""
    mode = os.environ.get("SKYTUX_UPDATES")
    if mode is None:
        try:
            mode = _file().read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return None
    return mode if mode in ("0", *_MODES) else None


def _remember(mode):
    path = _file()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    draft = path.with_suffix(".new")
    draft.write_text(mode + "\n", encoding="utf-8")
    draft.chmod(0o600)
    draft.replace(path)

def _git(folder, *args, timeout=10):
    # Nothing here may open a password prompt, or read the requests that arrive on standard input.
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env |= {"GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "true", "GIT_SSH_COMMAND": "ssh -oBatchMode=yes"}
    return subprocess.run(["git", "-C", str(folder), *args], env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=timeout,
                          start_new_session=True)  # git finishes its work when the assistant stops SkyTux


def _contains(folder, version):
    return _git(folder, "merge-base", "--is-ancestor", version, "HEAD").returncode == 0


def _install(folder, version):
    """Move an unchanged copy of the main branch to this version, or return False and leave it as it is."""
    branch = _git(folder, "symbolic-ref", "--short", "HEAD").stdout.strip()
    changes = _git(folder, "status", "--porcelain")
    if branch != "main" or changes.returncode or changes.stdout:
        return False
    if _git(folder, "fetch", "--quiet", _SOURCE, "refs/heads/main", timeout=60).returncode:
        return False
    # Stopping this halfway would leave a mix of both versions, so it gets the time it needs.
    _git(folder, "merge", "--quiet", "--ff-only", version, timeout=None)
    return _contains(folder, version)  # another session may have been faster


def check(folder, install=False):
    """How this copy compares to GitHub, or None if it did not come from git or GitHub does not answer."""
    if not (folder / ".git").exists():
        return None
    try:
        here = _git(folder, "rev-parse", "--verify", "HEAD")
        there = _git(folder, "ls-remote", _SOURCE, "refs/heads/main")
        if here.returncode or there.returncode or not there.stdout.strip():
            return None
        latest = there.stdout.split()[0]
        # A copy with changes of its own is up to date as long as it contains the latest version.
        if _contains(folder, latest):
            return _CURRENT
        if not install:
            return _NEWER
        if _install(folder, latest):
            changed = _git(folder, "diff", "--quiet", here.stdout.strip(), latest, "--", "gnome-extension").returncode
            gnome = "gnome" in os.environ.get("XDG_CURRENT_DESKTOP", "").casefold()
            return _INSTALLED + (_EXTENSION if changed and gnome else "")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return _BLOCKED.format(command=f"git -C {shlex.quote(str(folder))} pull --ff-only origin main")


class Update:
    """Checks in the background, so that nobody waits for the network."""

    def __init__(self):
        self._news = None
        self._folder = Path(__file__).resolve().parents[1]
        mode = _mode()
        if mode != "0":
            threading.Thread(target=self._check, args=(mode,), daemon=True).start()

    def _check(self, mode):
        news = check(self._folder, mode == "auto")
        if news is not None and mode is None:
            news += _UNDECIDED
        elif news == _NEWER:
            news += _MODES["ask"]
        self._news = news

    def take(self):
        """The news the first time it is there, then None."""
        news, self._news = self._news, None
        return news

    def choose(self, choice):
        """Carry out the user's answer: "auto" or "ask" from now on, or "install" just this once."""
        self._news = None
        if choice != "install":
            if "SKYTUX_UPDATES" in os.environ:
                raise Stop("SKYTUX_UPDATES in the configuration of this server already decides this.")
            try:
                _remember(choice)
            except OSError:
                raise Stop("Could not save the choice.") from None
        return (check(self._folder, choice != "ask") or _UNKNOWN) + _MODES.get(choice, "")
