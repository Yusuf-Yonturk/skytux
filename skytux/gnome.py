import json
import re
import threading
import time

from . import settings
from .glow import Sign
from .model import Job, Rect, Scene, Stop, Window
from .note import WORDS, Note

_SHELL = "org.gnome.Shell"
_OURS = "org.skytux.Shell"
_MISSING = {f"org.freedesktop.DBus.Error.{name}" for name in ("UnknownMethod", "UnknownObject", "UnknownInterface")}


class _Missing(Stop):
    """The extension does not answer to this."""


class Pill(Note):
    """The pill the extension draws. Each answer says what the user has done that this end does not know of yet."""

    def __init__(self, shell, last=None):
        self._shell = shell
        self._seen = 0
        self._got = last._got if last is not None else 0  # the number of the last text that has arrived
        self.old = False  # whether the extension is too old for this
        super().__init__()

    def _start(self):
        self._say(words=WORDS[settings.language()])
        if self.alive:
            threading.Thread(target=self._listen, daemon=True).start()

    def _write(self, said):
        try:
            self._take(self._shell.note(Job(1), "Say", said | {"got": self._got}))
        except _Missing:
            self.old = True
            raise OSError from None
        except Stop:
            pass  # The shell is slow. It still gets this, and before all that follows, and Hear tells the rest.
        self._ready = said.get("number", self._ready)

    def _take(self, answer):
        """Answers to two threads may come in any order."""
        with self._changed:
            for number, text in answer["texts"]:
                if number > self._got:
                    self._got = number
                    self._texts.append(text)
            if answer["number"] > self._seen:
                self._seen, self.open = answer["number"], answer["open"]
            self._changed.notify_all()

    def _listen(self):
        failed = 0
        while self.alive and failed < 5:
            try:
                answer = self._shell.note(Job(30), "Hear", {"seen": self._seen, "got": self._got})
            except _Missing:
                break
            except Stop:
                failed += 1
                time.sleep(0.2)
                continue
            failed = 0
            if self.alive:
                self._take(answer)
        with self._changed:
            self.alive = self.open = False
            self._changed.notify_all()

    def close(self):
        with self._changed:
            alive, self.alive, self.open = self.alive, False, False
            self._changed.notify_all()
        if alive:
            try:
                self._write({"gone": True})
            except OSError:
                pass  # the extension notices when this program ends


class Gnome:
    """Asks the extension in gnome-extension/, because GNOME tells other programs nothing about windows."""

    wheel = 1  # axis steps in one notch of the mouse wheel
    relative = True  # GNOME divides absolute positions by the monitor's scale, and the portal refuses to correct that
    warps = False

    def __init__(self, bus):
        self.bus = bus
        self.glow = Sign(bus)

    def _shell(self, job, method, *args):
        # The object sits on the shell's own connection, so no other program can answer in its place.
        return self._call(Job(min(2, job.left), job.cancelled), job, method, *args)

    def _call(self, deadline, job, method, *args):
        job.check()
        try:
            return self.bus.call(_SHELL, "/org/skytux/Shell", _OURS, method, f"({'s' * len(args)})", args, deadline)[0]
        except self.bus.glib.Error as error:
            job.check()
            if self.bus.gio.DBusError.get_remote_error(error) in _MISSING:
                raise _Missing("The SkyTux extension is not running in GNOME Shell, or the screen is locked. "
                               "See Install in the README.") from None
            raise Stop("GNOME Shell could not answer the desktop query.") from None

    def note(self, job, method, said):
        try:
            return json.loads(self._call(job, job, method, json.dumps(said)))
        except ValueError:
            raise Stop("GNOME Shell could not answer.") from None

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

    def place(self, job, focus):
        """Put this program's own window at the top of the screen. Returns False until it is there."""
        try:
            return self._shell(job, "Place", "focus" if focus else "")
        except _Missing:
            raise Stop("The SkyTux extension in GNOME is older than SkyTux and cannot do this. Copy it again and log out "
                       "and in. See Update in the README.") from None

    def locked(self, job):
        return self._shell(job, "Locked")

    def keyboard(self):
        """The user's keyboard layouts in the form of KWin's file kxkbrc, the one in use first, or None if GNOME names none."""
        gio, name = self.bus.gio, "org.gnome.desktop.input-sources"
        # Asking for settings that are not installed would end this process.
        if (source := gio.SettingsSchemaSource.get_default()) is None or source.lookup(name, True) is None:
            return None
        settings = gio.Settings.new(name)
        found = []
        for key in ("mru-sources", "sources"):
            for kind, layout in settings.get_value(key).unpack():
                # The others are input methods, which the hidden desktop does not have.
                if kind == "xkb" and re.fullmatch(r"[\w+-]+", layout) and layout not in found:
                    found.append(layout)
        if not found:
            return None
        layouts, _, variants = zip(*(layout.partition("+") for layout in found[:4]))  # xkb takes no more than four
        options = [option for option in settings.get_strv("xkb-options") if re.fullmatch(r"[\w:+-]+", option)]
        return (f"[Layout]\nUse=true\nLayoutList={','.join(layouts)}\nVariantList={','.join(variants)}\n"
                f"ResetOldOptions=true\nOptions={','.join(options)}\n")
