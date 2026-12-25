"""Finds the desktop session when the assistant starts this program without it.

Codex and ChatGPT, for example, pass on little more than HOME and PATH.
"""

import os

from .bus import SessionBus

_NAMES = ("DBUS_SESSION_BUS_ADDRESS", "WAYLAND_DISPLAY", "DISPLAY", "XAUTHORITY", "HYPRLAND_INSTANCE_SIGNATURE",
          "XDG_CURRENT_DESKTOP", "XDG_SESSION_TYPE", "XDG_CONFIG_HOME", "XDG_DATA_DIRS", "XDG_DATA_HOME", "XDG_STATE_HOME")


def _runtime():
    """The folder that systemd makes for every user who is logged in."""
    folder = f"/run/user/{os.getuid()}"
    try:
        return folder if os.stat(folder).st_uid == os.getuid() else None
    except OSError:
        return None


def _shared(bus):
    """The variables that the desktop gave to systemd for the programs it starts."""
    systemd = "org.freedesktop.systemd1"
    try:
        lines, = bus.call(systemd, "/org/freedesktop/systemd1", "org.freedesktop.DBus.Properties", "Get", "(ss)",
                          (f"{systemd}.Manager", "Environment"))
    except bus.glib.Error:
        return {}
    return dict(line.split("=", 1) for line in lines if "=" in line)


def join(bus=None):
    """Fill in what is missing. What the assistant did pass on stays as it is."""
    if not os.environ.get("XDG_RUNTIME_DIR") and (folder := _runtime()):
        os.environ["XDG_RUNTIME_DIR"] = folder
    if os.environ.get("WAYLAND_DISPLAY") or not os.environ.get("XDG_RUNTIME_DIR"):
        return
    shared = _shared(bus or SessionBus())
    for name in _NAMES:
        if shared.get(name) and not os.environ.get(name):
            os.environ[name] = shared[name]
