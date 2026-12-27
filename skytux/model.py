"""Types shared by the desktop side (kwin, portal, camera, keys, desktop) and the rules side (policy, view, pilot, mcp).

Two coordinate spaces exist. Logical: KWin's global coordinates, floats, used for windows, the pointer and input.
Pixels: positions in a picture. Only view.py converts between them.
"""

import threading
import time
import unicodedata
from dataclasses import dataclass, field


class Stop(Exception):
    """Work ended on purpose. The message is written for the assistant and never contains text read from the screen."""


class Taken(Stop):
    """The user has taken the mouse."""


@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    width: float
    height: float

    def contains(self, point):
        return self.x <= point[0] < self.x + self.width and self.y <= point[1] < self.y + self.height


@dataclass(frozen=True)
class Window:
    id: str
    app: str  # KWin resource class
    title: str
    pid: int
    frame: Rect  # logical, with the decoration
    shown: bool  # mapped on the current desktop and activity, not minimized
    popup: bool = False  # menu, tooltip or other popup
    parent: str | None = None  # id of the window this one belongs to
    opacity: float = 1.0


@dataclass(frozen=True)
class Scene:
    """What KWin reported in one answer."""

    windows: tuple[Window, ...]  # bottom to top
    active: str | None
    pointer: tuple[float, float]
    screens: tuple[Rect, ...] = ()
    effects: frozenset[str] = frozenset()  # KWin effects that are drawing something right now

    def window(self, id):
        return next((w for w in self.windows if w.id == id), None)

    def owns(self, id, child):
        """Whether child is the window id or was opened by it, directly or through other windows."""
        seen = set()
        while child is not None and child not in seen:
            if child == id:
                return True
            seen.add(child)
            window = self.window(child)
            child = window and window.parent
        return False

    def at(self, point):
        return next((w for w in reversed(self.windows) if w.shown and w.frame.contains(point)), None)


@dataclass
class Job:
    """The time limit and cancellation of one tool call."""

    seconds: float = 100
    cancelled: threading.Event = field(default_factory=threading.Event)
    started: float = field(default_factory=time.monotonic)

    @property
    def left(self):
        return self.started + self.seconds - time.monotonic()

    def check(self):
        if self.cancelled.is_set():
            raise Stop("Cancelled.")
        if self.left <= 0:
            raise Stop("The time for this call is over.")

    def sleep(self, seconds):
        self.check()
        self.cancelled.wait(max(0, min(seconds, self.left)))
        self.check()


def plain(text, limit):
    """Text from elsewhere as one line that cannot disturb what stands around it."""
    text = "".join(c if unicodedata.category(c)[0] != "C" else " " for c in text)
    return text if len(text) <= limit else text[:limit] + "..."
