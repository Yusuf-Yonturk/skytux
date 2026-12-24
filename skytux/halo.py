"""The orange light around the mouse on Hyprland: a surface above the windows that lets every click through.

It is not in SkyTux's own pictures, because those contain nothing but one window. Screen recordings do show it.
"""

import os
import struct
import threading
import time

from .model import Stop
from .wayland import Wayland, shared, string, uints

_SIZE = 104
_STEPS = 8  # brightness levels while it fades in and out
_LINGER = 2.5  # seconds it stays on after an action, because the next one often follows
_STOPS = (0, 0xb8), (0.3, 0x90), (0.6, 0x38), (1, 0)  # distance from the middle, opacity


def _opacity(distance):
    for (near, strong), (far, weak) in zip(_STOPS, _STOPS[1:]):
        if distance < far:
            return strong + (weak - strong) * (distance - near) / (far - near)
    return 0


def _pixels(size):
    """The light at each brightness, darkest first, as premultiplied BGRA."""
    middle = (size - 1) / 2
    alphas = [_opacity(((x - middle) ** 2 + (y - middle) ** 2) ** 0.5 / (size / 2)) for y in range(size) for x in range(size)]
    pictures = []
    for step in range(1, _STEPS + 1):
        colors = [struct.pack("4B", 0, a * 0x7a // 255, a, a) for a in range(256)]
        pictures.append(b"".join(colors[round(alpha * step / _STEPS)] for alpha in alphas))
    return pictures


def _surface(wayland, compositor):
    new, nowhere = wayland.new(), wayland.new()
    wayland.send(compositor, 0, uints(new))
    wayland.send(compositor, 1, uints(nowhere))
    wayland.send(new, 5, uints(nowhere))  # no click ever ends here
    return new


def _pool(wayland, data):
    memory, pool = wayland.bind("wl_shm", 1), wayland.new()
    fd = shared(data)
    try:
        wayland.send(memory, 0, uints(pool, len(data)), fd)
    finally:
        os.close(fd)
    return pool


def _buffer(wayland, pool, offset, size):
    new = wayland.new()
    wayland.send(pool, 0, uints(new, offset, size, size, size * 4, 0))
    return new


def take_keyboard(display):
    """Put up an invisible surface that takes the keyboard, and remove it at once."""
    wayland = Wayland(display)
    try:
        compositor, shell = wayland.bind("wl_compositor", 4), wayland.bind("zwlr_layer_shell_v1", 4)
        pixel = _buffer(wayland, _pool(wayland, bytes(4)), 0, 1)
        surface = _surface(wayland, compositor)
        serials = []
        layer = wayland.new(lambda opcode, payload: serials.append(payload[:4] if opcode == 0 else None))
        wayland.send(shell, 0, uints(layer, surface, 0, 3) + string("skytux-focus"))
        wayland.send(layer, 0, uints(1, 1))
        wayland.send(layer, 1, uints(5))  # in the corner
        wayland.send(layer, 4, uints(1))
        wayland.send(surface, 6)
        until = time.monotonic() + 1
        while not serials:
            if time.monotonic() > until:
                raise Stop("The desktop did not respond in time.")
            wayland.sync()
        if serials[0] is None:
            raise Stop("The desktop did not give the keyboard.")
        wayland.send(layer, 6, serials[0])
        wayland.send(surface, 1, uints(pixel, 0, 0))
        wayland.send(surface, 6)
        wayland.sync()
        wayland.send(layer, 7)
        wayland.send(surface, 0)
        wayland.sync()
    finally:
        wayland.close()


class _Light:
    """The surface on one monitor."""

    def __init__(self, display, monitor):
        self._wayland = wayland = Wayland(display)
        try:
            self._closed = self._ready = False
            compositor = wayland.bind("wl_compositor", 4)
            subcompositor = wayland.bind("wl_subcompositor", 1)
            stretcher = wayland.bind("wp_viewporter", 1)
            shell = wayland.bind("zwlr_layer_shell_v1", 4)
            names = {}

            def named(index):
                def receive(opcode, payload):
                    if opcode == 4:
                        length, = struct.unpack_from("=I", payload)
                        names[payload[4:3 + length].decode()] = outputs[index]
                return receive

            outputs = [wayland.bind("wl_output", 4, named(i), i) for i in range(wayland.count("wl_output"))]
            wayland.sync()
            if monitor["name"] not in names:
                raise Stop("The monitor is gone.")

            clear = bytes(4)
            pictures = _pixels(_SIZE)
            pool = _pool(wayland, clear + b"".join(pictures))
            empty = _buffer(wayland, pool, 0, 1)
            self._buffers = [_buffer(wayland, pool, len(clear) + i * len(pictures[0]), _SIZE) for i in range(_STEPS)]
            self._base, self._light = _surface(wayland, compositor), _surface(wayland, compositor)

            def configure(opcode, payload):
                if opcode == 1:
                    self._closed = True
                    return
                serial, width, height = struct.unpack("=3I", payload)
                wayland.send(layer, 6, uints(serial))
                wayland.send(view, 2, uints(max(1, width), max(1, height)))
                wayland.send(self._base, 1, uints(empty, 0, 0))
                wayland.send(self._base, 6)
                self._ready = True

            layer = wayland.new(configure)
            wayland.send(shell, 0, uints(layer, self._base, names[monitor["name"]], 3) + string(Halo.name))
            wayland.send(layer, 1, uints(15))  # from edge to edge
            wayland.send(layer, 2, uints(-1))  # also over panels
            view = wayland.new()
            wayland.send(stretcher, 1, uints(view, self._base))
            self._place = wayland.new()
            wayland.send(subcompositor, 1, uints(self._place, self._light, self._base))
            wayland.send(self._base, 6)
            wayland.sync()
            until = time.monotonic() + 1
            while not self._ready:
                if self._closed or time.monotonic() > until:
                    raise Stop("The desktop did not show the light.")
                wayland.sync()
            self._shown = None
        except BaseException:
            wayland.close()
            raise

    def show(self, x, y, step):
        """Put the light's middle here. Returns False if the desktop has taken the surface away."""
        self._wayland.pump()
        if self._closed:
            return False
        if self._shown == (x, y, step):
            return True
        # The middle of the arrow, not its tip.
        self._wayland.send(self._place, 1, uints(x + 5 - _SIZE // 2, y + 8 - _SIZE // 2))
        if self._shown is None or self._shown[2] != step:
            self._wayland.send(self._light, 1, uints(self._buffers[step - 1] if step else 0, 0, 0))
            self._wayland.send(self._light, 9, uints(0, 0, _SIZE, _SIZE))
            self._wayland.send(self._light, 6)
        self._wayland.send(self._base, 6)
        self._shown = x, y, step
        return True

    def close(self):
        self._wayland.close()


class Halo:
    name = "skytux-glow"

    def __init__(self, socket):
        self._socket = socket
        self._lock = threading.Lock()
        self._until = 0
        self._thread = None

    def on(self, job):
        with self._lock:
            self._until = float("inf")
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, daemon=True)
                self._thread.start()

    def off(self, now=False):
        with self._lock:
            self._until = 0 if now else time.monotonic() + _LINGER

    def _monitor(self, monitors, x, y):
        for monitor in monitors:
            turned = monitor["transform"] % 2
            width, height = (monitor[side] / monitor["scale"] for side in
                             (("height", "width") if turned else ("width", "height")))
            if monitor["x"] <= x < monitor["x"] + width and monitor["y"] <= y < monitor["y"] + height:
                return monitor
        return None

    def _run(self):
        light = monitor = None
        step = 0
        try:
            while True:
                with self._lock:
                    lit = time.monotonic() < self._until
                    if not lit and step == 0:
                        self._thread = None
                        return
                pointer, monitors = self._socket.read(None, "cursorpos", "monitors")
                x, y = pointer["x"], pointer["y"]
                here = self._monitor(monitors, x, y)
                if here is not None:
                    place = {key: here[key] for key in ("name", "x", "y", "width", "height", "scale", "transform")}
                    if light is None or monitor != place:
                        if light is not None:
                            light.close()
                            light = None
                        light, monitor = _Light(self._socket.display, place), place
                    step = min(_STEPS, step + 1) if lit else step - 1
                    if not light.show(x - monitor["x"], y - monitor["y"], step):
                        light.close()
                        light = None
                elif not lit:
                    step = 0
                time.sleep(0.008 if step == _STEPS else 0.025)
        except Exception:
            # The light is a courtesy. The work goes on without it.
            with self._lock:
                self._thread = None
        finally:
            if light is not None:
                light.close()
