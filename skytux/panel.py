"""A small blue bar at the top of the user's screen that says what the assistant does in the background, and stops it.

It runs as a process of its own, because it has to answer while the server is busy. The server writes one line of JSON for
each change and closes the pipe at the end. The bar writes "stop" when the user presses the button. When the work is done,
the bar tells the user, opens the files if they want that, and no longer needs the server.
"""

import json
import os
import subprocess
import sys
import threading

from . import apps, settings
from .glow import words
from .model import Stop, plain

_WORDS = {
    "en": {"title": "SkyTux in the background", "stop": "Stop", "start": "Working in the background",
           "done": "The work in the background is done", "open": "Open", "always": "Always open", "settings": "Settings",
           "opened": "Opened", "close": "Close", "failed": "Could not be opened",
           "hint": "With \"Always open\" you are not asked again. You can change that in the settings."},
    "tr": {"title": "SkyTux arka planda", "stop": "Durdur", "start": "Arka planda çalışıyor",
           "done": "Arka plandaki iş bitti", "open": "Aç", "always": "Her zaman aç", "settings": "Ayarlar",
           "opened": "Açıldı", "close": "Kapat", "failed": "Açılamadı",
           "hint": "\"Her zaman aç\" dersen bir daha sorulmaz. Bunu ayarlardan değiştirebilirsin."},
}
_NEWS = 10  # seconds for which the bar stays when there is nothing to answer


class Panel:
    """The server's end of it. Has the methods of the light, which shows the same on the user's own desktop."""

    def __init__(self, stopped):
        self._stopped = stopped
        self._words = words()
        self._app = self._note = ""
        self._said = None
        self._lock = threading.Lock()
        self._over = threading.Event()  # set when the bar has taken over what is left to do
        try:
            self._process = subprocess.Popen(
                [sys.executable, "-P", "-B", "-m", "skytux.panel"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, encoding="utf-8", start_new_session=True,
                env={**os.environ, "PYTHONPATH": os.path.dirname(os.path.dirname(os.path.abspath(__file__)))})
            ready = self._process.stdout.readline()
        except OSError:
            ready = ""
        if ready.strip() != "ready":
            self.close()
            if ready.strip() == "stop":
                stopped()  # the user was faster
                raise Stop("The user has stopped the background work.")
            # Without it the user would have no way to see or stop the work.
            raise Stop("The bar that shows the background work could not be opened.")
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self):
        for line in self._process.stdout:
            if line.strip() == "stop":
                self._stopped()
                return
            if line.strip() == "done":
                self._over.set()
                self._process.wait()
                return
        # It may also have crashed, and then nobody could stop the work any more.
        with self._lock:
            closed = self._process.stdin.closed
        if not closed:
            self._stopped()

    def tell(self, doing, app=None, mouse=True, note="", point=None):
        if app is not None:
            self._app, self._note = apps.label(app), plain(note, 60).strip()
        self._say(self._note or self._words[doing])

    def _say(self, doing):
        said = {"app": self._app, "doing": doing}
        with self._lock:
            if said == self._said or self._process.stdin.closed:
                return
            self._said = said
            try:
                self._process.stdin.write(json.dumps(said) + "\n")
                self._process.stdin.flush()
            except OSError:
                pass

    def on(self, job):
        pass

    def off(self, now=False):
        self._say(self._words["think"])

    def finish(self, files):
        """Leave the rest to the bar. Returns False if it is no longer there."""
        with self._lock:
            try:
                self._process.stdin.write(json.dumps({"done": files}) + "\n")
                self._process.stdin.flush()
            except (OSError, ValueError):
                pass
        if self._over.wait(3):
            return True
        self.close()
        return False

    def close(self):
        process = getattr(self, "_process", None)
        if process is None or self._over.is_set():
            return
        with self._lock:
            try:
                process.stdin.close()
            except OSError:
                pass
        try:
            process.wait(2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def main():
    import gi

    gi.require_version("Gdk", "3.0")
    gi.require_version("GdkPixbuf", "2.0")
    gi.require_version("Gtk", "3.0")
    from gi.repository import GdkPixbuf, GLib, Gtk, Pango

    from . import box
    from .bus import SessionBus
    from .kwin import KWin
    from .model import Job

    GLib.set_prgname("skytux")
    if not Gtk.init_check(None)[0]:
        return 1
    own = _WORDS[settings.language()]
    window = Gtk.Window(title=own["title"], decorated=False, resizable=False)
    window.set_accept_focus(False)
    outside, _ = box.frame(window, 430, blue=True)  # always the same width, or it would jump about with every change
    row = Gtk.Box(spacing=4)
    outside.add(row)
    row.pack_start(box.penguin(Gtk, GdkPixbuf, GLib, blue=True), False, False, 0)
    text = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=1)
    row.pack_start(text, True, True, 0)

    def write(app, doing):
        parts = [f"<b>{GLib.markup_escape_text(app)}</b>"] if app else []
        text.set_markup("  ".join([*parts, f'<span foreground="#8cc4ff">{GLib.markup_escape_text(doing)}</span>']))

    write("", own["start"])
    stop = Gtk.Button(label=own["stop"], can_focus=False)
    stop.get_style_context().add_class("word")
    row.pack_end(stop, False, False, 0)

    over = []  # filled once the work is done
    height = [0]
    away = [False]  # whether the screen was locked when it was time to go

    def tell(word):
        try:
            print(word, flush=True)
        except OSError:  # the server is gone
            Gtk.main_quit()

    def stopped(*_):
        Gtk.main_quit()
        if not over:
            tell("stop")
        return True

    stop.connect("clicked", stopped)
    window.connect("delete-event", stopped)
    bus = SessionBus()
    shell = KWin(bus)
    tries = []

    def place():
        tries.append(1)
        try:
            done = shell.place(Job(1), False)
        except Stop:
            done = False
        if done or len(tries) >= 40:
            box.reveal(outside)
        # The desktop still moves it and gives it the keyboard for a moment after it has appeared.
        if len(tries) < 12 or not done and len(tries) < 40:
            return True
        # Only now does the server go on. KWin mixes up what two programs ask it at the same moment.
        if not over:
            tell("ready")
        return False

    def settle():
        """Its size has changed, and there may be another one below it."""
        tries.clear()
        GLib.timeout_add(15, place)

    def resized(_, size):
        # While the screen is locked, nothing is drawn, and this comes only after that.
        if over and size.height != height[0]:
            height[0] = size.height
            settle()

    def leave():
        """The user has had the time to read it, unless the screen was locked."""
        try:
            locked = shell.locked(Job(2))
        except Stop:
            locked = False
        unseen, away[0] = away[0], locked
        if locked or unseen:
            return True
        Gtk.main_quit()
        return False

    def show(files):
        """Open the files. What cannot be opened is named, and stays on the screen until the user closes the bar."""
        failed = []
        for path in files:
            try:
                apps.start(bus, Job(5), apps.for_file(path), path)
            except Stop:
                failed.append(path)
        return failed

    def finished(files):
        over.append(True)
        tell("done")
        row.remove(stop)
        close = Gtk.Button(label="\u2715", tooltip_text=own["close"], can_focus=False)
        close.connect("clicked", stopped)
        row.pack_end(close, False, False, 0)
        write("", own["done"])
        home = os.path.expanduser("~")
        names = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE, max_width_chars=1, no_show_all=not files)
        hint = Gtk.Label(label=own["hint"], xalign=0, wrap=True, max_width_chars=50)
        hint.get_style_context().add_class("hint")
        buttons = Gtk.Box(spacing=6, margin_start=8, margin_bottom=6)

        def name(paths, before=""):
            names.set_text(before + "\n".join(plain("~" + path[len(home):] if path.startswith(home + "/") else path, 200)
                                             for path in paths))

        def button(word, action):
            made = Gtk.Button(label=own[word], can_focus=False)
            made.get_style_context().add_class("word")
            made.connect("clicked", lambda _: action())
            buttons.pack_start(made, False, False, 0)

        def answer(always):
            if always:
                try:
                    settings.set_opens(True)
                except OSError:
                    pass  # then it asks again the next time
            failed = show(files)
            if not failed:
                Gtk.main_quit()
                return
            buttons.hide()
            hint.hide()
            name(failed, own["failed"] + ":\n")
            settle()

        outside.add(names)
        name(files)
        if files and settings.opens():
            failed = show(files)
            name(failed or files, own["failed" if failed else "opened"] + ":\n")
            button("settings", lambda: (settings.show(), Gtk.main_quit()))
            outside.add(buttons)
            if not failed:
                GLib.timeout_add_seconds(_NEWS, leave)
        elif files:
            button("open", lambda: answer(False))
            button("always", lambda: answer(True))
            button("settings", settings.show)
            outside.add(buttons)
            outside.add(hint)
        else:
            GLib.timeout_add_seconds(_NEWS, leave)
        outside.show_all()
        settle()

    def heard(line):
        if over:
            return False
        if line is None:
            Gtk.main_quit()
            return False
        said = json.loads(line)
        if "done" in said:
            finished(said["done"])
            return False
        write(said["app"], said["doing"])
        return False

    def read():
        for line in sys.stdin:
            GLib.idle_add(heard, line)
        GLib.idle_add(heard, None)

    outside.connect("size-allocate", resized)
    place()  # finds out which window has the keyboard, to give it back
    window.show_all()
    GLib.timeout_add(15, place)
    threading.Thread(target=read, daemon=True).start()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
