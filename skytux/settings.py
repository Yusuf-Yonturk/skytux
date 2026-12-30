"""What the user has decided for good, and a window of its own in which they can change it.

The window never belongs to the assistant: the policy does not let it see or click in the windows of SkyTux.
"""

import os
import subprocess
import sys
from pathlib import Path

from . import apps, consent, update
from .model import plain
from .policy import EVERYTHING

_WORDS = {
    "en": {
        "title": "SkyTux settings",
        "results": "When work in the background is done",
        "ask": "Ask me before opening the files",
        "open": "Open the files without asking",
        "updates": "New versions of SkyTux",
        "auto": "Install by itself",
        "each": "Ask me about each one",
        "fixed": "SKYTUX_UPDATES in the configuration of the server decides this.",
        "apps": "Applications it may use without asking",
        "none": "None yet. The permission window adds one when you choose \"Always\".",
        "every": "All applications",
        "remove": "Remove",
        "now": "Changes count at once. An application you remove is asked about again.",
        "failed": "Could not save this.",
    },
    "tr": {
        "title": "SkyTux ayarları",
        "results": "Arka plandaki iş bitince",
        "ask": "Dosyaları açmadan önce bana sor",
        "open": "Dosyaları sormadan aç",
        "updates": "SkyTux'un yeni sürümleri",
        "auto": "Kendiliğinden kurulsun",
        "each": "Her birini bana sor",
        "fixed": "Buna sunucunun ayarındaki SKYTUX_UPDATES karar veriyor.",
        "apps": "Sormadan kullanabildiği uygulamalar",
        "none": "Henüz yok. İzin penceresinde \"Her zaman\" dediklerin buraya eklenir.",
        "every": "Bütün uygulamalar",
        "remove": "Kaldır",
        "now": "Değişiklikler hemen geçerli olur. Kaldırdığın uygulama için yeniden sorulur.",
        "failed": "Bu kaydedilemedi.",
    },
}


def language():
    name = next((os.environ[k] for k in ("LC_ALL", "LC_MESSAGES", "LANG") if os.environ.get(k)), "")
    return "tr" if name.startswith("tr") else "en"


def _file():
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "skytux" / "results"


def _results():
    try:
        return _file().read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def opens():
    """Whether the files of finished background work open without a question."""
    return _results() == "open"


def offered():
    """Whether the user has already been offered that choice."""
    return _results() in ("ask", "open")


def set_opens(value):
    consent.write(_file(), "open\n" if value else "ask\n")


def show():
    """Open the window in a process of its own, which outlives this one. Returns that process."""
    return subprocess.Popen(
        [sys.executable, "-P", "-B", "-m", "skytux.settings"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True,
        env={**os.environ, "PYTHONPATH": os.path.dirname(os.path.dirname(os.path.abspath(__file__)))})


def build():
    """Make the window. The caller shows it."""
    from gi.repository import Gtk, Pango

    words = _WORDS[language()]
    window = Gtk.Window(title=words["title"], default_width=440, resizable=False)
    page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, border_width=20)
    window.add(page)
    trouble = Gtk.Label(xalign=0, no_show_all=True)

    def save(change, *args):
        try:
            change(*args)
            trouble.hide()
        except OSError:
            trouble.set_text(words["failed"])
            trouble.show()

    def heading(name):
        label = Gtk.Label(xalign=0, margin_top=0 if not page.get_children() else 14)
        label.set_markup(f"<b>{words[name]}</b>")
        page.add(label)

    def choice(first, second, value, change):
        """Two buttons of which one is on. value says whether that is the second, or is None for neither."""
        buttons = [Gtk.RadioButton.new_with_label(None, words[first])]
        buttons.append(Gtk.RadioButton.new_with_label_from_widget(buttons[0], words[second]))
        hidden = Gtk.RadioButton.new_from_widget(buttons[0])  # is on while nothing has been decided
        (hidden if value is None else buttons[value]).set_active(True)
        for number, button in enumerate(buttons):
            button.connect("toggled", lambda b, n: b.get_active() and save(change, bool(n)), number)
            page.add(button)
        return buttons

    heading("results")
    choice("ask", "open", opens(), set_opens)
    heading("updates")
    mode = update.mode()
    buttons = choice("each", "auto", {"ask": False, "auto": True}.get(mode),
                     lambda auto: update.remember("auto" if auto else "ask"))
    if "SKYTUX_UPDATES" in os.environ:
        for button in buttons:
            button.set_sensitive(False)
        page.add(Gtk.Label(label=words["fixed"], xalign=0, wrap=True, max_width_chars=50))
    heading("apps")
    rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    pane = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True, max_content_height=260)
    pane.add(rows)
    page.add(pane)

    def fill():
        for row in rows.get_children():
            rows.remove(row)
        allowed = sorted(consent.load(), key=lambda app: (app != EVERYTHING, app))
        for app in allowed:
            row = Gtk.Box(spacing=8)
            name = words["every"] if app == EVERYTHING else apps.label(app)
            row.pack_start(Gtk.Label(label=name, xalign=0, ellipsize=Pango.EllipsizeMode.END, tooltip_text=plain(app, 200)),
                           True, True, 0)
            button = Gtk.Button(label=words["remove"])
            button.connect("clicked", lambda _, app=app: (save(consent.forget, app), fill()))
            row.pack_end(button, False, False, 0)
            rows.add(row)
        if not allowed:
            rows.add(Gtk.Label(label=words["none"], xalign=0, wrap=True, max_width_chars=50))
        rows.show_all()

    fill()
    note = Gtk.Label(label=words["now"], xalign=0, wrap=True, max_width_chars=50, margin_top=10)
    note.get_style_context().add_class("dim-label")
    page.add(note)
    page.add(trouble)
    return window


def main():
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import GLib, Gtk

    from . import box, session

    session.join()
    GLib.set_prgname("skytux")
    if not Gtk.init_check(None)[0]:
        return 1
    box.register()
    window = build()
    window.connect("destroy", Gtk.main_quit)
    window.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
