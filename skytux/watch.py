"""A window in which the user can watch the work in the background, and with its switch also take part in it.

It says "held" on its output when the user turns that on, and "free" when they turn it off. The assistant waits in between.

It runs as a process of its own, because the bar is found by its process and would otherwise be mixed up with it. It takes
its pictures from the hidden desktop itself, so it also goes on while the server waits for the assistant.
"""

import os
import subprocess
import sys
import threading
from functools import lru_cache
from types import SimpleNamespace

from . import settings
from .model import Job, Stop

_WORDS = {
    "en": {"title": "SkyTux in the background", "only": "Only watching", "mine": "You control it", "switch": "Take part", "wait": "One moment", "large": "Maximize",
           "close": "Close"},
    "tr": {"title": "SkyTux arka planda", "only": "Yalnız izleme", "mine": "Sen yönetiyorsun", "switch": "Müdahale et", "wait": "Bir saniye", "large": "Büyüt", "close": "Kapat"},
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
    box-shadow: inset 0 2px 2px rgba(255, 255, 255, 0.60), inset 0 -2px 3px rgba(255, 255, 255, 0.22); }
window.glass .tools { background: rgba(24, 28, 40, 0.94); border: 1px solid rgba(255, 255, 255, 0.28); border-radius: 18px;
    padding: 3px 3px 3px 12px; box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.35), 0 3px 8px rgba(0, 0, 0, 0.4); }
window.glass .tools label { color: #ffffff; font-size: 13px; margin-right: 6px; }
window.glass .tools button { color: #ffffff; background: rgba(255, 255, 255, 0.14); border: none; box-shadow: none; text-shadow: none;
    -gtk-icon-shadow: none; border-radius: 14px; min-width: 28px; min-height: 28px; padding: 0; margin: 0; }
window.glass .tools button:hover { background: rgba(255, 255, 255, 0.34); }
window.glass .tools switch { background: rgba(255, 255, 255, 0.22); border: none; border-radius: 11px; min-width: 38px; min-height: 22px;
    margin-right: 4px; box-shadow: none; font-size: 0; color: transparent; }
window.glass .tools switch:checked { background: #2f8cff; }
window.glass .tools switch slider { background: #ffffff; border: none; border-radius: 9px; min-width: 18px; min-height: 18px; margin: 2px;
    box-shadow: 0 1px 2px rgba(0, 0, 0, 0.4); }
/* While the user takes part, the rim is lit, so that nobody forgets it. */
window.glass.mine .shine { border-color: #5aa8ff; box-shadow: inset 0 0 0 3px rgba(47, 140, 255, 0.85), inset 0 2px 2px rgba(255, 255, 255, 0.6); }
window.glass .wait { color: #ffffff; }
"""
_ROUND = 26  # as in the style above
_RIM = 6  # so thin is the glass around the picture
_AROUND = 30  # room for the shadow. It is part of the window, because KWin 6.8 puts the blur of others in the wrong place.
_GRIP = 10  # so near to its edge the mouse changes its size
_PAUSE = 120  # milliseconds between two pictures
_QUICK = 30  # the same while the user takes part
_BUTTONS = {1: 272, 2: 274, 3: 273, 8: 275, 9: 276}  # GTK's numbers and those of the kernel


@lru_cache(maxsize=2)
def _rounded(width, height, radius):
    """The shape of the picture: opaque, with round corners."""
    from PIL import Image, ImageDraw

    shape = Image.new("L", (width * 2, height * 2))
    ImageDraw.Draw(shape).rounded_rectangle((0, 0, width * 2 - 1, height * 2 - 1), radius * 2, fill=255)
    return shape.resize((width, height), Image.Resampling.BOX)


@lru_cache(maxsize=2)
def _light(width, height):
    """What makes the picture bulge: light from above, and edges that turn away from it. Returns a color and how much of it.

    GTK could draw this over the picture, but it would do so again for each one, and not answer the mouse meanwhile.
    """
    from PIL import Image

    def between(value, *stops):
        for (start, low), (end, high) in zip(stops, stops[1:]):
            if value <= end:
                return low + (high - low) * (value - start) / (end - start)
        return stops[-1][1]

    small = 160, 100
    colors, amounts = [], []
    for row in range(small[1]):
        y = (row + 0.5) / small[1]
        above = between(y, (0, 0.10), (0.07, 0), (1, 0))
        below = between(y, (0, 0), (0.82, 0), (0.92, 0.12), (1, 0.34))
        for column in range(small[0]):
            x = (column + 0.5) / small[0]
            side = between(min(x, 1 - x), (0, 0.18), (0.05, 0), (0.5, 0))
            lamp = between(((x - 0.5) ** 2 * 4 + (y / 0.6) ** 2) ** 0.5, (0, 0.17), (0.45, 0.05), (0.75, 0), (2, 0))
            kept, white = 1 - side, 0
            for amount, light in ((below, 0), (above, 1), (lamp, 1)):
                kept, white = kept * (1 - amount), white * (1 - amount) + amount * light
            amounts.append(round(255 * (1 - kept)))
            colors.append(round(255 * white / (1 - kept)) if kept < 1 else 0)
    made = []
    for values in (colors, amounts):
        image = Image.new("L", small)
        image.putdata(values)
        made.append(image.resize((width, height), Image.Resampling.BICUBIC))
    return made[0].convert("RGB"), made[1]


def show(address, display):
    """Open the window for the desktop on this message bus and this display. Returns its process."""
    return subprocess.Popen(
        [sys.executable, "-P", "-B", "-m", "skytux.watch", address, display], stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, start_new_session=True,
        env={**os.environ, "PYTHONPATH": os.path.dirname(os.path.dirname(os.path.abspath(__file__)))})


def main():
    import gi

    gi.require_version("Gdk", "3.0")
    gi.require_version("GdkPixbuf", "2.0")
    gi.require_version("Gtk", "3.0")
    from PIL import Image
    from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk

    from . import box
    from .frost import Frost
    from .kwin import KWin
    from .hidden import _SIZE, Hands, Pictures, _Bus

    GLib.set_prgname("skytux")
    if len(sys.argv) != 3 or not Gtk.init_check(None)[0]:
        return 1
    try:
        bus = _Bus(sys.argv[1])
        pictures = Pictures(bus)
    except GLib.Error:
        return 1  # the work has just ended
    words = _WORDS[settings.language()]
    width, height = _SIZE
    box.register()
    monitor = Gdk.Display.get_default().get_monitor(0).get_geometry()
    large = int(min(monitor.width * 0.58, monitor.height * 0.7 * width / height))
    window = Gtk.Window(title=words["title"], default_width=large + 2 * (_RIM + _AROUND),
                        default_height=large * height // width + 2 * (_RIM + _AROUND))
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
    says = Gtk.Label(label=words["only"])
    row.add(says)
    switch = Gtk.Switch(tooltip_text=words["switch"], can_focus=False, valign=Gtk.Align.CENTER)
    row.add(switch)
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
    mine = threading.Event()  # set while the user takes part. Then their own mouse is enough.
    pixels = [width]  # how many the picture has across on the monitor

    def fit(*_):
        """Make the picture as large as the window allows, and lay the glass closely around it."""
        room = window.get_allocation()
        frame = 2 * (_AROUND + _RIM)
        size = max(1, int(min(room.width - frame, (room.height - frame) * width / height)))
        across = (room.width - size) // 2 - _RIM
        down = (room.height - round(size * height / width)) // 2 - _RIM
        if view.get_pixel_size() != size:
            view.set_pixel_size(size)  # as an icon it can have more pixels than that, and so stays sharp
        pixels[0] = size * view.get_scale_factor()
        for layer in (glass, shine):
            for side, space in (("start", across), ("end", across), ("top", down), ("bottom", down)):
                layer.set_property("margin-" + side, space)
        # Both stick out of the glass, so that they cover nothing of the picture.
        for layer, side, further, up in ((penguin, "start", -16, 16), (tools, "end", _ROUND, _AROUND)):
            layer.set_property("margin-" + side, max(0, across + further))
            layer.set_property("margin-top", max(0, down - up))

    def seen(*_):
        GLib.timeout_add(_QUICK if switch.get_active() else _PAUSE, lambda: wanted.set())
        return False

    def put(picture):
        if picture is None:
            Gtk.main_quit()
            return False
        if picture:
            data, across, down = picture
            view.set_from_gicon(GdkPixbuf.Pixbuf.new_from_bytes(
                GLib.Bytes.new(data), GdkPixbuf.Colorspace.RGB, True, 8, across, down, across * 4), Gtk.IconSize.DIALOG)
            if stack.get_visible_child() is not view:
                stack.set_visible_child(view)
                glaze()
        # This comes with the next frame, and there is none while nobody can see the window. Then it takes no pictures.
        view.add_tick_callback(seen)
        return False

    def there():
        """The services on the bus of that desktop, or none if it has ended."""
        try:
            return bus.names()
        except GLib.Error as error:
            return ["org.kde.KWin"] if error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.TIMED_OUT) else []

    def take():
        last = None
        while True:
            wanted.wait()
            wanted.clear()
            try:
                picture = pictures.picture(Job(5), pointer=not mine.is_set())
                seen = picture.tobytes(), pixels[0]
                if seen == last:
                    picture = ()
                else:
                    last, size = seen, (pixels[0], round(pixels[0] * height / width))
                    # GTK would do this too, but takes much longer, and the window would not answer meanwhile.
                    picture = picture.resize(size, Image.Resampling.BILINEAR)
                    light, amount = _light(*size)
                    picture.paste(light, None, amount)
                    picture.putalpha(_rounded(*size, (_ROUND - _RIM) * size[0] // max(1, view.get_pixel_size())))
                    picture = picture.tobytes(), *size
            except Stop:
                if "org.kde.KWin" in there():
                    wanted.wait(0.5)
                    wanted.set()  # it is only slow
                    continue
                picture = None
            GLib.idle_add(put, picture)

    frost = []

    def glaze(*_):
        """Tell the desktop where the glass is."""
        room, place = glass.get_allocation(), glass.translate_coordinates(window, 0, 0)
        if frost and place:
            frost[0].shape(*place, room.width, room.height, _ROUND, _RIM + 1)
            GLib.timeout_add(100, solid)  # after GTK has said its own
        return False

    def solid():
        place, size = glass.translate_coordinates(window, 0, 0), view.get_pixel_size()
        if stack.get_visible_child() is view and place and size > 4 * _ROUND:
            frost[0].solid(place[0] + _RIM + 1, place[1] + _RIM + 1, size - 2, round(size * height / width) - 2, _ROUND)
        return False

    def shown(*_):
        try:
            frost.append(Frost(window.get_window()))
        except Stop:
            return
        window.get_style_context().add_class("frosted")
        glaze()

    hands = Hands(SimpleNamespace(display=sys.argv[2], running=True, close=lambda: None))
    held = {}  # the keys and buttons that the user has down on that desktop, with what lets go of them

    def do(action, *arguments):
        try:
            hands.connect(Job(2))
            action(*arguments, Job(2))
        except Stop:
            pass  # that desktop has ended, and the next picture finds out

    def let_go(*_):
        for name in list(held):
            do(*held.pop(name))
        return False

    def switched(*_):
        on = switch.get_active()
        (mine.set if on else mine.clear)()
        let_go()
        says.set_text(words["mine" if on else "only"])
        (window.get_style_context().add_class if on else window.get_style_context().remove_class)("mine")
        try:
            print("held" if on else "free", flush=True)
        except OSError:
            window.destroy()  # the bar is gone, and with it the work

    def where(event, widget):
        """Where the mouse is in this part of the window."""
        spot, inside = event.window, (event.x, event.y)
        while spot != window.get_window():
            inside = spot.coords_to_parent(*inside)
            spot = spot.get_effective_parent()
        start = widget.translate_coordinates(window, 0, 0)
        return inside[0] - start[0], inside[1] - start[1]

    def aim(event):
        """Take the hidden mouse to where the user's is. Returns False if that is not in the picture."""
        x, y = where(event, glass)
        scale = width / view.get_pixel_size()
        x, y = (x - _RIM) * scale, (y - _RIM) * scale
        inside = 0 <= x < width and 0 <= y < height
        if inside or held:  # a drag may leave the picture
            do(hands.move, (min(max(x, 0), width - 1), min(max(y, 0), height - 1)))
        return inside

    def on_tools(event):
        return Gtk.get_event_widget(event).is_ancestor(tools)

    def on_penguin(event):
        x, y = where(event, penguin)
        return 0 <= x < 38 and 0 <= y < 38

    def turn(_, event):
        if not mine.is_set() or on_tools(event):
            return False
        if aim(event):
            _, across, down = event.get_scroll_deltas()
            if event.direction != Gdk.ScrollDirection.SMOOTH:
                across, down = {"UP": (0, -1), "DOWN": (0, 1), "LEFT": (-1, 0), "RIGHT": (1, 0)}[
                    event.direction.value_nick.upper()]
            for axis, steps in ((0, down), (1, across)):
                if steps:
                    do(hands.axis, axis, steps * KWin.wheel)
        return True

    def key(_, event):
        if not mine.is_set():
            return False
        code = event.hardware_keycode - 8  # what X11 adds to the kernel's number
        name = "key", code
        if event.type == Gdk.EventType.KEY_PRESS:
            if name not in held:  # that desktop repeats a held key itself
                held[name] = hands.press, code, 0
                do(hands.press, code, 1)
        elif name in held:
            do(*held.pop(name))
        return True

    def release(_, event):
        name = "button", event.button
        if name not in held:
            return False
        aim(event)
        do(*held.pop(name))
        return True

    def edge(event):
        """The edge or corner of the glass that is under the mouse, "" for the picture and None for what is around the glass."""
        x, y = where(event, glass)
        room, grip = glass.get_allocation(), _RIM if mine.is_set() else _GRIP
        width, height = room.width, room.height
        if not (-4 <= x < width + 4 and -4 <= y < height + 4):
            return None
        if window.is_maximized():
            return ""
        across = "WEST" if x < grip else "EAST" if x >= width - grip else ""
        down = "NORTH" if y < grip else "SOUTH" if y >= height - grip else ""
        return "_".join(filter(None, (down, across)))

    def press(_, event):
        if on_tools(event):
            return False
        name = edge(event)
        if on_penguin(event) and event.button == 1:
            if event.type == Gdk.EventType.BUTTON_PRESS:
                window.begin_move_drag(event.button, int(event.x_root), int(event.y_root), event.time)
            return True
        if mine.is_set() and name == "":
            if event.type == Gdk.EventType.BUTTON_PRESS and event.button in _BUTTONS and aim(event):
                held["button", event.button] = hands.button, _BUTTONS[event.button], 0
                do(hands.button, _BUTTONS[event.button], 1)
            return True
        if name is None or event.button != 1:
            return False
        if event.type == Gdk.EventType.DOUBLE_BUTTON_PRESS:
            enlarge()
        elif event.type == Gdk.EventType.BUTTON_PRESS:
            place = event.button, int(event.x_root), int(event.y_root), event.time
            if name:
                window.begin_resize_drag(getattr(Gdk.WindowEdge, name), *place)
            else:  # while nothing in the picture can be pressed, all of it moves the window
                window.begin_move_drag(*place)
        return True

    def move(_, event):
        name = edge(event)
        short = "".join(part[0] for part in name.split("_")).lower() + "-resize" if name else "default"
        window.get_window().set_cursor(Gdk.Cursor.new_from_name(window.get_display(), short))
        tools.set_reveal_child(True)
        if mine.is_set() and not on_tools(event):
            aim(event)
        return False

    def leave(_, event):
        if event.detail != Gdk.NotifyType.INFERIOR and not mine.is_set():
            tools.set_reveal_child(False)
        return False

    masks = Gdk.EventMask
    window.add_events(masks.BUTTON_PRESS_MASK | masks.BUTTON_RELEASE_MASK | masks.POINTER_MOTION_MASK | masks.LEAVE_NOTIFY_MASK
                      | masks.SCROLL_MASK | masks.SMOOTH_SCROLL_MASK | masks.KEY_PRESS_MASK | masks.KEY_RELEASE_MASK)
    pane.connect("scroll-event", turn)  # before it tries to scroll the picture
    window.connect("button-release-event", release)
    window.connect("key-press-event", key)
    window.connect("key-release-event", key)
    window.connect("focus-out-event", let_go)
    switch.connect("notify::active", switched)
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
