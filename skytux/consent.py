"""The user's own answer to "may the assistant use this application?".

The window belongs to this process, and the policy never lets the assistant see or click it. An answer passed on
by the assistant would not do: text on a web page could talk it into claiming one.
"""

import json
import os
import time
import unicodedata
from pathlib import Path

from .model import Stop

_ENGLISH = {
    "title": "SkyTux permission",
    "question": "May the AI assistant see and use {app}?",
    "plain": "What it sees goes to the assistant's provider, and in {app} it can do whatever you can: send, buy, "
             "delete. Text on the screen may mislead it.",
    "risky": "Careful: {app} can run commands or change the system. What the assistant sees goes to its provider, "
             "and text on the screen may mislead it into doing damage. If the assistant itself runs in {app}, it "
             "could answer its own permission prompts.",
    "all": "\"All applications\" also covers terminals and system settings, and you are not asked again. Password "
           "managers stay off limits as far as they are recognized. Moving the mouse interrupts what the assistant is "
           "doing.",
    "look": "It wants to look at the window: {title}",
    "steps": "It wants to do these {count} steps in: {title}",
    "deny": "Deny",
    "now": "This time",
    "app": "Always",
    "every": "All applications",
}
_TURKISH = {
    "title": "SkyTux izni",
    "question": "Yapay zeka asistanı {app} uygulamasını görüp kullanabilsin mi?",
    "plain": "Gördükleri asistanın sağlayıcısına gider ve {app} içinde senin yapabildiğin her şeyi yapabilir: "
             "gönderme, satın alma, silme. Ekrandaki yazılar onu yanıltabilir.",
    "risky": "Dikkat: {app} komut çalıştırabilir ya da sistemi değiştirebilir. Asistanın gördükleri sağlayıcısına "
             "gider ve ekrandaki yazılar onu yanıltıp zarar verdirebilir. Asistanın kendisi {app} içinde "
             "çalışıyorsa kendi izin sorularını da yanıtlayabilir.",
    "all": "\"Bütün uygulamalar\" terminalleri ve sistem ayarlarını da kapsar, bir daha sorulmaz. Parola "
           "yöneticileri tanınabildikleri ölçüde yasak kalır. Fareyi oynatmak asistanın o an yaptığı işi "
           "yarıda keser.",
    "look": "Şu pencereye bakmak istiyor: {title}",
    "steps": "Şu pencerede {count} adım yapmak istiyor: {title}",
    "deny": "Reddet",
    "now": "Bu sefer",
    "app": "Her zaman",
    "every": "Bütün uygulamalar",
}


def _file():
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "skytux" / "allowed"


def load():
    try:
        lines = _file().read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return set()
    return {line.strip().casefold() for line in lines} - {""}


def remember(app):
    apps = load() | {app.casefold()}
    path = _file()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    draft = path.with_suffix(".new")
    draft.write_text("".join(f"{name}\n" for name in sorted(apps)), encoding="utf-8")
    draft.chmod(0o600)
    draft.replace(path)


def _plain(text, limit):
    text = "".join(c if unicodedata.category(c)[0] != "C" else " " for c in text)
    return text if len(text) <= limit else text[:limit] + "..."


def ask(job, window, tier, steps=None, raise_window=lambda: None):
    """Show the risks and return the user's choice: "now", "app", "all", or None for a refusal.

    No answer within 60 seconds is a refusal.
    """
    import gi

    gi.require_version("Gdk", "3.0")
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gdk, GLib, Gtk

    GLib.set_prgname("skytux")
    if not Gtk.init_check(None)[0]:
        raise Stop("Could not show the permission window.")
    language = next((os.environ[k] for k in ("LC_ALL", "LC_MESSAGES", "LANG") if os.environ.get(k)), "")
    words = _TURKISH if language.startswith("tr") else _ENGLISH
    dialog = Gtk.Dialog(title=words["title"])
    dialog.set_keep_above(True)
    dialog.set_type_hint(Gdk.WindowTypeHint.DIALOG)
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        dialog.set_resizable(False)  # Hyprland makes room for other windows by squeezing the ones the user has open
    choices = {1: "now", 2: "app", 3: "all"}
    buttons = [dialog.add_button(words[name], response)
               for response, name in ((Gtk.ResponseType.REJECT, "deny"), (1, "now"), (2, "app"), (3, "every"))]
    # The user may be typing or clicking when this appears; that must not become an answer.
    for button in buttons:
        button.set_can_focus(False)
    for button in buttons[1:]:
        button.set_sensitive(False)
    box = dialog.get_content_area()
    box.set_spacing(12)
    box.set_border_width(18)
    app, title = _plain(window.app, 60), _plain(window.title, 80)
    title = title or app  # GNOME tells titles only while the screen is shared
    action = words["look"].format(title=title) if steps is None else words["steps"].format(count=len(steps), title=title)
    question = Gtk.Label(wrap=True, max_width_chars=60, xalign=0)
    question.set_markup(f"<b>{GLib.markup_escape_text(words['question'].format(app=app))}</b>")
    box.add(question)
    for line in (words[tier].format(app=app), words["all"], action):
        box.add(Gtk.Label(label=line, wrap=True, max_width_chars=60, xalign=0))
    if steps is not None:
        text = Gtk.TextView(editable=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        text.get_buffer().set_text("\n".join(json.dumps(step, ensure_ascii=False) for step in steps))
        pane = Gtk.ScrolledWindow(min_content_height=120, min_content_width=520)
        pane.set_overlay_scrolling(False)
        pane.add(text)
        box.add(pane)
    answer = []
    dialog.connect("response", lambda _, response: answer.append(response))
    dialog.show_all()
    context = GLib.MainContext.default()
    enabled = time.monotonic() + 0.8
    raised = False
    until = enabled + 60
    try:
        while not answer:
            now = time.monotonic()
            if now >= until:
                return None
            if not raised and now >= enabled - 0.4:
                raised = True
                raise_window()  # GNOME puts the window of a program without focus behind the others
            for button in buttons[1:]:
                button.set_sensitive(now >= enabled)
            if not context.iteration(False):
                job.sleep(0.02)
        return choices.get(answer[0])
    finally:
        dialog.destroy()
        while context.iteration(False):
            pass
