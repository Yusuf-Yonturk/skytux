"""Things on a window that GTK 3 has no call for: blur behind its see-through parts, a picture on a layer of its own, and,
without the cairo bindings for Python, the part of it that takes clicks.

Both have to be sent over the connection on which GTK made the window, and that belongs to libwayland, so this one file calls
C functions. Only the window for watching and the pill use it, and each is a process of its own.
"""

import ctypes
import mmap
import os
import sys
import threading

from .model import Stop
from .wayland import Wayland

_NAME = "ext_background_effect_manager_v1"
_BLUR = 1
_BUFFERS = 3  # the desktop may still be reading the last one


class _Interface(ctypes.Structure):
    pass


class _Message(ctypes.Structure):
    _fields_ = [("name", ctypes.c_char_p), ("signature", ctypes.c_char_p), ("types", ctypes.POINTER(ctypes.POINTER(_Interface)))]


_Interface._fields_ = [("name", ctypes.c_char_p), ("version", ctypes.c_int), ("method_count", ctypes.c_int),
                       ("methods", ctypes.POINTER(_Message)), ("event_count", ctypes.c_int), ("events", ctypes.POINTER(_Message))]


def _messages(items):
    return (_Message * len(items))(*(
        _Message(method, signature, (ctypes.POINTER(_Interface) * max(1, len(types)))(
            *(ctypes.POINTER(_Interface)() if kind is None else ctypes.pointer(kind) for kind in types)))
        for method, signature, types in items))


def _interface(name, methods, events=()):
    return _Interface(name, 1, len(methods), _messages(methods), len(events), _messages(events))


def _rows(x, y, width, height, radius, rim=None):
    """The rectangles that make up one with round corners, or with a rim only its edge and the ends with the corners."""
    if rim is None:
        yield x, y + radius, width, height - 2 * radius
    else:
        for left in (x, x + width - rim):
            yield left, y + radius, rim, height - 2 * radius
    for row in range(radius):
        inset = round(radius - (radius ** 2 - (radius - row - 0.5) ** 2) ** 0.5)
        for line in (y + row, y + height - 1 - row):
            yield x + inset, line, width - 2 * inset, 1


class _Wire:
    """What GTK sends about one window, and a way to send more."""

    def __init__(self, window):
        """window is the GdkWindow of a window that is on the screen."""
        from gi.repository import Gdk

        display = Gdk.Display.get_default()
        self._path = os.environ.get("WAYLAND_DISPLAY", "")
        if "Wayland" not in type(display).__name__ or not self._path:
            raise Stop("Not a Wayland window.")
        try:
            gdk, self._client = ctypes.CDLL("libgdk-3.so.0"), ctypes.CDLL("libwayland-client.so.0")
        except OSError:
            raise Stop("libwayland is missing.") from None

        def ask(function, item):
            function.restype, function.argtypes = ctypes.c_void_p, [ctypes.c_void_p]
            return function(item)

        # PyGObject uses the address as the hash.
        self._surface = ask(gdk.gdk_wayland_window_get_wl_surface, hash(window))
        self._compositor = ask(gdk.gdk_wayland_display_get_wl_compositor, hash(display))
        self._connection = ask(gdk.gdk_wayland_display_get_wl_display, hash(display))
        if not self._surface or not self._compositor or not self._connection:
            raise Stop("GTK did not say which window this is.")
        self._send = self._client.wl_proxy_marshal_flags
        self._send.restype = ctypes.c_void_p
        self._send.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32]
        self._client.wl_display_flush.argtypes = [ctypes.c_void_p]
        self._version = self._client.wl_proxy_get_version
        self._version.restype, self._version.argtypes = ctypes.c_uint32, [ctypes.c_void_p]
        self._region = self._known("wl_region_interface")
        self._kept = []  # libwayland goes on using these

    def _known(self, kind):
        return _Interface.in_dll(self._client, kind)

    def _look(self):
        # An object has the same number on every connection. This one only looks it up.
        return Wayland(os.path.join(os.environ.get("XDG_RUNTIME_DIR", ""), self._path))

    def _bind(self, name, interface, version=1):
        registry = self._new(self._connection, 1, self._known("wl_registry_interface"), None)
        self._kept.append(interface)
        return self._new(registry, 0, interface, ctypes.c_uint32(name), ctypes.c_char_p(interface.name), ctypes.c_uint32(version), None,
                         version=version)

    def _new(self, target, opcode, interface, *arguments, version=1):
        made = self._send(target, opcode, ctypes.byref(interface), version, 0, *arguments)
        if not made:
            raise Stop("The desktop did not take the request.")
        return made

    def _do(self, target, opcode, *numbers):
        self._send(target, opcode, None, self._version(target), 0, *map(ctypes.c_int, numbers))

    def _tell(self, target, opcode, place):
        region = self._new(self._compositor, 1, self._region, None)
        for part in _rows(*place):
            self._do(region, 1, *part)
        self._send(target, opcode, None, self._version(target), 0, ctypes.c_void_p(region))
        self._send(region, 0, None, 1, 1)  # 1: this ends it


class Touch(_Wire):
    """The part of a window that takes clicks. All others go to what is behind it."""

    def only(self, *boxes):
        """Has to be called again after each frame that GTK draws, because GTK may set its own."""
        region = self._new(self._compositor, 1, self._region, None)
        for box in boxes:
            self._do(region, 1, *box)
        self._send(self._surface, 5, None, self._version(self._surface), 0, ctypes.c_void_p(region))
        self._send(region, 0, None, 1, 1)  # 1: this ends it
        self._do(self._surface, 6)


class Frost(_Wire):
    """The blur behind one window. Raises Stop if this desktop has none."""

    def __init__(self, window):
        super().__init__(window)
        able = []
        looked = self._look()
        try:
            name = looked.name(_NAME)
            looked.bind(_NAME, 1, lambda opcode, payload: able.append(int.from_bytes(payload[:4], sys.byteorder)))
            looked.sync()
        finally:
            looked.close()
        if not able or not able[-1] & _BLUR:
            raise Stop("The desktop does not blur at the moment.")
        blur = _interface(b"ext_background_effect_surface_v1",
                          ((b"destroy", b"", ()), (b"set_blur_region", b"?o", (self._region,))))
        # An event that is not listed here would end the connection.
        manager = _interface(_NAME.encode(),
                             ((b"destroy", b"", ()),
                              (b"get_background_effect", b"no", (blur, self._known("wl_surface_interface")))),
                             ((b"capabilities", b"u", (None,)),))
        self._kept.append(blur)
        self._blur = self._new(self._bind(name, manager), 1, blur, None, ctypes.c_void_p(self._surface))

    def shape(self, *place):
        """Blur behind the edge of this part of the window: x, y, width, height, radius, rim. It takes effect with the next frame."""
        self._tell(self._blur, 1, place)


class Layer(_Wire):
    """A picture under the window, which shows where the window is see-through. The desktop scales it, so a new size costs
    nothing, and another thread can change it while GTK is busy."""

    def __init__(self, window, width, height):
        super().__init__(window)
        looked = self._look()
        try:
            names = [looked.name(kind) for kind in ("wl_subcompositor", "wl_shm", "wp_viewporter", "wl_compositor")]
        finally:
            looked.close()
        kind = self._known("wl_surface_interface")
        port = _interface(b"wp_viewport", ((b"destroy", b"", ()), (b"set_source", b"ffff", (None,) * 4),
                                           (b"set_destination", b"ii", (None, None))))
        porter = _interface(b"wp_viewporter", ((b"destroy", b"", ()), (b"get_viewport", b"no", (port, kind))))
        self._kept.append(port)
        self.size = width, height
        self._lock = threading.Lock()  # what one thread has begun must not go out with what another sends
        # GTK took version 3, but only since 4 can a change be told in the pixels of the picture.
        self._own = self._new(self._bind(names[3], self._known("wl_compositor_interface"), 4), 0, kind, None, version=4)
        self._part = self._new(self._bind(names[0], self._known("wl_subcompositor_interface")), 1,
                               self._known("wl_subsurface_interface"), None, ctypes.c_void_p(self._own), ctypes.c_void_p(self._surface))
        self._send(self._part, 3, None, 1, 0, ctypes.c_void_p(self._surface))  # below the window
        self._do(self._part, 5)  # it does not wait for the window
        self._port = self._new(self._bind(names[2], porter), 1, port, None, ctypes.c_void_p(self._own))
        room = width * height * 4
        file = os.memfd_create("skytux", os.MFD_CLOEXEC)
        try:
            os.ftruncate(file, room * _BUFFERS)
            self._memory = mmap.mmap(file, room * _BUFFERS)
            pool = self._new(self._bind(names[1], self._known("wl_shm_interface")), 0, self._known("wl_shm_pool_interface"), None,
                             ctypes.c_uint32(file), ctypes.c_uint32(room * _BUFFERS))
            self._client.wl_display_flush(self._connection)  # this sends the file
        finally:
            os.close(file)
        self._buffers = [self._new(pool, 0, self._known("wl_buffer_interface"), None, *map(
            ctypes.c_int, (room * number, width, height, width * 4, 0))) for number in range(_BUFFERS)]
        self._next = 0
        self._behind = [(0, 0, width, height)] * _BUFFERS  # what each of them has not been given yet

    def place(self, x, y, width, height, radius):
        """Where in the window it is, and with which corners. What is behind it need not be drawn."""
        with self._lock:
            self._do(self._part, 1, x, y)
            self._do(self._port, 2, width, height)
            self._tell(self._own, 4, (0, 0, width, height, radius))
            self._commit()

    def show(self, part, changed):
        """part(box) gives the bytes of a part of the picture: blue, green, red and alpha of each pixel. changed is the box
        that is new since the last time: left, top, right, bottom."""
        self._behind = [(min(old[0], changed[0]), min(old[1], changed[1]), max(old[2], changed[2]), max(old[3], changed[3]))
                        if old else changed for old in self._behind]
        number, self._next = self._next, (self._next + 1) % _BUFFERS
        left, top, right, bottom = box = self._behind[number]
        self._behind[number] = None
        data, line, across = part(box), (right - left) * 4, self.size[0] * 4
        start = number * across * self.size[1] + left * 4
        if line == across:
            self._memory[start + top * across:start + bottom * across] = data
        else:
            for row in range(bottom - top):
                place = start + (top + row) * across
                self._memory[place:place + line] = data[row * line:(row + 1) * line]
        left, top, right, bottom = changed
        with self._lock:
            self._send(self._own, 1, None, self._version(self._own), 0, ctypes.c_void_p(self._buffers[number]), ctypes.c_uint32(0),
                       ctypes.c_uint32(0))
            self._do(self._own, 9, left, top, right - left, bottom - top)
            self._commit()

    def _commit(self):
        self._do(self._own, 6)
        self._client.wl_display_flush(self._connection)
