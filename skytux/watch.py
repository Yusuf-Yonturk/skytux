"""A window in which the user can watch the work in the background. It only shows pictures and passes nothing on.

It runs as a process of its own, because the bar is found by its process and would otherwise be mixed up with it. It takes
its pictures from the hidden desktop itself, so it also goes on while the server waits for the assistant.
"""

import os
import subprocess
import sys
import threading

from . import settings
from .model import Job, Stop

_WORDS = {
    "en": {"title": "SkyTux in the background (only to watch)", "wait": "One moment"},
    "tr": {"title": "SkyTux arka planda (yalnız izleme)", "wait": "Bir saniye"},
}
_PAUSE = 120  # milliseconds between two pictures


def show(address):
    """Open the window for the desktop on this message bus. Returns its process."""
    return subprocess.Popen(
        [sys.executable, "-P", "-B", "-m", "skytux.watch", address], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True,
        env={**os.environ, "PYTHONPATH": os.path.dirname(os.path.dirname(os.path.abspath(__file__)))})


def main():
    import gi

    gi.require_version("GdkPixbuf", "2.0")
    gi.require_version("Gtk", "3.0")
    from gi.repository import GdkPixbuf, GLib, Gtk

    from .hidden import _SIZE, Pictures, _Bus

    GLib.set_prgname("skytux")
    if len(sys.argv) != 2 or not Gtk.init_check(None)[0]:
        return 1
    try:
        pictures = Pictures(_Bus(sys.argv[1]))
    except GLib.Error:
        return 1  # the work has just ended
    words = _WORDS[settings.language()]
    width, height = _SIZE
    window = Gtk.Window(title=words["title"], default_width=width // 2, default_height=height // 2)
    # Without the scrolling pane the window could not be made smaller than the picture in it.
    pane = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.EXTERNAL, vscrollbar_policy=Gtk.PolicyType.EXTERNAL)
    pane.set_size_request(240, 150)
    window.add(pane)
    stack = Gtk.Stack()
    pane.add(stack)
    stack.add(Gtk.Label(label=words["wait"]))
    view = Gtk.Image()
    stack.add(view)
    wanted = threading.Event()
    wanted.set()
    last = []

    def fit(*_):
        """As an icon, the picture is scaled for the monitor too, and so stays sharp."""
        room = pane.get_allocation()
        size = max(1, int(min(room.width, room.height * width / height)))
        if view.get_pixel_size() != size:
            view.set_pixel_size(size)

    def seen(*_):
        GLib.timeout_add(_PAUSE, lambda: wanted.set())
        return False

    def put(picture):
        if picture is None:
            Gtk.main_quit()
            return False
        if last != [picture]:
            last[:] = [picture]
            view.set_from_gicon(GdkPixbuf.Pixbuf.new_from_bytes(
                GLib.Bytes.new(picture), GdkPixbuf.Colorspace.RGB, False, 8, width, height, width * 3), Gtk.IconSize.DIALOG)
            stack.set_visible_child(view)
        # This comes with the next frame, and there is none while nobody can see the window. Then it takes no pictures.
        view.add_tick_callback(seen)
        return False

    def take():
        while True:
            wanted.wait()
            wanted.clear()
            try:
                picture = pictures.picture(Job(5), pointer=True).tobytes()
            except Stop:
                picture = None  # that desktop has ended
            GLib.idle_add(put, picture)

    pane.connect("size-allocate", lambda *_: GLib.idle_add(fit))
    window.connect("destroy", Gtk.main_quit)
    window.show_all()
    threading.Thread(target=take, daemon=True).start()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
