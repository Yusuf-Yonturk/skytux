"""A second desktop that is on no monitor, with a mouse and keyboard of its own. It is one of KDE, also where the user has GNOME.

The assistant can work there while the user goes on with something else. It is a KWin of its own on a message bus of its
own, so the programs in it know nothing of the user's desktop. They do share the user's files.
"""

import fcntl
import json
import mmap
import os
import re
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import apps
from .bus import SessionBus
from .desktop import Desktop
from .gnome import Gnome
from .kwin import KWin
from .model import Rect, Stop
from .panel import Panel
from .policy import is_browser
from .wayland import Wayland, fixed, string, uints

_SIZE = 1440, 900
_PREFIX = "skytux-hidden-"
# The numbers Qt has for the ways in which KWin may lay out a pixel.
_ORDERS = {4: "BGRX", 5: "BGRX", 6: "BGRX", 16: "RGBX", 17: "RGBX", 18: "RGBX"}
_LOST = "The background desktop has ended. Call open with background to start a new one."
# All that the programs there get of this one's environment. The assistant may have given it keys and passwords.
_KNOWN = {"HOME", "PATH", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE", "TZ", "XDG_DATA_DIRS", "XDG_DATA_HOME",
          "XDG_CONFIG_DIRS", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", "XDG_CURRENT_DESKTOP", "KDE_FULL_SESSION",
          "KDE_SESSION_VERSION"}
# With its own files a browser would hand every page to the one on the user's screen. Without them it starts as if new.
_PROFILES = (".config/BraveSoftware", ".config/google-chrome", ".config/chromium", ".config/microsoft-edge",
             ".config/vivaldi", ".config/opera", ".config/mozilla", ".mozilla", ".librewolf", ".zen", ".config/zen")
_TOLD = ("DBUS_SESSION_BUS_ADDRESS", "WAYLAND_DISPLAY")
# Runs inside and starts the programs. When it ends, so does the desktop.
_RUNNER = """import json, os, subprocess, sys, time
folder, own = sys.argv[1], json.loads(sys.argv[2])
with open(folder + "/told.new", "w") as file:
    json.dump({name: os.environ[name] for name in %r}, file)
os.rename(folder + "/told.new", folder + "/told")
environment = {name: value for name, value in os.environ.items() if not name.startswith("KWIN_")}
del environment["XDG_CONFIG_HOME"]  # that one is KWin's
environment |= own | {"XDG_SESSION_TYPE": "wayland", "QT_QPA_PLATFORM": "wayland"}
programs, quiet = [], subprocess.DEVNULL
# Without waiting, because the server may be gone already. Then there is nothing to read, and this ends.
orders = os.open(folder + "/orders", os.O_RDONLY | os.O_NONBLOCK)
os.set_blocking(orders, True)
with open(orders) as orders:
    for order in orders:
        order = json.loads(order)
        try:
            programs.append(subprocess.Popen(order["command"], env=environment, cwd=order["folder"], stdin=quiet,
                                             stdout=quiet, stderr=quiet, start_new_session=True))
        except OSError:
            pass
for program in programs:
    program.terminate()
until = time.monotonic() + 1.5
while time.monotonic() < until and any(program.poll() is None for program in programs):
    time.sleep(0.02)
""" % (_TOLD,)
# Without any services to start. A second wallet or document service on the same files as the user's could do damage, and
# there is nobody here to answer their questions.
_BUS = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig><type>session</type><listen>unix:dir={folder}</listen><auth>EXTERNAL</auth>
<policy context="default"><allow send_destination="*" eavesdrop="true"/><allow eavesdrop="true"/><allow own="*"/></policy>
</busconfig>
"""


class _Bus(SessionBus):
    def __init__(self, address):
        super().__init__()
        flags = self.gio.DBusConnectionFlags
        self._connection = self.gio.DBusConnection.new_for_address_sync(
            address, flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION, None, None)
        self._connection.set_exit_on_close(False)


class Session:
    """The processes of the hidden desktop."""

    def __init__(self, job, keyboard=None):
        for program, package in (("kwin_wayland", "KWin, the package kwin"), ("dbus-run-session", "D-Bus"), ("bwrap", "bubblewrap")):
            if not shutil.which(program):
                raise Stop(f"Working in the background needs {package}, which is not installed. See the README.")
        self._closing = threading.Lock()
        self._orders = None
        self._process = None
        runtime = os.environ["XDG_RUNTIME_DIR"]
        self._sweep(runtime)
        self.folder = Path(tempfile.mkdtemp(prefix=_PREFIX, dir=runtime))
        self._held = self._hold(self.folder)
        try:
            self._start(job, keyboard)
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _hold(folder):
        """Mark this folder as in use for as long as this process lives. Returns None if another one does."""
        held = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(held)
            return None
        return held

    def _sweep(self, runtime):
        """Remove what is left of a process that could not clean up."""
        for folder in Path(runtime).glob(f"{_PREFIX}*"):
            try:
                if time.time() - folder.stat().st_mtime < 60:
                    continue  # it may be another session's, which has not marked it yet
                held = self._hold(folder)
            except OSError:
                continue
            if held is not None:
                shutil.rmtree(folder, ignore_errors=True)
                os.close(held)

    def _start(self, job, keyboard):
        folder = self.folder
        config = folder / "config"
        run = folder / "run"
        for path in (config, run):
            path.mkdir(mode=0o700)
        (config / "kdeglobals").write_text("[KDE]\nAnimationDurationFactor=0\n")
        (folder / "bus.conf").write_text(_BUS.format(folder=run))
        own = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        # The same keyboard layout. One in the user's own file may be left from a time with KDE.
        if keyboard is not None:
            (config / "kxkbrc").write_text(keyboard)
        elif (own / "kxkbrc").is_file():
            shutil.copyfile(own / "kxkbrc", config / "kxkbrc")
        os.mkfifo(folder / "orders", 0o600)
        # Open for both, because otherwise this would wait for the reader.
        self._orders = os.open(folder / "orders", os.O_RDWR | os.O_CLOEXEC)
        (folder / "runner.py").write_text(_RUNNER)
        plain = {name: value for name, value in os.environ.items() if name in _KNOWN or name.startswith("LC_")}
        own = {name: plain[name] for name in ("XDG_CONFIG_HOME",) if name in plain}
        # These two let this process take pictures and move the mouse there. They mean nothing for the user's desktop.
        rights = {"KWIN_WAYLAND_NO_PERMISSION_CHECKS": "1", "KWIN_SCREENSHOT_NO_PERMISSION_CHECKS": "1"}
        runner = shlex.join([sys.executable, "-I", str(folder / "runner.py"), str(folder), json.dumps(own)])
        # A box around all of it: nothing in it outlives it or this process, and the user's desktop is out of its reach.
        # The user's files are not.
        command = ["bwrap", "--die-with-parent", "--unshare-pid", "--dev-bind", "/", "/", "--proc", "/proc",
                   "--tmpfs", str(folder.parent), "--bind", str(folder), str(folder)]
        for profile in _PROFILES:
            if (path := Path.home() / profile).is_dir():
                command += ["--tmpfs", str(path.resolve())]
        command += ["--", "dbus-run-session", f"--config-file={folder / 'bus.conf'}", "--", "kwin_wayland", "--virtual",
                    "--width", str(_SIZE[0]), "--height", str(_SIZE[1]), "--no-lockscreen", "--no-global-shortcuts"]
        # Without X11: its locks and sockets are in /tmp, and a KWin that sees no process of the user would remove theirs.
        command += ["--exit-with-session", runner]
        try:
            self._process = subprocess.Popen(
                command, env={**plain, **rights, "XDG_CONFIG_HOME": str(config), "XDG_RUNTIME_DIR": str(run)},
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            raise Stop("The background desktop could not be started.") from None
        until = time.monotonic() + 15
        while not (folder / "told").exists():
            if self._process.poll() is not None or time.monotonic() > until:
                raise Stop("The background desktop could not be started.")
            job.sleep(0.02)
        told = json.loads((folder / "told").read_text())
        self.address, self.display = told[_TOLD[0]], str(run / told[_TOLD[1]])

    @property
    def running(self):
        process = self._process
        return process is not None and process.poll() is None

    def run(self, program, line, folder):
        order = json.dumps({"command": [program, *line[1:]], "folder": folder or str(Path.home())}) + "\n"
        with self._closing:
            if self._orders is None:
                raise Stop(_LOST)
            os.write(self._orders, order.encode())

    def close(self):
        """End the programs, first politely, and then the desktop."""
        with self._closing:  # the user may stop the work at the moment it is over
            if self._orders is not None:
                os.close(self._orders)
                self._orders = None
            if self._process is not None:
                try:
                    self._process.wait(3)
                except subprocess.TimeoutExpired:
                    self._process.kill()  # and with it everything in the box
                self._process.wait()
                self._process = None
            if self._held is not None:
                shutil.rmtree(self.folder, ignore_errors=True)
                os.close(self._held)
                self._held = None


_NOWHERE = "/"  # stands for a program that is not there
_SHARED = {"/usr/bin", "/bin", "/usr/local/bin", "/opt", "/usr/lib", "/usr/share", str(Path.home() / ".local/bin")}


def _browsers():
    """Where the programs of the installed browsers are."""
    from gi.repository import Gio

    return set().union(*(_homes(_program(info)[0]) for info in Gio.AppInfo.get_all()
                         if "WebBrowser" in _kinds(info) or any(map(is_browser, apps.names(info)))))


def _kinds(info):
    return set((info.get_categories() or "").split(";"))


def _program(info):
    """The program in its command, without what only sets variables for it, and whether an interpreter runs it."""
    try:
        line = shlex.split(info.get_commandline() or "")
    except ValueError:
        line = []
    if line and os.path.basename(line[0]) == "env":
        line = [part for part in line[1:] if "=" not in part and not part.startswith("-")]
    if line and re.fullmatch(r"(python|java|node|electron|perl|ruby|bash|sh)[\d.]*", os.path.basename(line[0])):
        return next((part for part in line[1:] if os.path.isfile(part)), ""), True
    return line[0] if line else "", False


def _homes(program):
    """The folders in which this program is, or its own path if it shares the folder with others."""
    path = os.path.realpath(shutil.which(program) or _NOWHERE)
    try:
        with open(path, "rb") as file:
            script = file.read(20000)
    except OSError:
        return set()
    homes = {path if os.path.dirname(path) in _SHARED else os.path.dirname(path)}
    if script.startswith(b"#!"):  # it only starts the real one, and names it
        found = re.findall(r"/(?:opt|usr/lib|usr/share)/[\w.+/-]+", script.decode(errors="replace"))
        homes |= {folder for name in found for folder in (name.rstrip("/"), os.path.dirname(name)) if folder not in _SHARED}
    return homes


def _runs(program, interpreted=False):
    """Whether the user has this program running, perhaps without a window."""
    homes = {program} - {""} if interpreted else _homes(program)
    here = os.readlink("/proc/self/ns/pid")
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                if os.readlink(entry / "ns/pid") != here:
                    continue  # in a box, such as the one of the hidden desktop itself
                running = os.readlink(entry / "exe").removesuffix(" (deleted)")
                # Many share one Electron or Python, which is told on its command line what to run.
                told = (entry / "cmdline").read_bytes()[:4000].decode(errors="replace").split("\0")[:8]
            except OSError:
                continue
            if {running, os.path.dirname(running), *(part for part in told if part.startswith("/"))} & homes:
                return True
    return False


class Shell(KWin):
    """The hidden KWin. Has the methods with which Desktop asks the user's one."""

    def __init__(self, session, panel, front):
        super().__init__(_Bus(session.address))
        self._session = session
        self._front = front
        self.glow = panel

    def refuse(self, job, info):
        """Some programs give everything to the copy that is already running, and that would be on the user's screen."""
        program, interpreted = _program(info)
        names = {part for name in apps.names(info) for part in (name.casefold(), name.rsplit(".", 1)[-1].casefold())} - {""}
        # Web pages that a browser has installed as applications start the browser too.
        if (any(map(is_browser, names)) or "WebBrowser" in _kinds(info) or "--app-id=" in (info.get_commandline() or "")
                or _homes(program) & _browsers()):
            raise Stop("Browsers and web applications do not work in the background yet, because they would open on the "
                       "user's screen. Use them without background.")
        if os.path.basename(program) in ("flatpak", "snap"):
            raise Stop("Flatpak and Snap applications do not work in the background yet. Use this one without background.")
        # Those of KDE and GNOME look for the other copy on the message bus, and here they find none.
        if {"KDE", "GNOME"} & _kinds(info):
            return
        if _runs(program, interpreted) or any(
                {window.app.casefold(), window.app.rsplit(".", 1)[-1].casefold()} & names
                for window in self._front.look(job).windows):
            raise Stop("The user has this application running, so it would open on their screen. Ask them to close it, or "
                       "use it without background.")

    def disconnect(self):
        """Close the connection. If the other end is first, it stays open for as long as this process lives."""
        try:
            self.bus.connection.close_sync(None)
        except self.bus.glib.Error:
            pass  # the other end has closed it

    def start(self, job, program, line, folder):
        job.check()
        self._session.run(program, line, folder)

    def locked(self, job):
        job.check()
        return False


class Track:
    """Where the assistant's mouse is and where it pressed last, for the window in which the user watches."""

    _FORM = "=6d"

    def __init__(self, folder, write=False):
        file = os.open(os.path.join(folder, "mouse"), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC if write else os.O_RDONLY | os.O_CLOEXEC,
                       0o600)
        try:
            if write:
                os.ftruncate(file, struct.calcsize(self._FORM))
            self._memory = mmap.mmap(file, struct.calcsize(self._FORM), prot=mmap.PROT_READ | (mmap.PROT_WRITE if write else 0))
        finally:
            os.close(file)

    def moved(self, x, y):
        struct.pack_into("=3d", self._memory, 0, x, y, time.monotonic())

    def pressed(self):
        x, y, _ = struct.unpack_from("=3d", self._memory)
        struct.pack_into("=3d", self._memory, 24, x, y, time.monotonic())

    def read(self):
        """x, y and when it was moved there, then the same for the last press. The time is 0 if there was none."""
        return struct.unpack_from(self._FORM, self._memory)


class Hands:
    """The mouse and keyboard of the hidden desktop. Has the methods of the portal."""

    node = None

    def __init__(self, session):
        self._session = session
        self._wayland = None
        self._track = Track(session.folder, write=True) if hasattr(session, "folder") else None
        self.monitor = Rect(0, 0, *_SIZE)
        self._ended = False

    @property
    def usable(self):
        return not self._ended and self._session.running

    def connect(self, job):
        job.check()
        if not self.usable:
            raise Stop(_LOST)
        if self._wayland is None:
            wayland = Wayland(self._session.display)
            try:
                self._input = wayland.bind("org_kde_kwin_fake_input", 6)
                wayland.send(self._input, 0, string("SkyTux") + string("works in the background"))
                wayland.sync()
            except BaseException:
                wayland.close()
                raise
            self._wayland = wayland

    def _send(self, job, opcode, payload):
        # Without a job this lets go of a key or button, which has to be tried even after a failure.
        if job is not None:
            job.check()
        if self._wayland is None:
            raise Stop(_LOST)
        try:
            self._wayland.send(self._input, opcode, payload)
            self._wayland.sync()
        except Stop:
            self._ended = True
            raise Stop(_LOST) from None

    def move(self, point, job):
        self._send(job, 9, fixed(point[0]) + fixed(point[1]))
        if self._track is not None:
            self._track.moved(*point)

    def button(self, button, state, job):
        self._send(job, 2, uints(button, state))
        if state and self._track is not None:
            self._track.pressed()

    def axis(self, axis, steps, job):
        self._send(job, 3, uints(axis) + fixed(steps))

    def press(self, code, state, job):
        """A key by its number on the keyboard, so that this desktop's own layout and modifiers count."""
        self._send(job, 10, uints(code, state))

    def key(self, keysym, state, job):
        self._send(job, 12, uints(keysym, state))

    def pause(self):
        return False  # nothing of the user's is shared

    def close(self):
        self._ended = True
        if self._wayland is not None:
            self._wayland.close()
            self._wayland = None
        self._session.close()


class Pictures:
    """Has the methods of the camera."""

    def __init__(self, bus):
        self._bus = bus

    def picture(self, job, patience=0.2, pointer=False):
        from PIL import Image

        job.check()
        bus, chunks = self._bus, []
        options = {"include-cursor": bus.glib.Variant("b", pointer)}
        reader, writer = os.pipe()

        def read():
            with open(reader, "rb") as file:
                chunks.append(file.read())

        thread = threading.Thread(target=read, daemon=True)
        thread.start()
        try:
            handles = bus.gio.UnixFDList.new()
            index = handles.append(writer)
        finally:
            os.close(writer)
        try:
            answer, _ = bus.connection.call_with_unix_fd_list_sync(
                "org.kde.KWin", "/org/kde/KWin/ScreenShot2", "org.kde.KWin.ScreenShot2", "CaptureArea",
                bus.glib.Variant("(iiuua{sv}h)", (0, 0, *_SIZE, options, index)), None, bus.gio.DBusCallFlags.NO_AUTO_START,
                max(1, int(min(5, job.left) * 1000)), handles, None)
        except bus.glib.Error:
            job.check()
            raise Stop("The background desktop gave no picture.") from None
        finally:
            del handles  # it has a copy of the writing end, and reading ends only when that is closed
        thread.join(max(0.1, min(5, job.left)))
        job.check()
        about = answer.unpack()[0]
        try:
            return Image.frombytes("RGB", (about["width"], about["height"]), chunks[0], "raw",
                                   _ORDERS[about["format"]], about["stride"])
        except (IndexError, KeyError, ValueError):
            raise Stop("The background desktop gave no picture.") from None

    def rest(self):
        pass


class Hidden(Desktop):
    alone = True  # the user cannot reach the mouse there

    def __init__(self, front, shell, stopped):
        from .model import Job

        self._front = front
        self._stopped = stopped
        self.stopped = False  # whether the user has ended it
        self.job = None  # the call that is running
        self.held = False  # whether the user is working there themselves
        self.touched = False  # whether they have done so since the assistant last looked
        self._session = Session(Job(20), shell.keyboard() if isinstance(shell, Gnome) else None)
        try:
            self._panel = Panel(self._stop, self._session.address, self._session.display, self._hold)
            shown = Shell(self._session, self._panel, shell)
            super().__init__(shell=shown, portal=Hands(self._session), camera=Pictures(shown.bus))
        except BaseException:
            if hasattr(self, "_panel"):
                self._panel.close()
            self._session.close()
            raise

    def _stop(self):
        """The user has pressed the button. This comes from another thread, perhaps in the middle of a call."""
        self.stopped = True
        self._stopped()
        if self.job is not None:
            self.job.cancelled.set()
        if hasattr(self, "_shell"):  # it may still be starting
            self._shell.disconnect()
        self._session.close()

    def _hold(self, on):
        """The user has turned the switch in the window. This comes from another thread too."""
        if on:
            self.touched = self.held = True
            if self.job is not None:
                self.job.cancelled.set()
        else:
            self.held = False

    def wait(self, job):
        """Until the user has turned it off again."""
        while self.held:
            job.sleep(0.1)

    def raise_own(self, job):
        self._front.raise_own(job)  # questions come up where the user is

    def close(self, files=None):
        """End it. With files, the work is done: the bar then says so, and opens them or asks first.

        Returns whether the user was told.
        """
        try:
            self._shell.disconnect()
            super().close()
        finally:
            self._session.close()
            if files is None:
                self._panel.close()
        return files is not None and self._panel.finish(files)
