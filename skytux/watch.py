"""A window in which the user can watch the work in the background, and with its switch also take part in it.

It says "held" on its output when the user turns that on, and "free" when they turn it off. The assistant waits in between.

It runs as a process of its own, because the bar is found by its process and would otherwise be mixed up with it. It takes
its pictures from the hidden desktop itself, so it also goes on while the server waits for the assistant.
"""

import os
import queue
import subprocess
import sys
import threading
import time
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
/* Only the rim, because the picture is on a layer below this. */
window.glass .pane { border-radius: 26px; background: transparent; border: 6px solid;
    border-color: rgb(104, 130, 176) rgb(64, 80, 114) rgb(74, 98, 144) rgb(84, 106, 148);
    box-shadow: 0 2px 4px rgba(0, 0, 0, 0.45), 0 7px 15px rgba(0, 0, 0, 0.60); }
/* Only where the desktop blurs what is behind it. */
window.glass.frosted .pane {
    border-color: rgba(200, 220, 255, 0.42) rgba(130, 160, 215, 0.24) rgba(165, 195, 250, 0.34) rgba(150, 180, 235, 0.30); }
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
_PAUSE = 0.1  # seconds between two pictures
_QUICK = 0.03  # the same while the user takes part
_LIT = 1.5  # seconds for which the light stays after the assistant has moved the mouse
_WAVE = 0.62  # seconds that a press spreads for
_ORANGE = 255, 122, 0  # as on the user's own desktop
_BUTTONS = {1: 272, 2: 274, 3: 273, 8: 275, 9: 276}  # GTK's numbers and those of the kernel


@lru_cache(maxsize=2)
def _corner(radius):
    """How much there is of each pixel in the corner at the top left."""
    from PIL import Image, ImageDraw

    disc = Image.new("L", (radius * 8, radius * 8))
    ImageDraw.Draw(disc).ellipse((0, 0, radius * 16, radius * 16), fill=255)
    return disc.resize((radius, radius), Image.Resampling.BOX)


@lru_cache(maxsize=1)
def _lamp(radius=52):
    """The light around the assistant's mouse."""
    from PIL import Image

    small = Image.new("L", (radius, radius))
    small.putdata([round(150 * max(0, 1 - far) ** 1.6) for row in range(radius) for column in range(radius)
                   for far in [((column - radius / 2 + 0.5) ** 2 + (row - radius / 2 + 0.5) ** 2) ** 0.5 / (radius / 2)]])
    return small.resize((2 * radius, 2 * radius), Image.Resampling.BICUBIC)


def _ring(part):
    """The wave of a press, when this part of its time has passed."""
    from PIL import Image, ImageDraw

    radius = 6 + 44 * (1 - (1 - part) ** 3)
    size = 104
    ring = Image.new("L", (size * 2, size * 2))
    ImageDraw.Draw(ring).ellipse([size + sign * radius * 2 for sign in (-1, -1, 1, 1)], fill=round(70 * (1 - part * part)),
                                 outline=round(255 * (1 - part * part)), width=8)
    return ring.resize((size, size), Image.Resampling.BOX)


def _around(boxes):
    """The smallest box that has all of these in it."""
    left, top, right, bottom = zip(*boxes)
    return min(left), min(top), max(right), max(bottom)


def _within(box, size):
    """The part of the box that is in a picture of this size, or None."""
    left, top, right, bottom = max(0, box[0]), max(0, box[1]), min(size[0], box[2]), min(size[1], box[3])
    return (left, top, right, bottom) if left < right and top < bottom else None


class Painter:
    """Makes what the layer shows: the last picture of the hidden desktop, with the light on the glass and on the mouse."""

    def __init__(self, size):
        from PIL import Image

        self.size = size
        self._plain = None  # the last picture as it came
        self._lit = Image.new("RGBA", size)
        self._done = Image.new("RGBA", size)  # the same with the marks, but still with sharp corners
        self._marks = []  # where the light and the waves were drawn the last time
        self._drawn = []  # and what they were
        self._radius = 0

    def take(self, picture, radius):
        """A new picture. Returns the part that has changed, or None."""
        from PIL import ImageChops

        if self._plain is None or radius != self._radius:
            changed = 0, 0, *self.size
        else:
            changed = ImageChops.difference(self._plain, picture).getbbox()
        if changed:
            light, amount = _light(*self.size)
            part = picture.crop(changed)
            part.paste(light.crop(changed), None, amount.crop(changed))
            self._lit.paste(part.convert("RGBA"), changed)
        self._plain, self._radius = picture, radius
        return changed

    def marks(self, track, now):
        """The light and the wave that belong on the picture now: where, and how much of the color."""
        x, y, moved, down_x, down_y, pressed = track
        made = []
        left = _LIT - (now - moved)
        if left > 0:
            lamp = _lamp()
            made.append((x, y, lamp if left > 0.4 else lamp.point(lambda value: round(value * left / 0.4))))
        if 0 <= now - pressed < _WAVE:
            made.append((down_x, down_y, _ring((now - pressed) / _WAVE)))
        return made

    def paint(self, changed, marks):
        """Draws the marks, and returns the part that is new, or None if nothing is."""
        from PIL import Image

        if not changed and marks == self._drawn:
            return None
        self._drawn = marks
        boxes = []
        for x, y, mask in marks:
            left, top = round(x) - mask.width // 2, round(y) - mask.height // 2
            boxes.append((left, top, left + mask.width, top + mask.height))
        old, self._marks = self._marks, boxes
        parts = [part for part in (_within(box, self.size) for box in (changed, *old, *boxes) if box) if part]
        if not parts:
            return None
        for part in parts:
            self._done.paste(self._lit.crop(part), part)
        for (_, _, mask), box in zip(marks, boxes):
            self._done.paste(Image.new("RGBA", mask.size, (*_ORANGE, 255)), box, mask)
        return _around(parts)

    def part(self, box):
        """This part as bytes: blue, green, red and alpha, with the round corners cut out.

        The color goes there too, because the desktop wants it multiplied by the alpha."""
        from PIL import Image

        made = self._done.crop(box)
        width, height = self.size
        radius, turn = self._radius, Image.Transpose
        disc = _corner(radius)
        for left, top, corner in ((0, 0, disc), (width - radius, 0, disc.transpose(turn.FLIP_LEFT_RIGHT)),
                                  (0, height - radius, disc.transpose(turn.FLIP_TOP_BOTTOM)),
                                  (width - radius, height - radius, disc.transpose(turn.ROTATE_180))):
            if left < box[2] and top < box[3] and left + radius > box[0] and top + radius > box[1]:
                mask = Image.new("L", made.size, 255)
                mask.paste(corner, (left - box[0], top - box[1]))
                made = Image.composite(made, Image.new("RGBA", made.size), mask)
        return made.tobytes("raw", "BGRA")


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
    from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk

    from . import box
    from .frost import Frost, Layer
    from .kwin import KWin
    from .hidden import _SIZE, Hands, Pictures, Track, _Bus

    GLib.set_prgname("skytux")
    if len(sys.argv) != 3 or not Gtk.init_check(None)[0]:
        return 1
    try:
        bus = _Bus(sys.argv[1])
        pictures, track = Pictures(bus), Track(os.path.dirname(os.path.dirname(sys.argv[2])))
    except (GLib.Error, OSError):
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
    glass.set_size_request(260, 160)
    wait = Gtk.Label(label=words["wait"])
    wait.get_style_context().add_class("wait")
    glass.pack_start(wait, True, True, 0)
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
    mine = threading.Event()  # set while the user takes part. Then their own mouse is enough.
    painter = Painter(_SIZE)
    layer = []  # once the window is there
    across = [0]  # how wide the picture is in the window
    seen = threading.Event()  # set when the last picture has been on the screen
    asked = []

    def fit(*_):
        """Make the picture as large as the window allows, and lay the glass closely around it."""
        room = window.get_allocation()
        frame = 2 * (_AROUND + _RIM)
        size = max(1, int(min(room.width - frame, (room.height - frame) * width / height)))
        left = (room.width - size) // 2 - _RIM
        top = (room.height - round(size * height / width)) // 2 - _RIM
        if asked == [(left, top, size)]:
            return False
        asked[:] = [(left, top, size)]
        across[0] = size
        for part in (glass, shine):
            for side, space in (("start", left), ("end", left), ("top", top), ("bottom", top)):
                part.set_property("margin-" + side, space)
        # Both stick out of the glass, so that they cover nothing of the picture.
        for part, side, further, up in ((penguin, "start", -16, 16), (tools, "end", _ROUND, _AROUND)):
            part.set_property("margin-" + side, max(0, left + further))
            part.set_property("margin-top", max(0, top - up))
        if layer:
            layer[0].place(left + _RIM, top + _RIM, size, round(size * height / width), _ROUND - _RIM)
            if frost:
                frost[0].shape(left, top, size + 2 * _RIM, round(size * height / width) + 2 * _RIM, _ROUND, _RIM + 1)
        return False

    def shown_once(*_):
        seen.set()
        return False

    def next_frame():
        """Tell the painter when the window is drawn again, which it is not while nobody can see it."""
        penguin.add_tick_callback(shown_once)
        penguin.queue_draw()
        return False

    def there():
        """The services on the bus of that desktop, or none if it has ended."""
        try:
            return bus.names()
        except GLib.Error as error:
            return ["org.kde.KWin"] if error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.TIMED_OUT) else []

    def work():
        """Runs in a thread of its own, so that the window always answers the mouse."""
        due, first, looked = 0, True, 0
        while True:
            changed, now = None, time.monotonic()
            if now >= due:
                try:
                    picture = pictures.picture(Job(5), pointer=not mine.is_set())
                except Stop:
                    if "org.kde.KWin" in there():
                        time.sleep(0.5)
                        continue  # it is only slow
                    GLib.idle_add(Gtk.main_quit)
                    return
                changed = painter.take(picture, max(1, round((_ROUND - _RIM) * width / max(1, across[0]))))
                due = now + (_QUICK if mine.is_set() else _PAUSE)
            marks = [] if mine.is_set() else painter.marks(track.read(), time.monotonic())
            if new := painter.paint(changed, marks):
                layer[0].show(painter.part, new)
                if first:
                    first = False
                    GLib.idle_add(wait.hide)
                if time.monotonic() - looked < 0.5:
                    seen.set()  # not each time, because GTK then draws the window again
                else:
                    seen.clear()
                    GLib.idle_add(next_frame)
                    looked = time.monotonic()
                while not seen.wait(2):  # nobody can see the window
                    if "org.kde.KWin" not in there():
                        GLib.idle_add(Gtk.main_quit)
                        return
            left = due - time.monotonic()
            if left > 0:
                time.sleep(min(left, 0.016 if marks else 0.03))

    frost = []

    def shown(*_):
        try:
            layer.append(Layer(window.get_window(), *_SIZE))
        except Stop:
            Gtk.main_quit()
            return
        try:
            frost.append(Frost(window.get_window()))
            window.get_style_context().add_class("frosted")
        except Stop:
            pass  # then the rim is not see-through
        asked.clear()
        fit()
        threading.Thread(target=work, daemon=True).start()

    hands = Hands(SimpleNamespace(display=sys.argv[2], running=True, close=lambda: None))
    cursor = []  # the shape of the user's mouse
    held = {}  # the keys and buttons that the user has down on that desktop, with what lets go of them

    orders = queue.SimpleQueue()

    def do(action, *arguments):
        orders.put((action, arguments))

    def obey():
        """Runs in a thread too. The hidden desktop may be slow to answer, and the user's mouse must not wait for it."""
        action, arguments = orders.get()
        while True:
            following = None
            if action == hands.move:
                try:
                    following = orders.get_nowait()
                except queue.Empty:
                    pass
                if following and following[0] == hands.move:
                    action, arguments = following  # only where it is now matters
                    continue
            try:
                hands.connect(Job(2))
                action(*arguments, Job(2))
            except Stop:
                pass  # that desktop has ended, and the next picture finds out
            action, arguments = following or orders.get()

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
        scale = width / across[0]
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
        if cursor != [short]:
            cursor[:] = [short]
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
    window.connect("scroll-event", turn)
    window.connect("button-release-event", release)
    window.connect("key-press-event", key)
    window.connect("key-release-event", key)
    window.connect("focus-out-event", let_go)
    switch.connect("notify::active", switched)
    window.connect("button-press-event", press)
    window.connect("motion-notify-event", move)
    window.connect("leave-notify-event", leave)
    window.connect("map", shown)
    window.connect("size-allocate", lambda *_: GLib.idle_add(fit))
    window.connect("destroy", Gtk.main_quit)
    threading.Thread(target=obey, daemon=True).start()
    window.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
