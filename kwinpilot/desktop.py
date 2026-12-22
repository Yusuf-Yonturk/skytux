import math

from .camera import Camera
from .keys import parse
from .kwin import KWin, SessionBus
from .model import Job, Stop
from .portal import Portal


_BUTTONS = {"left": 272, "right": 273, "middle": 274}
_SCROLL = {"up": (0, -10), "down": (0, 10), "left": (1, -10), "right": (1, 10)}


class Desktop:
    def __init__(self, *, kwin=None, portal=None, camera=None):
        if kwin is None or portal is None:
            bus = SessionBus()
        self._kwin = KWin(bus) if kwin is None else kwin
        self._portal = Portal(bus) if portal is None else portal
        self._camera = Camera(self._portal) if camera is None else camera
        self._usable = True
        self._screens = None

    @property
    def usable(self):
        return self._usable and self._portal.usable

    def _check(self, job):
        job.check()
        if not self.usable:
            raise Stop("The desktop session is no longer usable.")

    def look(self, job):
        self._check(job)
        scene = self._kwin.look(job)
        self._check(job)
        # The session keeps the monitor's old place and size, so masks and clicks would land wrong.
        if self._screens is not None and scene.screens != self._screens:
            self._usable = False
            raise Stop("The monitor layout changed. Take a new screenshot.")
        return scene

    def show(self, job, window_id):
        self._check(job)
        deadline = Job(min(1, job.left), job.cancelled)
        try:
            self._kwin.activate(deadline, window_id)
            while True:
                scene = self.look(deadline)
                # KWin gives the focus to a dialog the window has open instead of the window itself.
                window = scene.window(window_id)
                if window is not None and window.shown and scene.owns(window_id, scene.active):
                    return
                deadline.sleep(0.01)
        except Stop:
            self._check(job)
            if deadline.left <= 0:
                raise Stop("The window did not become visible and active.") from None
            raise

    def connect(self, job):
        self._check(job)
        self._portal.connect(job)
        self._check(job)
        if self._screens is None:
            self._screens = self._kwin.look(job).screens

    @property
    def monitor(self):
        return self._portal.monitor

    def picture(self, job):
        self.connect(job)
        image = self._camera.picture(job)
        self._check(job)
        return image

    def rest(self):
        self._camera.rest()

    def locked(self, job):
        self._check(job)
        locked = self._kwin.locked(job)
        self._check(job)
        return locked

    def close(self):
        self._usable = False
        try:
            self.rest()
        finally:
            self._portal.close()

    def _check_point(self, point):
        if not self.monitor.contains(point):
            raise Stop("The point is outside the shared monitor.")

    def _move(self, job, point, guard, previous=None):
        if previous is None:
            guard(self.look(job), "before")
        else:
            self._at_pointer(job, previous, guard)
        self._check(job)
        self._portal.move(point, job)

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
            if deadline.left <= 0:
                raise Stop("The user moved the mouse.") from None
            raise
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
        self._portal.axis(axis, step * notches, job)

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

    def _keys(self, job, codes, guard, phase):
        held = []
        try:
            for code in codes:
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
        gdk = self._gdk()
        special = {"\n": "Return", "\t": "Tab"}
        for index, char in enumerate(text):
            name = special.get(char)
            code = gdk.keyval_from_name(name) if name else gdk.unicode_to_keyval(ord(char))
            self._keys(job, (code,), guard, "during" if index else "before")

    def press(self, job, key, guard):
        names = parse(key)
        self.connect(job)
        codes = tuple(map(self._gdk().keyval_from_name, names))
        self._keys(job, codes, guard, "before")
