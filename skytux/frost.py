"""Asks the desktop to blur what is behind a window, so that its see-through parts look like frosted glass.

GTK 3 has no call for this. It has to be sent over the connection on which GTK made the window, and that belongs to
libwayland, so this one file calls C functions. Only the window for watching uses it, which is a process of its own.
"""

import ctypes
import os
import sys

from .model import Stop
from .wayland import Wayland

_NAME = "ext_background_effect_manager_v1"
_BLUR = 1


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


class Frost:
    """The blur behind one window. Raises Stop if this desktop has none."""

    def __init__(self, window):
        """window is the GdkWindow of a window that is on the screen."""
        from gi.repository import Gdk

        display = Gdk.Display.get_default()
        path = os.environ.get("WAYLAND_DISPLAY", "")
        if "Wayland" not in type(display).__name__ or not path:
            raise Stop("Not a Wayland window.")
        # An object has the same number on every connection. This one only looks it up, and asks what the desktop can do.
        able = []
        looked = Wayland(os.path.join(os.environ.get("XDG_RUNTIME_DIR", ""), path))
        try:
            name = looked.name(_NAME)
            looked.bind(_NAME, 1, lambda opcode, payload: able.append(int.from_bytes(payload[:4], sys.byteorder)))
            looked.sync()
        finally:
            looked.close()
        if not able or not able[-1] & _BLUR:
            raise Stop("The desktop does not blur at the moment.")
        try:
            gdk, self._client = ctypes.CDLL("libgdk-3.so.0"), ctypes.CDLL("libwayland-client.so.0")
        except OSError:
            raise Stop("libwayland is missing.") from None

        def ask(function, item):
            function.restype, function.argtypes = ctypes.c_void_p, [ctypes.c_void_p]
            return function(hash(item))  # PyGObject uses the address as the hash

        self._send = self._client.wl_proxy_marshal_flags
        self._send.restype = ctypes.c_void_p
        self._send.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32]
        self._surface = surface = ask(gdk.gdk_wayland_window_get_wl_surface, window)
        self._compositor = ask(gdk.gdk_wayland_display_get_wl_compositor, display)
        connection = ask(gdk.gdk_wayland_display_get_wl_display, display)
        if not surface or not self._compositor or not connection:
            raise Stop("GTK did not say which window this is.")

        def known(kind):
            return _Interface.in_dll(self._client, kind)

        self._region = known("wl_region_interface")
        blur = _interface(b"ext_background_effect_surface_v1",
                          ((b"destroy", b"", ()), (b"set_blur_region", b"?o", (self._region,))))
        # An event that is not listed here would end the connection.
        manager = _interface(_NAME.encode(),
                             ((b"destroy", b"", ()),
                              (b"get_background_effect", b"no", (blur, known("wl_surface_interface")))),
                             ((b"capabilities", b"u", (None,)),))
        self._kept = blur, manager  # libwayland goes on using them
        registry = self._new(connection, 1, known("wl_registry_interface"), None)
        made = self._new(registry, 0, manager, ctypes.c_uint32(name), ctypes.c_char_p(_NAME.encode()), ctypes.c_uint32(1), None)
        self._blur = self._new(made, 1, blur, None, ctypes.c_void_p(surface))

    def _new(self, target, opcode, interface, *arguments):
        made = self._send(target, opcode, ctypes.byref(interface), 1, 0, *arguments)
        if not made:
            raise Stop("The desktop did not take the request.")
        return made

    def _tell(self, target, opcode, place):
        region = self._new(self._compositor, 1, self._region, None)
        for part in _rows(*place):
            self._send(region, 1, None, 1, 0, *map(ctypes.c_int, part))
        self._send(target, opcode, None, 1, 0, ctypes.c_void_p(region))
        self._send(region, 0, None, 1, 1)  # 1: this ends it

    def shape(self, *place):
        """Blur behind the edge of this part of the window: x, y, width, height, radius, rim. It takes effect with the next frame."""
        self._tell(self._blur, 1, place)

    def solid(self, *place):
        """Nothing shines through this part, so the desktop need not draw what is behind it. GTK forgets it with each new size."""
        self._tell(self._surface, 4, place)
