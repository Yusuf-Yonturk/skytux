import json

from .glow import Light
from .model import Job, Rect, Scene, Stop, Window

_SHELL = "org.gnome.Shell"
_OURS = "org.skytux.Shell"
_MISSING = {f"org.freedesktop.DBus.Error.{name}" for name in ("UnknownMethod", "UnknownObject", "UnknownInterface")}


class Gnome:
    """Asks the extension in gnome-extension/, because GNOME tells other programs nothing about windows."""

    wheel = 1  # axis steps in one notch of the mouse wheel
    relative = True  # GNOME divides absolute positions by the monitor's scale, and the portal refuses to correct that
    warps = False

    def __init__(self, bus):
        self.bus = bus
        self.glow = Light(bus)

    def _shell(self, job, method, *args):
        # The object sits on the shell's own connection, so no other program can answer in its place.
        job.check()
        deadline = Job(min(2, job.left), job.cancelled)
        try:
            return self.bus.call(_SHELL, "/org/skytux/Shell", _OURS, method, f"({'s' * len(args)})", args, deadline)[0]
        except self.bus.glib.Error as error:
            job.check()
            if self.bus.gio.DBusError.get_remote_error(error) in _MISSING:
                raise Stop("The SkyTux extension is not running in GNOME Shell, or the screen is locked. "
                           "See Install in the README.") from None
            raise Stop("GNOME Shell could not answer the desktop query.") from None

    def look(self, job):
        try:
            data = json.loads(self._shell(job, "Look"))
        except ValueError:
            raise Stop("GNOME Shell could not answer the desktop query.") from None
        windows = tuple(Window(**(entry | {"frame": Rect(*entry["frame"])})) for entry in data["windows"])
        screens = tuple(Rect(*screen) for screen in data["screens"])
        return Scene(windows, data["active"], tuple(data["pointer"]), screens, frozenset(data["effects"]))

    def activate(self, job, window_id):
        if not self._shell(job, "Activate", window_id):
            raise Stop("The window is no longer available.")

    def type(self, job, text, window_id):
        """Put text into the focused field of this window the way the on-screen keyboard does.

        Returns False if the field takes only keys.

        GNOME drops keys that are not in the current keyboard layout without telling anyone.
        """
        answer = self._shell(job, "Type", text, window_id or "")
        if answer == "moved":
            raise Stop("The focus moved to another window.")
        return answer == "done"

    def locked(self, job):
        return self._shell(job, "Locked")
