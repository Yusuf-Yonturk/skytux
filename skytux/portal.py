import os
import secrets
import stat
from contextlib import contextmanager
from pathlib import Path
from threading import Lock, Thread

from .model import Job, Rect, Stop


_SERVICE = "org.freedesktop.portal.Desktop"
_PATH = "/org/freedesktop/portal/desktop"
_REMOTE = "org.freedesktop.portal.RemoteDesktop"
_CAST = "org.freedesktop.portal.ScreenCast"
_REQUEST = "org.freedesktop.portal.Request"
_SESSION = "org.freedesktop.portal.Session"
_TOKEN = "portal-token"


@contextmanager
def _token_directory(create):
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    path = state.resolve() / "skytux"
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            if create:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=directory)
                except FileExistsError:
                    pass
            child = os.open(part, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        info = os.fstat(directory)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise PermissionError("The portal token directory must have mode 0700.")
        yield directory
    finally:
        os.close(directory)


def _read_token():
    try:
        with _token_directory(False) as directory:
            fd = os.open(_TOKEN, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, encoding="utf-8") as file:
                info = os.fstat(file.fileno())
                if (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                        and stat.S_IMODE(info.st_mode) == 0o600):
                    return file.read()
    except (OSError, UnicodeError):
        pass
    return None


def _forget_token():
    try:
        with _token_directory(False) as directory:
            os.unlink(_TOKEN, dir_fd=directory)
    except FileNotFoundError:
        pass


def _save_token(token):
    with _token_directory(True) as directory:
        name = f".{_TOKEN}-{secrets.token_hex(16)}"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        fd = os.open(name, flags, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                os.fchmod(file.fileno(), 0o600)
                file.write(token)
                file.flush()
                os.fsync(file.fileno())
            os.replace(name, _TOKEN, src_dir_fd=directory, dst_dir_fd=directory)
        except BaseException:
            os.unlink(name, dir_fd=directory)
            raise


class Portal:
    def __init__(self, bus):
        self.bus = bus
        self.session = None
        self.node = None
        self.monitor = None
        self.usable = True
        self._state_lock = Lock()
        self._watcher = None

    def _closed(self, _connection, sender, _path, _interface, _signal, _params, *_user_data):
        if sender != self._owner:
            return
        self.usable = False
        with self._state_lock:
            try:
                _forget_token()
            except OSError:
                pass

    def _watch_closed(self, session):
        bus = self.bus
        # The stdio server may be idle when the user revokes desktop access.
        context = bus.glib.MainContext.new()
        loop = bus.glib.MainLoop.new(context, False)
        context.push_thread_default()
        try:
            subscription = bus.connection.signal_subscribe(
                self._owner, _SESSION, "Closed", session, None, bus.gio.DBusSignalFlags.NONE, self._closed,
            )
        finally:
            context.pop_thread_default()
        thread = Thread(target=loop.run, daemon=True)
        self._watcher = context, loop, subscription, thread
        thread.start()

    def _check(self):
        if not self.usable:
            raise Stop("The portal session is no longer usable.")

    def _request(self, job, interface, method, options, prefix=(), signature=""):
        bus = self.bus
        connection = bus.connection
        token = "request_" + secrets.token_hex(16)
        path = f"{_PATH}/request/{self._sender}/{token}"
        options = options | {"handle_token": bus.glib.Variant("s", token)}
        response = []

        def receive(_connection, sender, _path, _interface, _signal, params, *_user_data):
            if sender == self._owner and not response:
                response.append(params.unpack())

        subscription = connection.signal_subscribe(
            self._owner, _REQUEST, "Response", path, None, bus.gio.DBusSignalFlags.NONE, receive,
        )
        request_path = path
        complete = False
        try:
            self._check()
            request_path, = bus.call(
                self._owner, _PATH, interface, method, f"({signature}a{{sv}})", (*prefix, options), job,
            )
            if request_path != path:
                raise Stop("The portal returned an unexpected request path.")
            while not response:
                self._check()
                job.check()
                if not self._context.iteration(False):
                    job.sleep(0.01)
            complete = True
            self._check()
            job.check()
            status, result = response[0]
            if status != 0:
                raise Stop("Desktop access was declined or cancelled.")
            return result
        finally:
            connection.signal_unsubscribe(subscription)
            if not complete:
                try:
                    bus.call(self._owner, request_path, _REQUEST, "Close", "()", ())
                except bus.glib.Error:
                    pass

    def connect(self, job):
        job.check()
        self._check()
        if self.session is not None:
            return
        bus = self.bus
        deadline = Job(min(job.left, 45), job.cancelled)
        self._context = bus.glib.MainContext.new()
        self._context.push_thread_default()
        connected = False
        try:
            try:
                self._owner = bus.owner(_SERVICE, deadline)
            except bus.glib.Error as error:
                if bus.gio.DBusError.get_remote_error(error) != "org.freedesktop.DBus.Error.NameHasNoOwner":
                    raise
                daemon = "org.freedesktop.DBus"
                bus.call(daemon, "/org/freedesktop/DBus", daemon, "StartServiceByName", "(su)",
                         (_SERVICE, 0), deadline)
                self._owner = bus.owner(_SERVICE, deadline)

            connection = bus.connection
            self._sender = connection.get_unique_name()[1:].replace(".", "_")
            token = "session_" + secrets.token_hex(16)
            session = f"{_PATH}/session/{self._sender}/{token}"
            self._watch_closed(session)
            self.session = session
            variant = bus.glib.Variant
            result = self._request(
                deadline, _REMOTE, "CreateSession", {"session_handle_token": variant("s", token)},
            )
            self.session = result["session_handle"]
            if self.session != session:
                raise Stop("The portal returned an unexpected session path.")

            remember = os.environ.get("SKYTUX_REMEMBER") != "0"  # KDE's dialog asks the user
            options = {"types": variant("u", 3), "persist_mode": variant("u", 2 if remember else 0)}
            restore = _read_token() if remember else None
            if restore:
                options["restore_token"] = variant("s", restore)
            self._request(deadline, _REMOTE, "SelectDevices", options, (session,), "o")
            self._request(
                deadline, _CAST, "SelectSources",
                {"types": variant("u", 1), "cursor_mode": variant("u", 1), "multiple": variant("b", False)},
                (session,), "o",
            )
            result = self._request(deadline, _REMOTE, "Start", {}, (session, ""), "os")
            if result.get("devices", 3) & 3 != 3:
                raise Stop("The user shared the screen without mouse and keyboard. Ask them to allow remote "
                           "interaction in the sharing dialog, then try again.")
            self.node, stream = result["streams"][0]
            self.monitor = Rect(*stream["position"], *stream["size"])
            with self._state_lock:
                self._check()
                if remember:
                    new_token = result.get("restore_token")
                    try:
                        if new_token:
                            _save_token(new_token)
                        elif restore:
                            _forget_token()
                    except OSError:
                        pass  # KDE asks again next time, but this session works
            connected = True
        except (bus.glib.Error, OSError, KeyError, IndexError, TypeError, ValueError):
            job.check()
            raise Stop("Could not open the desktop portal session.") from None
        finally:
            try:
                if not connected:
                    self._disconnect()
            finally:
                self._context.pop_thread_default()

    def pipewire_fd(self, job):
        job.check()
        self._check()
        bus = self.bus
        try:
            result, fds = bus.connection.call_with_unix_fd_list_sync(
                self._owner, _PATH, _CAST, "OpenPipeWireRemote",
                bus.glib.Variant("(oa{sv})", (self.session, {})), None,
                bus.gio.DBusCallFlags.NO_AUTO_START, max(1, min(1000, int(job.left * 1000))), None, None,
            )
            self._check()
            job.check()
            return fds.get(result.unpack()[0])
        except bus.glib.Error:
            job.check()
            self.usable = False
            raise Stop("The desktop session was lost. Try again.") from None

    def _notify(self, method, signature, args, job):
        # Without a job this lets go of a key or button, which has to be tried even after a failure.
        if job is not None:
            self._check()
        try:
            if job is not None:
                job = Job(min(1, job.left), job.cancelled)
            self.bus.call(self._owner, _PATH, _REMOTE, method, f"(oa{{sv}}{signature})",
                          (self.session, {}, *args), job)
        except self.bus.glib.Error:
            if job is not None:
                job.check()
            self.usable = False
            raise Stop("The desktop session was lost. Try again.") from None

    def move(self, point, job):
        x, y = point
        self._notify("NotifyPointerMotionAbsolute", "udd",
                     (self.node, float(x - self.monitor.x), float(y - self.monitor.y)), job)

    def move_by(self, distance, job):
        self._notify("NotifyPointerMotion", "dd", tuple(map(float, distance)), job)

    def button(self, button, state, job):
        self._notify("NotifyPointerButton", "iu", (button, state), job)

    def axis(self, axis, steps, job):
        self._notify("NotifyPointerAxisDiscrete", "ui", (axis, steps), job)

    def key(self, keysym, state, job):
        self._notify("NotifyKeyboardKeysym", "iu", (keysym, state), job)

    def _disconnect(self):
        if self._watcher is not None:
            context, loop, subscription, thread = self._watcher
            self._watcher = None

            def quit_loop(*_user_data):
                loop.quit()
                return False

            source = self.bus.glib.idle_source_new()
            source.set_callback(quit_loop)
            source.attach(context)
            thread.join()
            self.bus.connection.signal_unsubscribe(subscription)
        if self.session is not None:
            try:
                self.bus.call(self._owner, self.session, _SESSION, "Close", "()", ())
            except self.bus.glib.Error:
                pass
        self.session = self.node = self.monitor = None

    def pause(self):
        """Give up the access until the next connect, if the desktop will then grant it without asking again."""
        if self.session is None or os.environ.get("SKYTUX_REMEMBER") == "0" or not _read_token():
            return False
        self._disconnect()
        return True

    def close(self):
        self._disconnect()
        self.usable = False
