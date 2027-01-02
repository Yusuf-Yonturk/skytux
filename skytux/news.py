"""Says once what a new version brings, not in every chat."""

import fcntl
import os
from pathlib import Path

from . import __version__

# Short, because the assistant passes it on. Change it with every version that brings the user something new.
_NEWS = (
    "The assistant can work in the background on a hidden desktop while the user goes on, and the user can watch it there and take part (KDE Plasma and GNOME; on GNOME it needs the package kwin). "
    "Moving the mouse stops the work on the screen until the user says to go on. "
    "The user can write to the assistant at any time: by clicking the pill or the penguin at the top of the screen. "
    "On GNOME that needs the new extension: copy it again, then log out and in. "
    "There is a window with settings."
)


def _file():
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "skytux" / "news"


def _number(version):
    try:
        return tuple(int(part) for part in version.strip().split("."))
    except ValueError:
        return ()


def take():
    """What is new, for the first caller since this version was installed, and None for all others."""
    path = _file()
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with open(os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "r+", encoding="utf-8", errors="replace") as file:
            fcntl.flock(file, fcntl.LOCK_EX)  # several chats may start at once
            # A chat that still runs an older version must not bring the news back.
            if _number(file.read(50)) >= _number(__version__):
                return None
            file.seek(0)
            file.truncate()
            file.write(__version__ + "\n")
    except OSError:
        return None  # what cannot be remembered would come again in every chat
    return f"New in SkyTux {__version__}, said only this once: {_NEWS}"
