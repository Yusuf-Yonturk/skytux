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
    "en": {"title": "SkyTux in the background", "only": "Only to watch", "wait": "One moment", "large": "Maximize",
           "close": "Close"},
    "tr": {"title": "SkyTux arka planda", "only": "Yalnız izleme", "wait": "Bir saniye", "large": "Büyüt", "close": "Kapat"},
}
# A thin pane of glass that bulges out of the screen: what is behind it shines through the rim, light falls on it from above,
# and it throws a shadow on what is below.
_CSS = b"""
window.glass, window.glass decoration { background: transparent; border: none; box-shadow: none; margin: 0; }
window.glass scrolledwindow, window.glass viewport, window.glass stack { background: transparent; border: none; }
window.glass .pane { border-radius: 26px;
    background-image: linear-gradient(165deg, rgb(96, 124, 172), rgb(48, 60, 86) 45%, rgb(40, 50, 74) 65%, rgb(80, 108, 158));
    box-shadow: 0 2px 4px rgba(0, 0, 0, 0.45), 0 7px 15px rgba(0, 0, 0, 0.60); }
/* Only where the desktop blurs what is behind it. Otherwise that would be hard to read. */
window.glass.frosted .pane {
    background-image: linear-gradient(165deg, rgba(190, 215, 255, 0.42), rgba(120, 150, 205, 0.20) 45%, rgba(90, 120, 180, 0.20) 65%,
                                      rgba(170, 200, 255, 0.38)); }
window.glass .shine { border-radius: 26px; border: 1px solid rgba(255, 255, 255, 0.35);
    background-image: radial-gradient(ellipse farthest-side at 50% 0%, rgba(255, 255, 255, 0.17), rgba(255, 255, 255, 0.05) 45%,
                                      rgba(255, 255, 255, 0) 46%, rgba(255, 255, 255, 0)),
                      linear-gradient(to bottom, rgba(255, 255, 255, 0.10), rgba(255, 255, 255, 0) 7%, rgba(0, 0, 0, 0) 82%,
                                      rgba(0, 0, 0, 0.12) 92%, rgba(0, 0, 0, 0.34)),
                      linear-gradient(to right, rgba(0, 0, 0, 0.18), rgba(0, 0, 0, 0) 5%, rgba(0, 0, 0, 0) 95%, rgba(0, 0, 0, 0.18));
    background-size: 100% 60%, 100% 100%, 100% 100%; background-repeat: no-repeat;
    /* Wide shadows in here would look the same, but take twice the time to draw. */
    box-shadow: inset 0 2px 2px rgba(255, 255, 255, 0.60), inset 0 -2px 3px rgba(255, 255, 255, 0.22); }
window.glass .tools { background: rgba(24, 28, 40, 0.72); border: 1px solid rgba(255, 255, 255, 0.28); border-radius: 18px;
    padding: 3px 3px 3px 12px; box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.35), 0 3px 8px rgba(0, 0, 0, 0.4); }
window.glass .tools label { color: #ffffff; font-size: 13px; margin-right: 6px; }
window.glass .tools button { color: #ffffff; background: rgba(255, 255, 255, 0.14); border: none; box-shadow: none; text-shadow: none;
    -gtk-icon-shadow: none; border-radius: 14px; min-width: 28px; min-height: 28px; padding: 0; margin: 0; }
window.glass .tools button:hover { background: rgba(255, 255, 255, 0.34); }
window.glass .wait { color: #ffffff; }
"""
_ROUND = 26  # as in the style above
_RIM = 6  # so thin is the glass around the picture
_AROUND = 30  # room for the shadow. It is part of the window, because KWin 6.8 puts the blur of others in the wrong place.
_GRIP = 10  # so near to its edge the mouse changes its size
_PAUSE = 120  # milliseconds between two pictures


def _rounded(width, height, radius):
    """The shape of the picture: opaque, with round corners."""
    from PIL import Image, ImageDraw

    shape = Image.new("L", (width * 2, height * 2))
    ImageDraw.Draw(shape).rounded_rectangle((0, 0, width * 2 - 1, height * 2 - 1), radius * 2, fill=255)
    return shape.resize((width, height), Image.Resampling.BOX)


def show(address):
    """Open the window for the desktop on this message bus. Returns its process."""
    return subprocess.Popen(
        [sys.executable, "-P", "-B", "-m", "skytux.watch", address], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True,
        env={**os.environ, "PYTHONPATH": os.path.dirname(os.path.dirname(os.path.abspath(__file__)))})


def main():
    import gi

    gi.require_version("Gdk", "3.0")
    gi.require_version("GdkPixbuf", "2.0")
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gdk, GdkPixbuf, GLib, Gtk

    from . import box
    from .frost import Frost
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
    box.register()
    window = Gtk.Window(title=words["title"], default_width=width // 2 + 2 * (_RIM + _AROUND),
                        default_height=height // 2 + 2 * (_RIM + _AROUND))
    window.get_style_context().add_class("glass")
    window.set_titlebar(Gtk.Fixed(no_show_all=True))  # or KWin would put its own title bar on it
    screen = window.get_screen()
    if screen.get_rgba_visual() is not None:
        window.set_visual(screen.get_rgba_visual())
    style = Gtk.CssProvider()
    style.load_from_data(_CSS)
    Gtk.StyleContext.add_provider_for_screen(screen, style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    layers = Gtk.Overlay()
    window.add(layers)
    glass = Gtk.Box()
    glass.get_style_context().add_class("pane")
    layers.add(glass)
    # Without the scrolling pane the window could not be made smaller than the picture in it.
    pane = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.EXTERNAL, vscrollbar_policy=Gtk.PolicyType.EXTERNAL, margin=_RIM)
    pane.set_size_request(260, 160)
    glass.pack_start(pane, True, True, 0)
    shine = Gtk.Box()
    shine.get_style_context().add_class("shine")
    # The penguin sits on the corner, in front of the glass.
    penguin = box.penguin(Gtk, GdkPixbuf, GLib, blue=True, size=38)
    penguin.set_halign(Gtk.Align.START)
    penguin.set_valign(Gtk.Align.START)
    row = Gtk.Box(spacing=4)
    row.get_style_context().add_class("tools")
    row.add(Gtk.Label(label=words["only"]))
    tools = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.CROSSFADE, halign=Gtk.Align.END, valign=Gtk.Align.START)
    tools.add(row)

    def button(icon, name, action):
        made = Gtk.Button(tooltip_text=words[name], can_focus=False, valign=Gtk.Align.CENTER)
        made.add(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.MENU))
        made.connect("clicked", lambda _: action())
        row.add(made)

    def enlarge():
        if window.is_maximized():
            window.unmaximize()
        else:
            window.maximize()

    button("window-maximize-symbolic", "large", enlarge)
    button("window-close-symbolic", "close", window.close)
    for layer in (shine, penguin, tools):
        layers.add_overlay(layer)
        layers.set_overlay_pass_through(layer, layer is not tools)
    stack = Gtk.Stack()
    pane.add(stack)
    wait = Gtk.Label(label=words["wait"])
    wait.get_style_context().add_class("wait")
    stack.add(wait)
    view = Gtk.Image()
    stack.add(view)
    wanted = threading.Event()
    wanted.set()
    last = []
    shape = _rounded(width, height, 2 * (_ROUND - _RIM))

    def fit(*_):
        """Make the picture as large as the window allows, and lay the glass closely around it."""
        room = window.get_allocation()
        around = 0 if window.is_maximized() else _AROUND
        size = max(1, int(min(room.width - 2 * (around + _RIM), (room.height - 2 * (around + _RIM)) * width / height)))
        across = (room.width - size) // 2 - _RIM
        down = (room.height - round(size * height / width)) // 2 - _RIM
        if view.get_pixel_size() != size:
            view.set_pixel_size(size)  # as an icon it is scaled for the monitor too, and so stays sharp
        for layer in (glass, shine):
            for side, space in (("start", across), ("end", across), ("top", down), ("bottom", down)):
                layer.set_property("margin-" + side, space)
        for layer, side, further in ((penguin, "start", -16), (tools, "end", _RIM + 8)):
            layer.set_property("margin-" + side, max(0, across + further))
            layer.set_property("margin-top", max(0, down + further))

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
                GLib.Bytes.new(picture), GdkPixbuf.Colorspace.RGB, True, 8, width, height, width * 4), Gtk.IconSize.DIALOG)
            stack.set_visible_child(view)
        # This comes with the next frame, and there is none while nobody can see the window. Then it takes no pictures.
        view.add_tick_callback(seen)
        return False

    def take():
        while True:
            wanted.wait()
            wanted.clear()
            try:
                picture = pictures.picture(Job(5), pointer=True)
                picture.putalpha(shape)
                picture = picture.tobytes()
            except Stop:
                picture = None  # that desktop has ended
            GLib.idle_add(put, picture)

    frost = []

    def glaze(*_):
        """Tell the desktop where the glass is."""
        room, place = glass.get_allocation(), glass.translate_coordinates(window, 0, 0)
        if frost and place:
            frost[0].shape(*place, room.width, room.height, _ROUND)
        return False

    def shown(*_):
        try:
            frost.append(Frost(window.get_window()))
        except Stop:
            return
        window.get_style_context().add_class("frosted")
        glaze()

    def edge(event):
        """The edge or corner of the glass that is under the mouse, "" for the picture and None for what is around the glass."""
        spot, inside = event.window, (event.x, event.y)
        while spot != window.get_window():
            inside = spot.coords_to_parent(*inside)
            spot = spot.get_effective_parent()
        room, place = glass.get_allocation(), glass.translate_coordinates(window, 0, 0)
        x, y, width, height = inside[0] - place[0], inside[1] - place[1], room.width, room.height
        if not (-4 <= x < width + 4 and -4 <= y < height + 4):
            return None
        if window.is_maximized():
            return ""
        across = "WEST" if x < _GRIP else "EAST" if x >= width - _GRIP else ""
        down = "NORTH" if y < _GRIP else "SOUTH" if y >= height - _GRIP else ""
        return "_".join(filter(None, (down, across)))

    def press(_, event):
        name = edge(event)
        if name is None or event.button != 1:
            return False
        if event.type == Gdk.EventType.DOUBLE_BUTTON_PRESS:
            enlarge()
        elif event.type == Gdk.EventType.BUTTON_PRESS:
            place = event.button, int(event.x_root), int(event.y_root), event.time
            if name:
                window.begin_resize_drag(getattr(Gdk.WindowEdge, name), *place)
            else:  # nothing in the picture can be pressed, so all of it moves the window
                window.begin_move_drag(*place)
        return True

    def move(_, event):
        name = edge(event)
        short = "".join(part[0] for part in name.split("_")).lower() + "-resize" if name else "default"
        window.get_window().set_cursor(Gdk.Cursor.new_from_name(window.get_display(), short))
        tools.set_reveal_child(name is not None)
        return False

    def leave(_, event):
        if event.detail != Gdk.NotifyType.INFERIOR:
            tools.set_reveal_child(False)
        return False

    window.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.LEAVE_NOTIFY_MASK)
    window.connect("button-press-event", press)
    window.connect("motion-notify-event", move)
    window.connect("leave-notify-event", leave)
    window.connect("map", shown)
    window.connect_after("size-allocate", glaze)
    window.connect("size-allocate", lambda *_: GLib.idle_add(fit))
    window.connect("destroy", Gtk.main_quit)
    window.show_all()
    threading.Thread(target=take, daemon=True).start()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
