"""Hyprland: windows over its command socket, pictures from grim, input through a virtual mouse and keyboard.

Hyprland's desktop portal shares the screen but not the mouse and keyboard, so none of this goes through the portal.
"""

import io
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import time

from .halo import Halo, take_keyboard
from .model import Job, Rect, Scene, Stop, Window
from .policy import chord
from .wayland import Wayland, fixed, shared, uints

_LOST = "The desktop session was lost. Try again."


class Socket:
    """The socket that hyprctl uses."""

    def __init__(self):
        runtime, signature = os.environ.get("XDG_RUNTIME_DIR"), os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
        if not runtime or not signature or "/" in signature:
            raise Stop("Hyprland is not running.")
        folder = os.path.join(runtime, "hypr", signature)
        self._path = os.path.join(folder, ".socket.sock")
        try:
            with open(os.path.join(folder, "hyprland.lock"), encoding="utf-8") as file:
                self.display = os.path.join(runtime, file.read().split("\n")[1].strip())
        except (OSError, IndexError, ValueError):
            raise Stop("Hyprland is not running.") from None

    def ask(self, command, job=None):
        if job is not None:
            job.check()
        limit = 2 if job is None else max(0.01, min(2, job.left))
        until = time.monotonic() + limit
        answer = b""
        try:
            with socket.socket(socket.AF_UNIX) as connection:
                connection.settimeout(limit)
                connection.connect(self._path)
                connection.sendall(command.encode())
                while data := connection.recv(65536):
                    answer += data
                    connection.settimeout(max(0.01, until - time.monotonic()))
        except OSError:
            if job is not None:
                job.check()
            raise Stop("Hyprland could not answer the desktop query.") from None
        return answer.decode("utf-8", "replace")

    def read(self, job, *queries):
        """The answers to several queries, all taken at the same moment."""
        text = self.ask("[[BATCH]]" + ";".join(f"j/{query}" for query in queries), job)
        decoder, answers, position = json.JSONDecoder(strict=False), [], 0
        try:
            for _ in queries:
                position = re.compile(r"\s*").match(text, position).end()
                answer, position = decoder.raw_decode(text, position)
                answers.append(answer)
        except ValueError:
            raise Stop("Hyprland could not answer the desktop query.") from None
        return answers

    def dispatch(self, job, *actions):
        for action in actions:
            if self.ask(f"dispatch hl.dsp.{action}", job).strip() != "ok":
                raise Stop("Hyprland refused a request.")


def running():
    """The socket of the Hyprland session this program belongs to, or None."""
    try:
        link = Socket()
        link.ask("j/version")
        return link
    except Stop:
        return None  # the variable outlives the session that set it


def _lua(text):
    return '"' + "".join(chr(b) if chr(b).isalnum() and b < 128 else f"\\{b:03}" for b in text.encode()) + '"'


def _address(window_id):
    if not re.fullmatch("0x[0-9a-f]+", window_id):
        raise Stop("The window is no longer available.")
    return f'window = "address:{window_id}"'


def _screen(monitor):
    width, height = monitor["width"], monitor["height"]
    if monitor["transform"] % 2:
        width, height = height, width
    return Rect(monitor["x"], monitor["y"], round(width / monitor["scale"]), round(height / monitor["scale"]))


# How launchers and panels deal with the keyboard, which hyprctl does not list: 1 always takes it, 2 when it opens or is touched.
_GRABS = ("repl (function() local t = {} for _, l in ipairs(hl.get_layers()) do if l.mapped then "
          "t[#t + 1] = l.address .. '=' .. l.keyboard_interactivity end end return table.concat(t, ' ') end)()")


def _settling(link):
    """Seconds in which windows may still be on their way to the place Hyprland already reports."""
    enabled, animations = link.read(None, "getoption animations:enabled", "animations")
    if not enabled.get("bool", enabled.get("int", 1)):
        return 0.05
    settings = {entry["name"]: entry for entry in animations[0]}
    seconds = 0.05
    for chain in (("windowsMove", "windows", "global"), ("windowsIn", "windows", "global"), ("workspaces", "global"),
                  ("workspacesIn", "workspaces", "global"), ("specialWorkspace", "workspaces", "global")):
        # What the user has not set comes from the next one.
        used = next((settings[name] for name in chain if settings[name]["overridden"]), None)
        if used is None or used["enabled"]:
            seconds = max(seconds, 0.05 + (used["speed"] / 10 if used else 0.8))
    return min(1.5, seconds)


# How launchers and panels deal with the keyboard, which hyprctl does not list: 1 always takes it, 2 when it opens or is touched.
_GRABS = ("repl (function() local t = {} for _, l in ipairs(hl.get_layers()) do if l.mapped then "
          "t[#t + 1] = l.address .. '=' .. l.keyboard_interactivity end end return table.concat(t, ' ') end)()")


def _settling(link):
    """Seconds in which windows may still be on their way to the place Hyprland already reports."""
    enabled, animations = link.read(None, "getoption animations:enabled", "animations")
    if not enabled.get("bool", enabled.get("int", 1)):
        return 0.05
    speeds = [entry["speed"] / 10 for entry in animations[0]
              if entry["name"] in ("global", "windows", "windowsMove", "windowsIn", "workspaces", "workspacesIn",
                                   "specialWorkspace") and entry["enabled"]]
    return min(1.5, max(speeds, default=0.8) + 0.05)


def _box(layer):
    return Rect(layer["x"], layer["y"], layer["w"], layer["h"])


def _layers(layers, levels=("0", "1", "2", "3")):
    """The visible layers from bottom to top. A fullscreen window hides panels without closing them."""
    return [layer for level in levels for monitor in layers.values() for layer in monitor["levels"].get(level, ())
            if layer.get("alpha", 1) > 0]


class Hyprland:
    wheel = 1  # axis steps in one notch of the mouse wheel
    relative = False
    warps = True  # giving a window the focus throws the mouse into its middle

    def __init__(self, link):
        self.socket = link
        version, = link.read(None, "version")
        found = re.match(r"v?(\d+)\.(\d+)", str(version.get("version") or version.get("tag")))
        if not found or tuple(map(int, found.groups())) < (0, 57):
            raise Stop("SkyTux needs Hyprland 0.57 or newer.")
        self.glow = Halo(link)
        self._places = None
        self._moved = 0
        try:
            self._settling = _settling(link)
        except (KeyError, TypeError, AttributeError, IndexError):
            self._settling = 0.85
        self._calm = frozenset()

    def look(self, job):
        try:
            clients, layers, monitors, active, pointer, locked = self.socket.read(
                job, "clients", "layers", "monitors", "activewindow", "cursorpos", "locked")
            modes = self._modes(job)
            active = active.get("address")
            point = pointer["x"], pointer["y"]
            # Hyprland goes on naming a window here while the lock screen or a layer gets what is typed.
            if locked["locked"] is not False:
                active = None
            for layer in _layers(layers):
                mode = modes.get(layer["address"], 1)
                if mode == 1 or (mode == 2 and (layer["address"] not in self._calm or _box(layer).contains(point))):
                    active = None
            return self._scene(clients, layers, modes, monitors, active, point)
        except (KeyError, TypeError, AttributeError, ValueError, IndexError):
            raise Stop("Hyprland could not answer the desktop query.") from None

    def _modes(self, job):
        entries = (entry.split("=") for entry in self.socket.ask(_GRABS, job).split())
        return {address: int(mode) for address, mode in entries}

    def clear(self, job):
        """Close a menu that is open anywhere, and take the keyboard back from a panel that was touched.

        Hyprland tells nobody about open menus, but it closes them for a surface that wants the keyboard.
        """
        for done in (False, True):
            layers, locked = self.socket.read(job, "layers", "locked")
            try:
                modes = self._modes(job)
                layers = [(layer["address"], modes.get(layer["address"], 1)) for layer in _layers(layers)]
                if locked["locked"] is not False or any(mode == 1 for _, mode in layers):
                    raise Stop("The lock screen, a launcher or a panel has the keyboard.")
            except (KeyError, TypeError, AttributeError, ValueError):
                raise Stop("Hyprland could not answer the desktop query.") from None
            if not done:
                take_keyboard(self.socket.display)
        self._calm = frozenset(address for address, mode in layers if mode == 2)

    def _scene(self, clients, layers, modes, monitors, active, pointer):
        monitors = [m for m in monitors if not m.get("disabled") and m["width"] and m["height"]]
        normal = {m["activeWorkspace"]["address"] for m in monitors}
        special = {m["specialWorkspace"]["address"] for m in monitors} - {""}
        ranked = []
        for client in clients:
            place = client["workspace"]["address"]
            shown = (client["mapped"] and not client["hidden"] and client["acceptsInput"]
                     and (client["pinned"] or place in normal or place in special))
            floating, full = client["floating"], client["fullscreen"] != 0
            # What Hyprland draws later lies on top. Within one of these groups the list is already in that order.
            rank = (client["pinned"], place in special,
                    2 if floating and client.get("allowedOverFullscreen") else 1 if full else 0,
                    floating)
            window = Window(client["address"], client["class"], client["title"], client["pid"],
                            Rect(*client["at"], *client["size"]), shown)
            ranked.append((rank, window))
        windows = [window for _, window in sorted(ranked, key=lambda entry: entry[0])]
        # Panels, launchers and notifications belong to no application the user could allow, hence no pid.
        screens = tuple(map(_screen, monitors))
        for layer in _layers(layers, ("2", "3")):
            box = _box(layer)
            # One over the whole monitor that never wants the keyboard is decoration, such as round corners, and
            # lets clicks through. Hyprland does not tell.
            decoration = modes.get(layer["address"]) == 0 and any(
                box.width >= screen.width and box.height >= screen.height for screen in screens)
            if layer["namespace"] != Halo.name and not decoration and box.width > 0 and box.height > 0:
                windows.append(Window(f"layer {layer['address']}", layer["namespace"] or "layer", "", 0, box, True,
                                      popup=True))
        # Hyprland reports where a window is going to be, not that it is still on its way.
        places = {w.id: w.frame for w in windows if w.shown and not w.popup}, normal, special
        now = time.monotonic()
        if self._places is not None and places != self._places:
            self._moved = now
        self._places = places
        effects = frozenset(("maximize",)) if now - self._moved < self._settling else frozenset()
        return Scene(tuple(windows), active, pointer, screens, effects)

    def activate(self, job, window_id):
        address = _address(window_id)
        clients, monitors, active = self.socket.read(job, "clients", "monitors", "activewindow")
        client = next((client for client in clients if client["address"] == window_id), None)
        if client is None:
            raise Stop("The window is no longer available.")
        place = client["workspace"]
        if (active.get("address") == window_id and place["type"] == "normal"
                and place["address"] not in {m["activeWorkspace"]["address"] for m in monitors}):
            # When a monitor goes, its window can keep the focus on a workspace nobody sees.
            where = place["id"] if type(place.get("id")) is int else _lua(f"name:{place['name']}")
            self.socket.dispatch(job, f"focus({{ workspace = {where} }})")
        self.socket.dispatch(job, f"focus({{ {address} }})")
        self.lift(job, window_id)

    def lift(self, job, window_id):
        """Bring the window to the front without giving it the focus."""
        self.socket.dispatch(job, f'window.alter_zorder({{ mode = "top", {_address(window_id)} }})')

    def start(self, job, program, line, folder):
        """Let Hyprland start a program, so that it outlives this one."""
        command = f"exec {shlex.join([program, *line[1:]])}"
        if folder:
            command = f"cd {shlex.quote(folder)}; {command}"
        self.socket.dispatch(job, f"exec_cmd({_lua(command)})")

    def locked(self, job):
        answer, = self.socket.read(job, "locked")
        if type(answer) is not dict or type(answer.get("locked")) is not bool:
            raise Stop("Could not check whether the screen is locked.")
        return answer["locked"]


# evdev codes of a US keyboard, by row, with the names XKB gives the first keys of the rows
_ROWS = ((2, "AE", 1, "1234567890-=", "!@#$%^&*()_+"), (16, "AD", 1, "qwertyuiop[]", "QWERTYUIOP{}"),
         (30, "AC", 1, "asdfghjkl;'", 'ASDFGHJKL:"'), (41, "TLDE", None, "`", "~"), (43, "BKSL", None, "\\", "|"),
         (44, "AB", 1, "zxcvbnm,./", "ZXCVBNM<>?"))
_SPECIAL = {"Escape": 1, "BackSpace": 14, "Tab": 15, "Return": 28, "space": 57, "Home": 102, "Up": 103, "Page_Up": 104,
            "Left": 105, "Right": 106, "End": 107, "Down": 108, "Page_Down": 109, "Delete": 111, "F11": 87, "F12": 88,
            **{f"F{n}": 58 + n for n in range(1, 11)}}
_HELD = {"Shift_L": (42, 1), "Control_L": (29, 4), "Alt_L": (56, 8), "Super_L": (125, 64)}
_THIRD = 128  # the modifier that selects the third and fourth character of a key
_KEYS = [(f"{row}{first + i:02}" if first else row, code + i, small, large)
         for code, row, first, *chars in _ROWS for i, (small, large) in enumerate(zip(*chars))]
_PLAIN = {char: (code, level) for _, code, *chars in _KEYS for level, char in enumerate(chars)} | {" ": (57, 0)}
_COMMON = "çğıöşüÇĞİÖŞÜ€äßÄéèêëàâáíîïóôúûñÉÈÀÁÓÚÑãõåøæÅØÆ¿¡°§£"


class Keyboard:
    """Decides which key and modifiers give a character. Those a US keyboard lacks go on the keys' upper levels."""

    def __init__(self):
        self._slots = [(code, level) for level in (2, 3) for _, code, *_ in _KEYS]
        self._extra = dict(zip(_COMMON, self._slots))  # the character used longest ago comes first

    def learn(self, text):
        """Make room for these characters. Returns whether the layout has changed."""
        wanted = [char for char in dict.fromkeys(text) if char not in _PLAIN][:len(self._slots)]
        missing = [char for char in wanted if char not in self._extra]
        for char in wanted:
            if char in self._extra:
                self._extra[char] = self._extra.pop(char)
        free = [slot for slot in self._slots if slot not in self._extra.values()] if missing else []
        for char in missing:
            slot = free.pop() if free else self._extra.pop(next(iter(self._extra)))
            self._extra[char] = slot
        return bool(missing)

    def find(self, char):
        """The key's code and the modifiers to hold."""
        code, level = _PLAIN.get(char) or self._extra[char]
        return code, (level & 1) | (_THIRD if level > 1 else 0)

    def layout(self):
        # X11 programs keep the old layout without a word if this one leaves out any part of a normal keyboard.
        upper = {slot: f"U{ord(char):04X}" for char, slot in self._extra.items()}
        keys = "\n".join(
            f'key <{name}> {{ type[Group1] = "FOUR_LEVEL", symbols[Group1] = [ U{ord(small):04X}, U{ord(large):04X}, '
            f'{upper.get((code, 2), "NoSymbol")}, {upper.get((code, 3), "NoSymbol")} ] }};'
            for name, code, small, large in _KEYS)
        return f"""xkb_keymap {{
xkb_keycodes {{ include "evdev+aliases(qwerty)" }};
xkb_types {{ include "complete" }};
xkb_compat {{ include "complete" }};
xkb_symbols {{ include "pc+us+inet(evdev)"
{keys}
}};
}};
"""


class Hands:
    """The mouse and keyboard. Has the methods of the portal, which other desktops use for this."""

    node = None

    def __init__(self, link, shell):
        self._socket = link
        self._shell = shell
        self._wayland = None
        self._keyboard = Keyboard()
        self._held = {}
        self.monitor = None
        self.usable = True

    def connect(self, job):
        job.check()
        if not self.usable:
            raise Stop(_LOST)
        if self._wayland is not None:
            return
        # Hyprland cannot say no to a program that has no permission for pictures. It gives out a black one instead.
        asks, = self._socket.read(job, "getoption ecosystem:enforce_permissions")
        if asks.get("bool") and not shutil.which("hyprland-dialog"):
            raise Stop("Hyprland cannot ask for permission, because hyprland-guiutils is not installed.")
        screens = self._shell.look(job).screens
        if not screens:
            raise Stop("There is no monitor.")
        left, top = min(s.x for s in screens), min(s.y for s in screens)
        area = Rect(left, top, max(s.x + s.width for s in screens) - left, max(s.y + s.height for s in screens) - top)
        wayland = Wayland(self._socket.display)
        try:
            seat = wayland.bind("wl_seat", 5)
            mice = wayland.bind("zwlr_virtual_pointer_manager_v1", 1)
            keyboards = wayland.bind("zwp_virtual_keyboard_manager_v1", 1)
            self._mouse, self._keys = wayland.new(), wayland.new()
            wayland.send(mice, 0, uints(seat, self._mouse))
            wayland.send(keyboards, 0, uints(seat, self._keys))
            self._wayland = wayland
            self._upload()
            wayland.sync()
        except BaseException:
            self._wayland = None
            wayland.close()
            raise
        self.monitor = area

    def _send(self, job, *requests):
        # Without a job this lets go of a key or button, which has to be tried even after a failure.
        if job is not None:
            job.check()
        if self._wayland is None or (job is not None and not self.usable):
            raise Stop(_LOST)
        try:
            for target, opcode, payload in requests:
                self._wayland.send(target, opcode, payload)
            self._wayland.sync()
        except Stop:
            self.usable = False
            raise Stop(_LOST) from None

    @staticmethod
    def _now():
        return int(time.monotonic() * 1000)

    def move(self, point, job):
        area = self.monitor
        # Hyprland spreads these over all monitors together. Hundredths keep the place between two pixels.
        x, y = (min(max(0, round((value - start) * 100)), round(size * 100))
                for value, start, size in ((point[0], area.x, area.width), (point[1], area.y, area.height)))
        self._send(job, (self._mouse, 1, uints(self._now(), x, y, round(area.width * 100), round(area.height * 100))),
                   (self._mouse, 4, b""))

    def button(self, button, state, job):
        self._send(job, (self._mouse, 2, uints(self._now(), button, state)), (self._mouse, 4, b""))

    def axis(self, axis, steps, job):
        self._send(job, (self._mouse, 5, uints(0)),
                   (self._mouse, 7, uints(self._now(), axis) + fixed(15 * steps) + uints(steps)), (self._mouse, 4, b""))

    def _upload(self):
        data = self._keyboard.layout().encode() + b"\0"
        fd = shared(data)
        try:
            self._wayland.send(self._keys, 0, uints(1, len(data)), fd)
        finally:
            os.close(fd)
        self._wayland.send(self._keys, 2, uints(0, 0, 0, 0))

    def prepare(self, text, job):
        """Get the layout ready for this text, so that it does not have to change while typing."""
        if self._keyboard.learn(text):
            self._upload()
            self._send(job)
            job.sleep(0.05)  # X11 programs hear of it over a detour

    def key(self, keysym, state, job):
        import gi

        gi.require_version("Gdk", "3.0")
        from gi.repository import Gdk

        name = Gdk.keyval_name(keysym)
        if name in _HELD:
            code, modifier = _HELD[name]
        elif name in _SPECIAL:
            code, modifier = _SPECIAL[name], 0
        elif state:
            char = chr(Gdk.keyval_to_unicode(keysym))
            self.prepare(char, job)
            code, modifier = self._keyboard.find(char)
        else:
            code, modifier = self._held.get(keysym, (0, 0))
        if state:
            self._held[keysym] = code, modifier
        else:
            self._held.pop(keysym, None)
        modifiers = 0
        for _, held in self._held.values():
            modifiers |= held
        press = self._keys, 1, uints(self._now(), code, state)
        change = self._keys, 2, uints(modifiers, 0, 0, 0)
        self._send(job, *((change, press) if state else (press, change)))

    def pause(self):
        if self._wayland is None:
            return False
        self._disconnect()
        return True

    def _disconnect(self):
        wayland, self._wayland, self.monitor = self._wayland, None, None
        self._held.clear()
        if wayland is not None:
            wayland.close()

    def close(self):
        self._disconnect()
        self.usable = False


class Pictures:
    """Has the methods of the camera, which other desktops use. A picture shows one window and nothing over it."""

    def __init__(self, link):
        self._socket = link

    def picture(self, job, window):
        until = time.monotonic() + 1.5
        while True:
            clients, monitors = self._socket.read(job, "clients", "monitors")
            client = next((client for client in clients if client["address"] == window.id), None)
            if client is None:
                raise Stop("The target window closed.")
            image = self._take(job, str(client["stableId"]))
            scale = next((m["scale"] for m in monitors if m["id"] == client["monitor"]), None)
            # While a window changes its size, places in the picture do not match places in the window.
            if scale is None or all(abs(pixels - size * scale) <= 2 for pixels, size in zip(image.size, client["size"])):
                return image
            if time.monotonic() > until:
                raise Stop("The windows kept moving.")
            job.sleep(0.03)

    def _take(self, job, name):
        from PIL import Image

        try:
            result = subprocess.run(
                ["grim", "-t", "ppm", "-T", name, "-"], stdin=subprocess.DEVNULL, capture_output=True,
                timeout=max(0.1, min(5, job.left)), env={**os.environ, "WAYLAND_DISPLAY": self._socket.display})
            job.check()
            if result.returncode:
                raise Stop("Hyprland gave no picture of the window.")
            return Image.open(io.BytesIO(result.stdout)).convert("RGB")
        except FileNotFoundError:
            raise Stop("grim is not installed. See Install in the README.") from None
        except (subprocess.TimeoutExpired, OSError, ValueError):
            job.check()
            raise Stop("Hyprland gave no picture of the window.") from None

    def rest(self):
        pass


def read_shortcuts():
    """The user's own key bindings, which the assistant may not press."""
    link = running()
    if link is None:
        return set()
    names = {1: "shift", 4: "ctrl", 8: "alt", 64: "super"}
    codes = {code + 8: small for _, code, small, _ in _KEYS} | {code + 8: name for name, code in _SPECIAL.items()}
    shortcuts = set()
    binds, = link.read(None, "binds")
    for bind in binds:
        key = bind.get("key") or codes.get(bind.get("keycode"))
        if key:
            held = [name for bit, name in names.items() if bind.get("modmask", 0) & bit]
            shortcuts.add(chord([*held, key]))
    return shortcuts
