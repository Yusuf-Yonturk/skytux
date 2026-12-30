"""Starts installed applications."""

import os
import re
import secrets
from functools import lru_cache

from .model import Job, Stop, plain
from .policy import tier

_NO_SYSTEMD = {f"org.freedesktop.DBus.Error.{name}" for name in ("ServiceUnknown", "NameHasNoOwner")}


def names(info):
    """The names its windows may report."""
    identity = (info.get_id() or "").removesuffix(".desktop")
    return identity, info.get_startup_wm_class() or identity, os.path.basename(info.get_executable() or "") or identity


def find(name):
    """The one installed application with this name or desktop file name."""
    from gi.repository import Gio

    wanted = name.strip().casefold()
    if not wanted:
        raise Stop("Which application?")
    ranks = [{} for _ in range(5)]
    for info in Gio.AppInfo.get_all():
        if not info.should_show():
            continue
        identity, window, program = (label.casefold() for label in names(info))
        titles = [label.casefold() for label in (info.get_name(), info.get_display_name()) if label]
        # The id comes first and is unique, so the names in the message below always work.
        for rank, matches in zip(ranks, (wanted.removesuffix(".desktop") == identity, wanted in titles, wanted == window,
                                         wanted == program,
                                         any(wanted in label for label in (identity, window, program, *titles)))):
            if matches:
                rank[info.get_id()] = info
    found = next(filter(None, ranks), {})
    if not found:
        raise Stop("No installed application has that name.")
    if len(found) > 1:
        choices = ", ".join(sorted(identity.removesuffix(".desktop") for identity in found)[:10])
        raise Stop(f"Several applications match. Use one of these names: {choices}")
    info, = found.values()
    if any(tier(label) == "never" for label in names(info)):
        raise Stop("This application is off limits.")
    return info


@lru_cache(maxsize=64)
def label(app):
    """The name the user knows this application by."""
    from gi.repository import Gio

    wanted, name = app.strip().casefold(), app.strip()
    known = [info for info in Gio.AppInfo.get_all() if wanted and wanted in map(
        str.casefold, (*names(info), info.get_name() or ""))]
    if known:
        name = next((info for info in known if info.should_show()), known[0]).get_name()
    elif name.count(".") > 1:
        name = name.rsplit(".", 1)[-1]
    return plain(name, 40)


def _expand(line, info, path=None):
    """Fill in the desktop file's field codes. Without a file to open, those for files go."""
    from gi.repository import GLib as glib

    values = {"%": "%", "c": info.get_name(), "k": info.get_filename() or ""}
    files = {} if path is None else {"%f": path, "%F": path, "%u": glib.filename_to_uri(path), "%U": glib.filename_to_uri(path)}
    filled = [files[part] if part in files else re.sub("%(.)", lambda code: values.get(code[1], ""), part) for part in line
              if part in files or not re.fullmatch("%[fFuUdDnNvmi]", part)]
    return filled if path is None or files.keys() & set(line) else [*filled, path]


def command(info, path=None):
    """The program's path, its command line and the folder to start it in, to open this file if there is one."""
    from gi.repository import GLib as glib

    if info.get_boolean("Terminal"):
        raise Stop("This application runs in a terminal. Open a terminal instead.")
    try:
        _, line = glib.shell_parse_argv(info.get_commandline() or "")
    except glib.Error:
        raise Stop("This application cannot be started.") from None
    line = _expand(line, info, path)
    program = line and glib.find_program_in_path(line[0])
    if not program:
        raise Stop("This application cannot be started.")
    return program, line, info.get_string("Path")


def start(bus, job, info, path=None):
    """Start it as a unit of its own, so that it outlives this program and cannot write into its output."""
    glib = bus.glib
    program, line, folder = command(info, path)
    variant = glib.Variant
    properties = [("Description", variant("s", info.get_name())), ("CollectMode", variant("s", "inactive-or-failed")),
                  ("ExitType", variant("s", "cgroup")),  # many launchers start the application and exit
                  # systemd would fill in variables here, which a desktop file does not ask for.
                  ("ExecStart", variant("a(sasb)", [(program, [part.replace("$", "$$") for part in line], False)]))]
    if folder:
        properties.append(("WorkingDirectory", variant("s", "-" + folder)))
    systemd = "org.freedesktop.systemd1"
    try:
        bus.call(systemd, "/org/freedesktop/systemd1", f"{systemd}.Manager", "StartTransientUnit",
                 "(ssa(sv)a(sa(sv)))", (f"app-skytux-{secrets.token_hex(8)}.service", "fail", properties, []),
                 Job(min(5, job.left), job.cancelled))
    except glib.Error as error:
        job.check()
        if bus.gio.DBusError.get_remote_error(error) in _NO_SYSTEMD:
            raise Stop("Opening applications needs a systemd user session. Ask the user to open it.") from None
        raise Stop("The application could not be started.") from None


# Kinds of files that only show something. Others might run what is in them, or the program for them might.
_DOCUMENTS = re.compile(r"(image|audio|video|font)/[^;]+|text/(plain|markdown|csv|tab-separated-values|html|rtf|x-log|css)"
                        r"|application/(pdf|rtf|json|xml|zip|gzip|x-tar|x-compressed-tar|x-7z-compressed|epub\+zip|x-krita|msword"
                        r"|vnd\.ms-(excel|powerpoint)|vnd\.oasis\.opendocument\.[\w-]+"
                        r"|vnd\.openxmlformats-officedocument\.[\w.-]+)")


def for_file(path):
    """The application in which the user opens files like this one."""
    from gi.repository import Gio, GLib as glib

    if not os.path.isabs(path) or not os.path.isfile(path):
        raise Stop("There is no such file. Give the full path.")
    try:
        about = Gio.File.new_for_path(path).query_info("standard::content-type", Gio.FileQueryInfoFlags.NONE, None)
    except glib.Error:
        raise Stop("The file cannot be read.") from None
    kind = about.get_content_type() or ""
    if not _DOCUMENTS.fullmatch(kind):
        raise Stop("This is no document, and opening it could run something. Tell the user where it is instead.")
    info = Gio.AppInfo.get_default_for_type(kind, False)
    if info is None or any(tier(label) == "never" for label in names(info)):
        raise Stop("The user has no application for this file. Tell them where it is instead.")
    return info


def check_file(path):
    """Raise Stop if this file cannot be opened for the user."""
    command(for_file(path), path)
