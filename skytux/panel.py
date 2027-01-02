"""A small blue bar at the top of the user's screen that says what the assistant does in the background, and stops it.

It runs as a process of its own, because it has to answer while the server is busy. The server writes one line of JSON for
each change and closes the pipe at the end. The bar writes "stop" when the user presses the button, and "held" and
"free" when they take part themselves and when that is over. When the work is done,
the bar tells the user, opens the files if they want that, and no longer needs the server.
"""

import json
import os
import subprocess
import sys
import threading

from . import apps, settings, watch
from .glow import words
from .model import Stop, plain

_WORDS = {
    "en": {"title": "SkyTux in the background", "stop": "Stop", "watch": "Watch", "mine": "You control it, the assistant waits", "start": "Working in the background",
           "done": "The work in the background is done", "ask": "The work is done. Shall I open it?", "open": "OK",
           "each": "Ask every time", "settings": "Settings", "opened": "Opened", "close": "Close",
           "failed": "Could not be opened",
           "hint": "You are offered this only the first time. Later you can change it in the settings, with the gear."},
    "tr": {"title": "SkyTux arka planda", "stop": "Durdur", "watch": "İzle", "mine": "Sen yönetiyorsun, asistan bekliyor", "start": "Arka planda çalışıyor",
           "done": "Arka plandaki iş bitti", "ask": "Arka plandaki iş bitti. Açayım mı?", "open": "Tamam",
           "each": "Her seferinde sor", "settings": "Ayarlar", "opened": "Açıldı", "close": "Kapat",
           "failed": "Açılamadı",
           "hint": "Bu seçenek yalnız ilk soruda çıkar. Sonra dişliden, ayarlardan değiştirebilirsin."},
}
_NEWS = 10  # seconds for which the bar stays when there is nothing to answer


class Panel:
    """The server's end of it. Has the methods of the light, which shows the same on the user's own desktop."""

    def __init__(self, stopped, address="", display="", hold=lambda on: None):
        self._stopped = stopped
        self._hold = hold  # told whether the user works there themselves
        self._words = words()
        self._app = self._note = ""
        self._said = None
        self._lock = threading.Lock()
        self._over = threading.Event()  # set when the bar has taken over what is left to do
        try:
            self._process = subprocess.Popen(
                [sys.executable, "-P", "-B", "-m", "skytux.panel", address, display], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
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
            if line.strip() in ("held", "free"):
                self._hold(line.strip() == "held")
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
    from .desktop import _shell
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
    look = Gtk.Button(label=own["watch"], can_focus=False)
    look.get_style_context().add_class("word")
    views = []  # the window in which the user watches, if it has been opened
    mine = [False]  # whether they are taking part there
    latest = ["", own["start"]]

    def hold(view, on):
        if view in views and on != mine[0]:
            mine[0] = on
            write(*(("", own["mine"]) if on else latest))
            if not over:
                tell("held" if on else "free")
        return False

    def follow(view):
        for line in view.stdout:
            GLib.idle_add(hold, view, line.strip() == "held")
        GLib.idle_add(hold, view, False)  # it has been closed

    def unwatch():
        for view in views:
            view.terminate()
            view.wait()
            hold(view, False)
        views.clear()

    def watched(_):
        unwatch()  # a new one comes up in front, the old one may be behind other windows
        try:
            views.append(watch.show(address, display))
        except OSError:
            return
        threading.Thread(target=follow, args=(views[0],), daemon=True).start()

    look.connect("clicked", watched)
    address, display = sys.argv[1:3] if len(sys.argv) > 2 else ("", "")
    if address:
        row.pack_end(look, False, False, 0)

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
    shell = _shell(bus)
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
        unwatch()
        row.remove(stop)
        if look.get_parent():
            row.remove(look)
        close = Gtk.Button(label="\u2715", tooltip_text=own["close"], can_focus=False)
        close.connect("clicked", stopped)
        row.pack_end(close, False, False, 0)
        gear = Gtk.Button(tooltip_text=own["settings"], can_focus=False)
        gear.add(Gtk.Image.new_from_icon_name("emblem-system-symbolic", Gtk.IconSize.MENU))
        gear.connect("clicked", lambda _: settings.show())
        row.pack_end(gear, False, False, 0)
        write("", own["done"])
        home = os.path.expanduser("~")
        names = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE, max_width_chars=1, no_show_all=not files)
        hint = Gtk.Label(label=own["hint"], xalign=0, wrap=True, max_width_chars=50)
        hint.get_style_context().add_class("hint")
        choice = Gtk.Box(margin_start=8, margin_end=4, margin_bottom=6)
        each = Gtk.CheckButton(label=own["each"], active=True, can_focus=False)
        yes = Gtk.Button(label=own["open"], can_focus=False, valign=Gtk.Align.CENTER)
        yes.get_style_context().add_class("word")
        yes.get_style_context().add_class("main")
        choice.pack_end(yes, False, False, 0)

        def name(paths, before=""):
            names.set_text(before + "\n".join(plain("~" + path[len(home):] if path.startswith(home + "/") else path, 200)
                                             for path in paths))

        def answer(_):
            if not each.get_active():
                try:
                    settings.set_opens(True)
                except OSError:
                    pass  # then it asks again the next time
            failed = show(files)
            if not failed:
                Gtk.main_quit()
                return
            for part in (each, hint, yes):
                part.hide()
            write("", own["done"])
            name(failed, own["failed"] + ":\n")
            settle()

        yes.connect("clicked", answer)
        name(files)
        if files and not settings.opens():
            write("", own["ask"])
            if settings.offered():
                choice.set_margin_start(0)
                choice.pack_start(names, True, True, 0)
            else:  # only with the first question, later the settings are the place for it
                outside.add(names)
                choice.pack_start(each, False, False, 0)
                try:
                    settings.set_opens(False)
                except OSError:
                    pass
            outside.add(choice)
            if each.get_parent():
                outside.add(hint)
        else:
            outside.add(names)
            failed = show(files)
            if files:
                name(failed or files, own["failed" if failed else "opened"] + ":\n")
            if not failed:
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
        latest[:] = said["app"], said["doing"]
        if not mine[0]:
            write(*latest)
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
    unwatch()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
