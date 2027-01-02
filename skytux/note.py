"""The pill at the top of the screen, in which the user can also write to the assistant at any time.

On KDE Plasma it runs as a process of its own, because it has to answer while the server is busy. The server writes one line of JSON for
each change and closes the pipe at the end. The pill answers with lines too: "ready" once it is in its place or has changed
what it does with clicks, and what the user has opened, closed and written.

While the assistant uses the mouse, clicks go through the pill, because it may lie on a tab or a button. When the user
moves the mouse, the assistant stops, and from then on the pill can be clicked. Between two calls it always can be. When
there is nothing to say, only the penguin is left. It goes too when nothing happens for a while, or with a right click, and
the next call brings it back.

On GNOME the extension draws it and does the same. gnome.py has the server's end of that.
"""

import json
import os
import subprocess
import sys
import threading
import time
from collections import deque

from . import settings
from .model import Stop

THROUGH = "skytux-note-through"  # its title while clicks go through it
_TITLE = "skytux-note"
WORDS = {
    "en": {"write": "Write to the assistant", "hint": "What shall I do?", "close": "Close", "sent": "Sent",
           "kept": "Saved. The assistant gets it with its next step", "stopped": "Stopped. Click to write"},
    "tr": {"write": "Asistana yaz", "hint": "Ne yapayım?", "close": "Kapat", "sent": "Gönderildi",
           "kept": "Kaydedildi. Asistana sonraki adımında ulaşır", "stopped": "Durdum. Yazmak için tıkla"},
}
_WIDTH, _HEIGHT = 430, 46
_EMPTY, _PAUSE = 60, 120  # seconds after which an empty box, and one with a text that nobody goes on with, closes
_REST = 300  # seconds after which the penguin goes
_CSS = b"""
.skytux.bare { background: transparent; border-color: transparent; }
.skytux label.doing { color: #ffb066; }
"""


class Note:
    """The server's end of it."""

    _process = None

    def __init__(self):
        self._changed = threading.Condition()
        self._ready = -1  # the number of the last request it has carried out
        self._asked = 0
        self._texts = deque()
        self._last = None
        self._calling = self._over = False  # whether a call is going on, and whether it has nothing more to say
        self.open = False  # whether the user is writing
        self.alive = True
        self._start()

    def _start(self):
        try:
            self._process = subprocess.Popen(
                [sys.executable, "-P", "-B", "-m", "skytux.note", str(os.getpid())], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", start_new_session=True,
                env={**os.environ, "PYTHONPATH": os.path.dirname(os.path.dirname(os.path.abspath(__file__)))})
        except OSError:
            self.alive = False
            return
        threading.Thread(target=self._listen, daemon=True).start()
        if not self._await(lambda: self._ready >= 0, 4):
            self.close()

    @property
    def pid(self):
        return self._process.pid if self._process is not None else 0

    def _listen(self):
        for line in self._process.stdout:
            try:
                said = json.loads(line)
            except ValueError:
                continue
            with self._changed:
                if "ready" in said:
                    self._ready = said["ready"]
                if "text" in said:
                    self._texts.append(said["text"])
                if "open" in said:
                    self.open = said["open"]
                self._changed.notify_all()
        with self._changed:
            self.alive = self.open = False
            self._changed.notify_all()
        self._process.wait()

    def _await(self, condition, seconds):
        with self._changed:
            self._changed.wait_for(lambda: condition() or not self.alive, seconds)
            return bool(self.alive and condition())

    def _say(self, **said):
        with self._changed:
            if not self.alive or said == self._last:
                return
            self._last = said
            try:
                self._write(said)
            except (OSError, ValueError):
                self.alive = self.open = False

    def _write(self, said):
        self._process.stdin.write(json.dumps(said) + "\n")
        self._process.stdin.flush()

    def _ask(self, **said):
        self._asked += 1
        self._say(**said, number=self._asked)
        return self._asked

    def tell(self, app, doing):
        self._say(app=app, doing=doing)

    def idle(self):
        """Leave only the penguin, but not before the call is over: the user may be on the way to the pill."""
        self._over = True
        if not self._calling:
            self._say(app="", doing="")

    def begin(self):
        self._calling, self._over = True, False

    def end(self):
        self._calling = False
        if self._over:
            self.idle()

    def expect(self, on, stopped=False):
        """Whether what the user writes arrives at once, and whether the assistant has stopped for them."""
        self._say(expect=on, stopped=stopped)

    def through(self, on):
        """Let clicks through, or take them again. Comes back when the desktop knows."""
        number = self._ask(through=on)
        if on:
            self._await(lambda: self._ready >= number, 1.5)

    def show(self):
        """Bring it back, and let the user click it."""
        number = self._ask(through=False, show=True)
        self._await(lambda: self._ready >= number, 2)

    def hide(self):
        """Make room for the box. show and the next through bring it back."""
        number = self._ask(hide=True)
        self._await(lambda: self._ready >= number, 0.5)

    @property
    def busy(self):
        """Whether the user is writing, or has written something that nobody has taken yet."""
        return self.open or bool(self._texts)

    def take(self):
        """What the user has written since the last time."""
        with self._changed:
            texts = list(self._texts)
            self._texts.clear()
            return texts

    def wait(self, seconds, going=lambda: True):
        """Wait for a text, or for the user to open it. Returns whether one of them has come."""
        until = time.monotonic() + seconds
        while going() and self.alive and (left := until - time.monotonic()) > 0:
            if self._await(lambda: self._texts or self.open, min(0.2, left)):
                return True
        return bool(self._texts or self.open)

    def written(self, seconds, going=lambda: True):
        """Wait until the user is no longer writing. Returns False if they still are."""
        until = time.monotonic() + seconds
        while self.open and going() and (left := until - time.monotonic()) > 0:
            self._await(lambda: not self.open, min(0.2, left))
        return not self.open

    def close(self):
        process = self._process
        with self._changed:
            self.alive = self.open = False
        if process is None:
            return
        try:
            process.stdin.close()
        except OSError:
            pass
        try:
            process.wait(2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def _others(server):
    """Whether another session has used the desktop since this one. Then its pill takes the place of this one."""
    try:
        with open(os.path.join(os.environ.get("XDG_RUNTIME_DIR", ""), "skytux.lock"), encoding="ascii") as file:
            other = file.read(20)
        if other in ("", server):
            return False
        os.kill(int(other), 0)
        return True
    except PermissionError:
        return True
    except (OSError, ValueError, OverflowError):  # among them that it has ended
        return False


def main():
    import gi

    gi.require_version("Gdk", "3.0")
    gi.require_version("GdkPixbuf", "2.0")
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango

    from . import box
    from .bus import SessionBus
    from .frost import Touch
    from .kwin import KWin
    from .model import Job

    GLib.set_prgname("skytux")
    if len(sys.argv) != 2 or not Gtk.init_check(None)[0]:
        return 1
    server = sys.argv[1]
    words = WORDS[settings.language()]
    window = Gtk.Window(title=_TITLE, decorated=False, resizable=False)
    outside, _ = box.frame(window, _WIDTH)
    # Always the same size. Otherwise it would have to be moved with every change, while the server asks KWin things too.
    outside.set_size_request(_WIDTH, _HEIGHT)
    style = Gtk.CssProvider()
    style.load_from_data(_CSS)
    Gtk.StyleContext.add_provider_for_screen(window.get_screen(), style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
    row = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER)
    outside.pack_start(row, True, True, 0)
    penguin = box.penguin(Gtk, GdkPixbuf, GLib)
    row.pack_start(penguin, False, False, 0)
    text = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=1, no_show_all=True)
    text.get_style_context().add_class("doing")
    row.pack_start(text, True, True, 0)
    entry = Gtk.Entry(placeholder_text=words["hint"], max_length=4000, has_frame=False, no_show_all=True)
    row.pack_start(entry, True, True, 0)
    close = Gtk.Button(label="\u2715", tooltip_text=words["close"], can_focus=False, no_show_all=True)
    row.pack_end(close, False, False, 0)
    pencil = Gtk.Image.new_from_icon_name("document-edit-symbolic", Gtk.IconSize.MENU)
    pencil.set_no_show_all(True)
    pencil.set_margin_end(8)
    row.pack_end(pencil, False, False, 0)

    bus = SessionBus()
    shell = KWin(bus)
    now = {"app": "", "doing": "", "through": False, "open": False, "expect": False, "said": "", "hidden": False, "number": 0,
           "stopped": False, "lost": False}
    tries = []
    timer = []
    touch = []  # while the window is there
    rest = []  # since when there has been nothing to do
    written = [0, ""]  # when the text in the box last changed, and what it was

    def tell(**said):
        try:
            print(json.dumps(said), flush=True)
        except OSError:  # the server is gone
            Gtk.main_quit()

    def region():
        """Where clicks count: nowhere, on the penguin alone or on all of it."""
        whole = window.get_allocation()
        if now["through"] and not now["open"]:
            return []
        if now["open"] or now["doing"] or now["said"] or now["stopped"]:
            return [(0, 0, whole.width, whole.height)]
        return [((whole.width - _HEIGHT) // 2, 0, _HEIGHT, whole.height)]

    def draw():
        stopped = words["stopped"] if now["stopped"] else ""
        opened, doing = now["open"], now["said"] or stopped or now["doing"]
        entry.set_visible(opened)
        close.set_visible(opened)
        text.set_visible(bool(doing) and not opened)
        pencil.set_visible(bool(doing) and not opened and not now["said"] and not now["through"])
        bare = not opened and not doing
        row.set_halign(Gtk.Align.CENTER if bare else Gtk.Align.FILL)
        (outside.get_style_context().add_class if bare else outside.get_style_context().remove_class)("bare")
        app = "" if now["said"] or stopped else now["app"]
        text.set_markup("  ".join([*([f'<span foreground="#ffffff"><b>{GLib.markup_escape_text(app)}</b></span>'] if app else []),
                                   GLib.markup_escape_text(doing)]))
        shape()

    def shape(*_):
        """Only GTK's frames undo this, so it follows each of them."""
        if touch:
            touch[0].only(*region())

    def known():
        """Say that it is ready once the desktop has the new shape for clicks."""
        shape()
        window.set_title(THROUGH if now["through"] and not now["open"] else _TITLE)
        window.get_display().sync()
        tell(ready=now["number"])

    def place():
        if now["hidden"]:
            return False
        tries.append(1)
        try:
            done = shell.place(Job(1), False)
        except Stop:
            done = False
        if done or len(tries) >= 40:
            box.reveal(outside)
        if len(tries) < 12 or not done and len(tries) < 40:
            return True
        draw()
        known()
        return False

    def appear():
        now["hidden"] = now["lost"] = False
        tries.clear()
        outside.set_opacity(0)
        try:
            shell.place(Job(1), False)  # finds out which window has the keyboard, to give it back
        except Stop:
            pass  # it is only slow, and place tries again
        window.show_all()
        surface = window.get_window()
        touch[:] = [Touch(surface)]
        surface.get_frame_clock().connect("after-paint", shape)
        draw()
        GLib.timeout_add(15, place)

    def vanish():
        """Another window of SkyTux takes its place. The desktop passes the keyboard on by itself."""
        opened, now["open"] = now["open"], False
        draw()
        now["hidden"] = True
        touch.clear()
        window.hide()
        window.get_display().sync()
        if opened:
            tell(open=False)

    def shut():
        if not now["open"]:
            return
        now["open"] = False
        draw()
        shell._active = ""  # the window that had the keyboard when this one appeared may be long out of use
        try:
            shell.place(Job(1), False)  # gives the keyboard back
        except Stop:
            pass
        tell(open=False)

    def write(*_):
        if now["through"] or now["open"]:
            return False
        now["open"], now["said"] = True, ""
        written[:] = time.monotonic(), entry.get_text()
        tell(open=True)
        draw()
        window.present()
        entry.grab_focus_without_selecting()
        return True

    def quiet():
        timer.clear()
        now["said"] = ""
        draw()
        return False

    def send(*_):
        words_written = entry.get_text().strip()
        if not words_written:
            return
        entry.set_text("")
        now["said"] = words["sent" if now["expect"] else "kept"]
        # First the text, so that the server never sees it closed without one.
        tell(text=words_written)
        shut()
        if timer:
            GLib.source_remove(timer.pop())
        timer.append(GLib.timeout_add(3500, quiet))

    def heard(line):
        if line is None:
            Gtk.main_quit()
            return False
        said = json.loads(line)
        if said.get("hide"):
            now["number"], now["lost"] = said["number"], False
            vanish()
            tell(ready=now["number"])
            return False
        now.update(said)
        if "through" in said:
            if now["hidden"]:
                if now["through"] or said.get("show"):
                    appear()
                else:
                    tell(ready=now["number"])
                return False
            draw()
            known()
        elif not now["open"]:
            draw()
        return False

    def read():
        for line in sys.stdin:
            GLib.idle_add(heard, line)
        GLib.idle_add(heard, None)

    def look():
        if not now["hidden"] and _others(server):
            vanish()  # and with it an open box, or the keys of the other session could end up in there
            now["lost"] = True
        elif now["lost"] and now["expect"] and not _others(server):
            appear()  # the other one has ended, and this one still waits for the user
        if now["open"]:
            if entry.get_text() != written[1]:
                written[:] = time.monotonic(), entry.get_text()
            elif time.monotonic() - written[0] > (_PAUSE if written[1].strip() else _EMPTY):
                shut()  # the assistant waits for as long as it is open
        if any(now[name] for name in ("hidden", "through", "open", "expect", "stopped", "doing", "said")):
            rest.clear()
        elif not rest:
            rest.append(time.monotonic())
        elif time.monotonic() - rest[0] > _REST:
            vanish()
        return True

    def pressed(_window, event):
        if event.button == 3 and not now["through"] and not now["open"]:
            vanish()
            return True
        return event.button == 1 and write()

    window.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
    window.connect("button-press-event", pressed)
    window.connect("key-press-event", lambda _, event: event.keyval == Gdk.KEY_Escape and not shut())
    window.connect("delete-event", lambda *_: True)
    close.connect("clicked", lambda _: shut())
    entry.connect("activate", send)
    appear()
    GLib.timeout_add(100, look)
    threading.Thread(target=read, daemon=True).start()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
