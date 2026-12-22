class SessionBus:
    def __init__(self):
        from gi.repository import Gio, GLib

        self.gio = Gio
        self.glib = GLib
        self._connection = None

    @property
    def connection(self):
        if self._connection is None:
            self._connection = self.gio.bus_get_sync(self.gio.BusType.SESSION)
        return self._connection

    def call(self, destination, path, interface, method, signature, args, job=None):
        if job is not None:
            job.check()
        timeout = 1000 if job is None else max(1, int(job.left * 1000))
        result = self.connection.call_sync(
            destination, path, interface, method, self.glib.Variant(signature, args), None,
            self.gio.DBusCallFlags.NO_AUTO_START, timeout, None,
        )
        return result.unpack()

    def owner(self, service, job):
        return self.call(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "GetNameOwner",
            "(s)", (service,), job,
        )[0]

    def names(self):
        service = "org.freedesktop.DBus"
        return self.call(service, "/org/freedesktop/DBus", service, "ListNames", "()", ())[0]
