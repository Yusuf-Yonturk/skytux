import math
import os
import time
from contextlib import contextmanager

from . import apps, box
from .bus import SessionBus
from .camera import Camera
from .gnome import Gnome, Pill
from .hyprland import Hands, Hyprland, Pictures, running
from .keys import parse
from .kwin import KWin
from .model import Job, Stop, Taken
from .note import Note
from .portal import Portal


_BUTTONS = {"left": 272, "right": 273, "middle": 274}
_SCROLL = {"up": (0, -1), "down": (0, 1), "left": (1, -1), "right": (1, 1)}

_RECHECK = 0.03  # seconds of typing before the window is checked again


def _shell(bus):
    socket = running()
    if socket is not None:
        return Hyprland(socket)
    names = bus.names()
    for name, kind in (("org.kde.KWin", KWin), ("org.gnome.Shell", Gnome)):
        if name in names:
            return kind(bus)
    raise Stop("This desktop is not supported. KDE Plasma, GNOME and Hyprland are.")


def _free_points(scene, window):
    """Points spread over the window at which no other window covers it."""
    frame = window.frame
    points = [(frame.x + frame.width * (column + 0.5) / 9, frame.y + frame.height * (row + 0.5) / 9)
              for row in range(9) for column in range(9)]
    return [point for point in points if (top := scene.at(point)) is not None and top.id == window.id]


class Desktop:
    def __init__(self, *, shell=None, portal=None, camera=None):
        if shell is None or portal is None:
            bus = SessionBus()
        self._shell = _shell(bus) if shell is None else shell
        if portal is None and isinstance(self._shell, Hyprland):
            portal, camera = Hands(self._shell.socket, self._shell), Pictures(self._shell.socket)
        self._portal = Portal(bus) if portal is None else portal
        self._camera = Camera(self._portal) if camera is None else camera
        self._lit = False
        self._usable = True
        self._screens = None

    @property
    def usable(self):
        return self._usable and self._portal.usable

    @property
    def warps(self):
        """Whether showing a window moves the mouse."""
        return self._shell.warps

    def _check(self, job):
        job.check()
        if not self.usable:
            raise Stop("The desktop session is no longer usable.")

    def look(self, job):
        self._check(job)
        scene = self._shell.look(job)
        self._check(job)
        # The session keeps the monitor's old place and size, so masks and clicks would land wrong.
        if self._screens is not None and scene.screens != self._screens:
            self._usable = False
            raise Stop("The monitor layout changed. Take a new screenshot.")
        return scene

    def show(self, job, window_id):
        self._check(job)
        if self._shell.warps:
            self.connect(job)
        deadline = Job(min(2 if self._shell.warps else 1, job.left), job.cancelled)
        try:
            (self._enter if self._shell.warps else self._shell.activate)(deadline, window_id)
            while True:
                scene = self.look(deadline)
                # The desktop gives the focus to a dialog the window has open instead of the window itself.
                window = scene.window(window_id)
                if window is not None and window.shown and scene.owns(window_id, scene.active):
                    return
                deadline.sleep(0.01)
        except Stop:
            self._check(job)
            if deadline.left <= 0:
                raise Stop("The window did not become visible and active.") from None
            raise

    def clear(self, job):
        """Make sure that what is typed goes to the active window, on a desktop that does not tell if it would."""
        self.connect(job)
        self._shell.clear(job)

    def _enter(self, job, window_id):
        """Give the window the focus by moving the mouse into it, the way a person does where the focus follows it."""
        if self.look(job).active is None:
            self._shell.clear(job)
        with self.glowing(job):
            for _ in range(3):
                window = self.look(job).window(window_id)
                if window is None:
                    raise Stop("The window is no longer available.")
                if window.shown:
                    self._shell.lift(job, window_id)
                scene = self.look(job)
                window = scene.window(window_id)
                if window is None:
                    raise Stop("The window is no longer available.")
                free = _free_points(scene, window)
                under = scene.at(scene.pointer)
                if free and (under is None or under.id != window_id):
                    self._travel(job, scene.pointer, min(free, key=lambda point: math.dist(point, scene.pointer)))
                    until = time.monotonic() + 0.15
                    while time.monotonic() < until:
                        if self.look(job).active == window_id:
                            return
                        job.sleep(0.01)
                elif window.shown and scene.active == window_id:
                    return
                # Now the desktop has to do it, and that throws the mouse into the middle. Go there first.
                self._travel(job, self.look(job).pointer, (window.frame.x + window.frame.width / 2,
                                                          window.frame.y + window.frame.height / 2))
                self._shell.activate(job, window_id)

    def _travel(self, job, start, end):
        if self.monitor.contains(end):
            self._send(job, self._glide(job, start, end), end)

    def raise_own(self, job):
        """Bring this program's own window to the front."""
        try:
            for window in self._shell.look(job).windows:
                if window.pid == os.getpid():
                    (self._shell.lift if self._shell.warps else self._shell.activate)(job, window.id)
        except Stop:
            job.check()

    def open(self, job, name):
        self._check(job)
        info = apps.find(name)
        refuse = getattr(self._shell, "refuse", None)
        if refuse is not None:
            refuse(job, info)
        self._start(job, info)
        return apps.names(info)

    def _start(self, job, info):
        if hasattr(self._shell, "start"):
            self._shell.start(job, *apps.command(info))
        else:
            apps.start(self._shell.bus, job, info)

    def note(self, last):
        """The pill in which the user can write at any time, or None where there is none. The last one goes on if it can."""
        if last is None or not last.alive:
            if type(self._shell) is KWin:
                last = Note()
            elif isinstance(self._shell, Gnome):
                last = Pill(self._shell, last)
                if last.old:
                    return None
            else:
                return None
        self._shell.glow.note = last if last.alive else None
        return last

    def hide(self, stopped):
        """Start a desktop next to this one that the user does not see. Calls stopped when they end it."""
        if not isinstance(self._shell, (KWin, Gnome)):
            raise Stop("SkyTux can only work in the background on KDE Plasma and GNOME.")
        from .hidden import Hidden

        return Hidden(self, self._shell, stopped)

    def connect(self, job):
        """Returns True if this was needed. The desktop may have asked the user then."""
        self._check(job)
        self._portal.connect(job)
        self._check(job)
        if self._screens is None:
            screens = self._shell.look(job).screens
            if isinstance(self._shell, Gnome):
                # GNOME adds the keyboard with the first key, and that key does not reach the window. Shift does no harm.
                shift = self._gdk().KEY_Shift_L
                self._portal.key(shift, 1, job)
                self._portal.key(shift, 0, None)
                # Without another mouse, a click is lost too until this one has moved.
                self._portal.move_by((1, 0), job)
                self._portal.move_by((-1, 0), job)
                job.sleep(0.1)
            self._screens = screens
            return True
        return False

    @property
    def monitor(self):
        return self._portal.monitor

    def area(self, window):
        """What a picture of this window shows, before anything is cut off."""
        return window.frame if isinstance(self._shell, Hyprland) else self.monitor

    def picture(self, job, patience=0.2, window=None):
        self.connect(job)
        if isinstance(self._shell, Hyprland):
            if window is None:
                raise Stop("On Hyprland there are only pictures of single windows. Call windows and give an id.")
            image = self._camera.picture(job, window)
        else:
            image = self._camera.picture(job, patience)
        self._check(job)
        return image

    def tell(self, doing, app=None, mouse=True, **more):
        """Show the user what the assistant is doing, on a desktop that has a place for that."""
        tell = getattr(self._shell.glow, "tell", None)
        if tell is not None:
            tell(doing, app, mouse, **more)

    @contextmanager
    def telling(self, job, doing, app, brief=False):
        """Like tell, for work that leaves the mouse alone. What is brief is gone from the screen when it is over."""
        glow = self._shell.glow
        if self._lit or not hasattr(glow, "tell"):
            yield
            return
        self.tell(doing, app, mouse=False)
        glow.on(job)
        try:
            yield
        finally:
            glow.off(now=brief)

    @contextmanager
    def glowing(self, job, app=None, note=""):
        """Light up the mouse, where the desktop can do that, so that the user sees who is moving it."""
        glow = self._shell.glow
        if glow is None or self._lit:
            yield
            return
        taken = False
        self._lit = True
        self.tell("look", app, note=note)
        glow.on(job)
        try:
            yield
        except Taken:
            taken = True
            raise
        finally:
            self._lit = False
            glow.off(now=taken)

    def listen(self, job, say, seconds, waiting, focus, busy):
        """Let the user write to the assistant at the top of the screen. See box.ask."""
        place = getattr(self._shell, "place", None)
        if place is None:
            raise Stop("SkyTux can only listen on KDE Plasma and GNOME.")
        if self._shell.locked(job):
            raise Stop("The screen is locked.")
        place(job, False)  # nothing to place yet, but this says it when the desktop cannot do it
        self._shell.glow.off(now=True)  # the pill is in the same place

        def put():
            try:
                return place(Job(1, job.cancelled), focus)
            except Stop:
                return False

        return box.ask(job, say, seconds, put, waiting, busy)

    def rest(self):
        self._camera.rest()

    def pause(self):
        """Stop sharing the screen, mouse and keyboard until they are needed again."""
        self.rest()
        if self._portal.pause():
            self._screens = None

    def locked(self, job):
        self._check(job)
        locked = self._shell.locked(job)
        self._check(job)
        return locked

    def close(self):
        self._usable = False
        try:
            if self._shell.glow is not None:
                self._shell.glow.off(now=True)
            self.rest()
        finally:
            self._portal.close()

    def _check_point(self, point):
        if not self.monitor.contains(point):
            raise Stop("The point is outside the shared monitor.")

    def _move(self, job, point, guard, previous=None):
        if previous is None:
            scene = self.look(job)
            guard(scene, "before")
            previous = self._glide(job, scene.pointer, point)
        else:
            self._at_pointer(job, previous, guard)
        self._check(job)
        self._send(job, previous, point)

    def _send(self, job, start, end):
        if self._shell.relative:
            self._portal.move_by((end[0] - start[0], end[1] - start[1]), job)
        else:
            self._portal.move(end, job)

    def _glide(self, job, start, end):
        """Move most of the way in a quick, smooth sweep that the user can follow. Returns the point reached."""
        distance = math.dist(start, end)
        if distance < 40 or not self.monitor.contains(start):
            return start
        seconds = min(0.35, 0.12 + distance / 5000)
        begun = time.monotonic()
        sent = [start]
        astray = 0  # how far the user has pushed the mouse off its way so far
        while (part := (time.monotonic() - begun) / seconds) < 1:
            eased = part * part * (3 - 2 * part)
            sent.append(tuple(a + (b - a) * eased for a, b in zip(start, end)))
            self._send(job, *sent[-2:])
            job.sleep(0.008)
            scene = self.look(job)
            pointer = scene.pointer
            # The report may lag a few steps behind, but it has to be on the way.
            off = min(math.dist(pointer, place) for place in sent[-6:])
            # An absolute step undoes the push before it, so only their sum shows a hand on the mouse. Between monitors
            # of different height the way may lead past the edge, where the desktop holds the mouse back.
            if off > 2 and not self._shell.relative and all(
                    any(screen.contains(place) for screen in scene.screens) for place in sent[-6:]):
                astray += off
            if max(off, astray) > 30:
                raise Taken("The user moved the mouse.")
        return sent[-1]

    def _at_pointer(self, job, point, guard):
        deadline = Job(min(0.2, job.left), job.cancelled)
        try:
            while True:
                scene = self.look(deadline)
                if math.dist(scene.pointer, point) <= 2:
                    break
                deadline.sleep(0.006)
        except Stop:
            self._check(job)
            if deadline.left > 0:
                raise
            scene = self.look(job)  # a slow answer is not the user
            if math.dist(scene.pointer, point) > 2:
                raise Taken("The user moved the mouse.") from None
        guard(scene, "during")
        self._check(job)

    def _release(self, send, held):
        # A stopped guard or cancelled job must still unwind pressed input.
        for code in reversed(held):
            try:
                send(code, 0, None)
            except Exception:
                self._usable = False

    def click(self, job, point, button, count, guard):
        if button not in _BUTTONS or type(count) is not int or not 1 <= count <= 3:
            raise Stop("Invalid click.")
        self.connect(job)
        self._check_point(point)
        self._move(job, point, guard)
        code = _BUTTONS[button]
        held = []
        try:
            for _ in range(count):
                self._at_pointer(job, point, guard)
                held.append(code)
                self._portal.button(code, 1, job)
                self._at_pointer(job, point, guard)
                self._portal.button(code, 0, job)
                held.pop()
        finally:
            self._release(self._portal.button, held)

    def scroll(self, job, point, direction, notches, guard):
        if direction not in _SCROLL or type(notches) is not int or not 1 <= notches <= 50:
            raise Stop("Invalid scroll.")
        self.connect(job)
        self._check_point(point)
        axis, step = _SCROLL[direction]
        self._move(job, point, guard)
        self._at_pointer(job, point, guard)
        self._portal.axis(axis, step * notches * self._shell.wheel, job)

    def drag(self, job, start, end, guard):
        self.connect(job)
        self._check_point(start)
        self._check_point(end)
        self._move(job, start, guard)
        self._at_pointer(job, start, guard)
        code = _BUTTONS["left"]
        point = start
        held = [code]
        try:
            self._portal.button(code, 1, job)
            for step in range(1, 25):
                job.sleep(0.012)
                fraction = step / 24
                next_point = end if step == 24 else tuple(a + (b - a) * fraction for a, b in zip(start, end))
                self._move(job, next_point, guard, point)
                point = next_point
            self._at_pointer(job, end, guard)
            self._portal.button(code, 0, job)
            held.pop()
        finally:
            self._release(self._portal.button, held)

    @staticmethod
    def _gdk():
        import gi

        gi.require_version("Gdk", "3.0")
        from gi.repository import Gdk

        return Gdk

    def _missing(self, text):
        """The characters that no key of the user's keyboard layout types. The desktop drops them without telling anyone."""
        gdk = self._gdk()
        display = gdk.Display.get_default()
        if display is None:
            return ""
        display.sync()  # the layout may have changed
        keymap = gdk.Keymap.get_for_display(display)

        def typable(char):
            _, keys = keymap.get_entries_for_keyval(gdk.unicode_to_keyval(ord(char)))
            # Layouts list the euro sign and others on keys above 255 too, but those do not reach applications.
            return any(key.keycode <= 255 for key in keys)

        return "".join(char for char in dict.fromkeys(text) if char not in "\n\t" and not typable(char))

    def _keys(self, job, codes, guard, phase):
        held = []
        try:
            for code in codes:
                if guard is not None:
                    guard(self.look(job), phase)
                self._check(job)
                phase = "during"
                held.append(code)
                self._portal.key(code, 1, job)
            # No guard here: the press may already have closed the window, and keys must come up anyway.
            while held:
                self._portal.key(held[-1], 0, None)
                held.pop()
            self._check(job)
        finally:
            self._release(self._portal.key, held)

    def type(self, job, text, guard):
        self.connect(job)
        if isinstance(self._shell, Gnome):
            job.sleep(0.1)  # a click just before this may still be moving the focus
            scene = self.look(job)
            guard(scene, "before")
            if self._shell.type(job, text, scene.active):
                guard(self.look(job), "during")
                return
        if isinstance(self._shell, Hyprland):
            self._portal.prepare(text, job)
        elif missing := self._missing(text):
            raise Stop(f"None of this text was typed, because the user's keyboard layout has no key for: {missing[:50]}. "
                       "Do not leave these characters out without telling the user.")
        gdk = self._gdk()
        checked = -_RECHECK
        special = {"\n": "Return", "\t": "Tab"}
        for index, char in enumerate(text):
            name = special.get(char)
            code = gdk.keyval_from_name(name) if name else gdk.unicode_to_keyval(ord(char))
            # Hyprland answers quickly, and nothing else keeps the text out of a lock screen that comes up.
            due = self._shell.warps or time.monotonic() - checked >= _RECHECK
            self._keys(job, (code,), guard if due else None, "during" if index else "before")
            if due:
                checked = time.monotonic()
            job.sleep(0.002)  # fast, but one letter after the other

    def press(self, job, key, guard):
        names = parse(key)
        self.connect(job)
        codes = tuple(map(self._gdk().keyval_from_name, names))
        self._keys(job, codes, guard, "before")
