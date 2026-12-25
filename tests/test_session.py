import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from skytux import session


class BusError(Exception):
    pass


class FakeBus:
    glib = SimpleNamespace(Error=BusError)

    def __init__(self, *lines, error=None):
        self.lines, self.error, self.calls = list(lines), error, []

    def call(self, *args):
        self.calls.append(args)
        if self.error:
            raise self.error
        return (self.lines,)


class SessionTests(unittest.TestCase):
    def join(self, bus, runtime="/run/user/7", **environment):
        with patch.dict(os.environ, environment, clear=True), patch("skytux.session._runtime", return_value=runtime):
            session.join(bus)
            return dict(os.environ)

    def test_missing_variables_come_from_the_desktop(self):
        bus = FakeBus("WAYLAND_DISPLAY=wayland-0", "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/7/bus", "DISPLAY=",
                      "LD_PRELOAD=/evil.so", "SECRET=1")
        self.assertEqual(self.join(bus, HOME="/home/me"), {
            "HOME": "/home/me", "XDG_RUNTIME_DIR": "/run/user/7", "WAYLAND_DISPLAY": "wayland-0",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/7/bus"})

    def test_what_the_assistant_passed_on_stays(self):
        bus = FakeBus("WAYLAND_DISPLAY=wayland-0", "XDG_CONFIG_HOME=/other")
        self.assertEqual(self.join(bus, XDG_RUNTIME_DIR="/mine", XDG_CONFIG_HOME="/config"),
                         {"XDG_RUNTIME_DIR": "/mine", "XDG_CONFIG_HOME": "/config", "WAYLAND_DISPLAY": "wayland-0"})
        complete = {"XDG_RUNTIME_DIR": "/mine", "WAYLAND_DISPLAY": "wayland-1"}
        bus = FakeBus("DISPLAY=:0")
        self.assertEqual((self.join(bus, **complete), bus.calls), (complete, []))

    def test_without_a_session_nothing_changes(self):
        bus = FakeBus()
        self.assertEqual((self.join(bus, runtime=None), bus.calls), ({}, []))
        self.assertEqual(self.join(FakeBus(error=BusError())), {"XDG_RUNTIME_DIR": "/run/user/7"})

    def test_the_folder_has_to_belong_to_the_user(self):
        with patch("skytux.session.os.getuid", return_value=7):
            for uid, folder in ((7, "/run/user/7"), (8, None)):
                with patch("skytux.session.os.stat", return_value=SimpleNamespace(st_uid=uid)):
                    self.assertEqual(session._runtime(), folder)
            with patch("skytux.session.os.stat", side_effect=FileNotFoundError):
                self.assertIsNone(session._runtime())


if __name__ == "__main__":
    unittest.main()
