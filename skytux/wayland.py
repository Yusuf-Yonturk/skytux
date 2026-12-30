"""As much of the Wayland protocol as Hyprland needs: a virtual mouse and keyboard, and the light around the mouse."""

import array
import os
import select
import socket
import struct
import time

from .model import Stop


def uints(*values):
    return struct.pack(f"={len(values)}I", *(value & 0xffffffff for value in values))


def fixed(value):
    return struct.pack("=i", round(value * 256))


def string(text):
    data = text.encode() + b"\0"
    return uints(len(data)) + data + b"\0" * (-len(data) % 4)


def shared(data):
    """A file in memory with this content, for the compositor to read."""
    fd = os.memfd_create("skytux", os.MFD_CLOEXEC)
    try:
        with open(fd, "wb", closefd=False) as file:
            file.write(data)
        return fd
    except BaseException:
        os.close(fd)
        raise


class Wayland:
    def __init__(self, path):
        self._socket = socket.socket(socket.AF_UNIX)
        self._last = 1
        self._data = b""
        self._globals = {}
        self._callbacks = {}  # object: function(opcode, payload)
        try:
            self._socket.settimeout(2)
            self._socket.connect(path)
            self._registry = self.new(self._announced)
            self.send(1, 1, uints(self._registry))
            self.sync()
        except OSError:
            self.close()
            raise Stop("Could not connect to the desktop.") from None
        except BaseException:
            self.close()
            raise

    def _announced(self, opcode, payload):
        if opcode == 0:
            name, length = struct.unpack_from("=II", payload)
            version, = struct.unpack_from("=I", payload, len(payload) - 4)
            self._globals.setdefault(payload[8:7 + length].decode(), []).append((name, version))

    def new(self, callback=None):
        self._last += 1
        if callback is not None:
            self._callbacks[self._last] = callback
        return self._last

    def name(self, interface):
        """The number under which the desktop offers this."""
        try:
            return self._globals[interface][0][0]
        except KeyError:
            raise Stop(f"The desktop does not offer {interface}.") from None

    def bind(self, interface, version, callback=None, index=0):
        try:
            name, offered = self._globals[interface][index]
        except (KeyError, IndexError):
            raise Stop(f"The desktop does not offer {interface}.") from None
        new = self.new(callback)
        self.send(self._registry, 0, uints(name) + string(interface) + uints(min(version, offered), new))
        return new

    def count(self, interface):
        return len(self._globals.get(interface, ()))

    def send(self, target, opcode, payload=b"", fd=None):
        message = struct.pack("=IHH", target, opcode, 8 + len(payload)) + payload
        try:
            if fd is None:
                self._socket.sendall(message)
            else:
                rights = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [fd]))]
                sent = self._socket.sendmsg([message], rights)
                self._socket.sendall(message[sent:])
        except OSError:
            raise Stop("The connection to the desktop was lost.") from None

    def _dispatch(self):
        while len(self._data) >= 8:
            target, opcode, length = struct.unpack_from("=IHH", self._data)
            if length < 8:
                raise Stop("The connection to the desktop was lost.")
            if len(self._data) < length:
                return
            payload, self._data = self._data[8:length], self._data[length:]
            if target == 1 and opcode == 0:
                raise Stop("The desktop refused a request.")
            callback = self._callbacks.get(target)
            if callback is not None:
                callback(opcode, payload)

    def _receive(self):
        try:
            data = self._socket.recv(65536)
        except OSError:
            data = b""
        if not data:
            raise Stop("The connection to the desktop was lost.")
        self._data += data
        self._dispatch()

    def pump(self):
        """Handle what has arrived, without waiting."""
        while select.select([self._socket], [], [], 0)[0]:
            self._receive()

    def sync(self):
        """Wait until the desktop has handled everything sent so far."""
        done = []
        callback = self.new(lambda *_: done.append(True))
        self.send(1, 0, uints(callback))
        until = time.monotonic() + 2
        while not done:
            if time.monotonic() > until:
                raise Stop("The desktop did not respond in time.")
            self._receive()
        del self._callbacks[callback]

    def close(self):
        self._socket.close()
