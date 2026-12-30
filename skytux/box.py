"""A box at the top of the screen in which the user writes to the assistant without going to its window.

The window belongs to this process, so the policy never lets the assistant see it or type into it. What comes out of
it was typed by the user.
"""

import os
import sys
import time

from .model import Stop, plain

_ENGLISH = {"title": "Write to the assistant", "hint": "What shall I do?", "close": "Stop listening",
            "busy": "Another session is working"}
_TURKISH = {"title": "Asistana yaz", "hint": "Ne yapayım?", "close": "Dinlemeyi bitir",
            "busy": "Başka bir oturum çalışıyor"}

_CSS = b"""
window { background: transparent; }
.skytux { background: rgba(24, 26, 32, 0.96); border: 1px solid rgba(255, 122, 0, 0.5); border-radius: 21px;
          padding: 4px 8px; }
.skytux label { color: #ffffff; font-size: 14px; padding: 6px 8px 4px 8px; }
.skytux entry { color: #ffffff; caret-color: #ff7a00; background: transparent; border: none; box-shadow: none;
                outline: none; font-size: 14px; min-height: 32px; }
.skytux entry selection { background: #ff7a00; color: #181a20; }
.skytux button { color: #ffb066; background: transparent; border: none; box-shadow: none; text-shadow: none;
                 min-height: 28px; min-width: 28px; padding: 0; border-radius: 14px; }
.skytux button.word { background: rgba(255, 122, 0, 0.18); padding: 0 12px; }
.skytux button.main { background: #ff7a00; padding: 0 18px; }
.skytux button.main:hover { background: #ffb066; }
.skytux check { background: transparent; border: 1px solid rgba(255, 255, 255, 0.5); border-radius: 4px; box-shadow: none;
                min-width: 16px; min-height: 16px; }
.skytux check:checked { background: #ff7a00; border-color: #ff7a00; color: #ffffff; }
.skytux label.hint { color: rgba(255, 255, 255, 0.65); font-size: 12px; padding: 0 8px 6px 8px; }
.skytux button:hover { background: rgba(255, 122, 0, 0.25); }
"""
# The penguin of the pill.
_PENGUIN = b"""<svg xmlns="http://www.w3.org/2000/svg" width="28" height="28" viewBox="0 0 28 28">
<circle cx="14" cy="14" r="14" fill="#ff7a00"/><rect x="4" y="3" width="20" height="22" rx="10" fill="#14161b"/>
<g fill="white"><rect x="6" y="8" width="9" height="11" rx="4.5"/><rect x="13" y="8" width="9" height="11" rx="4.5"/>
<rect x="8" y="13" width="12" height="10" rx="5"/></g>
<g fill="#14161b"><rect x="10" y="11" width="3" height="4" rx="1.5"/><rect x="15" y="11" width="3" height="4" rx="1.5"/></g>
<rect x="11" y="16" width="6" height="4" rx="2" fill="#ff9d2e"/></svg>"""

WIDTH = 520
_PAUSE = 120  # seconds after which a text that nobody goes on with no longer keeps the box open

_draft = ""  # such a text. The next box has it again. It is never written anywhere.


def _blue(data):
    """The same in the color of the work in the background."""
    return (data.replace(b"255, 122, 0", b"47, 140, 255").replace(b"#ff7a00", b"#2f8cff").replace(b"#ffb066", b"#8cc4ff"))


def penguin(Gtk, GdkPixbuf, GLib, blue=False, size=28):
    try:
        loader = GdkPixbuf.PixbufLoader.new_with_type("svg")
        loader.set_size(size, size)
        loader.write(_blue(_PENGUIN) if blue else _PENGUIN)
        loader.close()
        return Gtk.Image.new_from_pixbuf(loader.get_pixbuf())
    except GLib.Error:
        return Gtk.Label(label="SkyTux")  # no SVG support installed


def register():
    """Give the windows of SkyTux its penguin, which a Wayland desktop only takes from a desktop file."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    folder = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "applications")
    icon = os.path.join(folder, "skytux.svg")
    entry = ("[Desktop Entry]\nType=Application\nName=SkyTux\nNoDisplay=true\nStartupWMClass=skytux\n"
             f'Icon={icon}\nExec=env "PYTHONPATH={root}" "{sys.executable}" -P -B -m skytux.settings\n')
    try:
        os.makedirs(folder, exist_ok=True)
        # The icon first, because the desktop looks for it as soon as the other file is there.
        for path, data in ((icon, _PENGUIN), (os.path.join(folder, "skytux.desktop"), entry.encode())):
            try:
                with open(path, "rb") as file:
                    if file.read() == data:
                        continue
            except FileNotFoundError:
                pass
            with open(f"{path}.{os.getpid()}", "wb") as file:
                file.write(data)
            os.replace(file.name, path)
    except OSError:
        pass  # then the desktop shows an icon of its own


def frame(window, width, blue=False):
    """Make this undecorated window a dark pill. Returns the box for what is in it, and a function that undoes the style."""
    from gi.repository import Gdk, Gtk

    window.set_keep_above(True)
    window.set_skip_taskbar_hint(True)
    window.set_type_hint(Gdk.WindowTypeHint.UTILITY)
    screen = window.get_screen()
    if screen.get_rgba_visual() is not None:
        window.set_visual(screen.get_rgba_visual())
    style = Gtk.CssProvider()
    style.load_from_data(_blue(_CSS) if blue else _CSS)
    Gtk.StyleContext.add_provider_for_screen(screen, style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    outside = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    outside.get_style_context().add_class("skytux")
    outside.set_size_request(width, -1)
    # The desktop opens every window in the middle, and only then can it be moved. The user does not see that.
    outside.set_opacity(0)
    window.set_titlebar(Gtk.Fixed())  # or KWin would put its own title bar on it for that moment
    window.add(outside)
    return outside, lambda: Gtk.StyleContext.remove_provider_for_screen(screen, style)


def reveal(outside):
    """Fade in what frame has made, once it is in its place."""
    from gi.repository import GLib

    def step():
        outside.set_opacity(min(1, outside.get_opacity() + 0.12))
        return outside.get_opacity() < 1

    if not outside.get_opacity():
        step()
        GLib.timeout_add(16, step)


def ask(job, say, seconds, place, waiting=lambda: True, busy=lambda: False):
    """Show the box, with what the assistant has to say, until the user answers.

    Returns the text, "" if the user closed the box, or None if there was no answer in that many seconds or waiting
    returned False. While busy returns True, another assistant session may be typing, and the box takes nothing.
    """
    global _draft
    import gi

    gi.require_version("Gdk", "3.0")
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gdk, GdkPixbuf, GLib, Gtk

    GLib.set_prgname("skytux")
    if not Gtk.init_check(None)[0]:
        raise Stop("Could not show the box.")
    language = next((os.environ[k] for k in ("LC_ALL", "LC_MESSAGES", "LANG") if os.environ.get(k)), "")
    words = _TURKISH if language.startswith("tr") else _ENGLISH
    window = Gtk.Window(title=words["title"], decorated=False, resizable=False)
    outside, undress = frame(window, WIDTH)
    if say := plain(say, 600).strip():
        outside.add(Gtk.Label(label=say, wrap=True, max_width_chars=60, xalign=0, selectable=False))
    row = Gtk.Box(spacing=4)
    outside.add(row)
    row.pack_start(penguin(Gtk, GdkPixbuf, GLib), False, False, 0)
    entry = Gtk.Entry(placeholder_text=words["hint"], max_length=4000, has_frame=False)
    entry.set_text(_draft)
    row.pack_start(entry, True, True, 0)
    close = Gtk.Button(label="\u2715", tooltip_text=words["close"], can_focus=False)
    row.pack_end(close, False, False, 0)

    answer = []
    entry.connect("activate", lambda _: entry.get_text().strip() and answer.append(entry.get_text().strip()))
    close.connect("clicked", lambda _: answer.append(""))
    window.connect("delete-event", lambda *_: answer.append("") or True)
    window.connect("key-press-event", lambda _, event: event.keyval == Gdk.KEY_Escape and not answer.append(""))
    written = start = time.monotonic()
    asked = -1.0  # when busy was asked last
    draft = entry.get_text()
    window.show_all()
    entry.select_region(-1, -1)  # showing it selects the draft, and the next key would replace it
    context = GLib.MainContext.default()
    placed = False
    try:
        while not answer:
            job.cancelled.wait(0.015)
            if job.cancelled.is_set():
                _draft = draft.strip()
                raise Stop("Cancelled.")
            now = time.monotonic()
            if now - asked >= 0.1:
                asked, closed = now, busy()
                if closed == entry.get_sensitive():
                    entry.set_sensitive(not closed)
                    entry.set_placeholder_text(words["busy" if closed else "hint"])
                    if not closed:
                        entry.grab_focus_without_selecting()
            while context.iteration(False):
                pass
            if entry.get_text() != draft:
                draft, written = entry.get_text(), now
            if not placed:
                # The desktop still moves it and gives it the keyboard for a moment after it has appeared.
                there = place()
                placed = there and now - start > 0.5 or now - start > 2
                if there or placed:
                    reveal(outside)
            over = not waiting() or now - start > seconds
            # Whoever is writing gets to finish.
            if over and (not draft.strip() or now - written > _PAUSE):
                _draft = draft.strip()
                return None
        _draft = ""
        return answer[0]
    finally:
        window.destroy()
        undress()
        while context.iteration(False):
            pass
