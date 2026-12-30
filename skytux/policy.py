import os
import re
import unicodedata
from pathlib import Path

from .model import Stop

# Secrets, authorization prompts, the lock screen, the shell, and whatever approves this assistant's actions.
_NEVER = frozenset("""
    bitwarden 1password protonpass enpass lastpass seahorse secrets askpass gcr ksmserver plasmashell
    dashlane nordpass qtpass buttercup goldwarden roboform authenticator yubioath keysmith
""".split())
_NEVER_PREFIXES = ("keepass", "kwallet", "pinentry", "kscreenlocker", "kdesu", "kded", "polkit",
                   "ksecret", "secretprompt", "keeperpassword", "anthropic", "claude", "hyprland", "hyprpolkit", "policykit", "soteria")
# These, or a terminal panel inside them, run commands or change the system, which the question points out.
_RISKY = frozenset("""
    konsole yakuake kitty alacritty foot footclient wezterm ghostty ptyxis terminal terminator tilix blackbox
    kgx st cosmicterm warp tabby krunner code codium vscodium cursor windsurf zed
    antigravity kiro trae dolphin konqueror krusader kate kdevelop geany qtcreator builder emacs
    guake tilda sakura hyper rio contour terminology termite
""".split())
_RISKY_PREFIXES = ("xterm", "rxvt", "urxvt", "kcmshell", "systemsettings", "jetbrains")

EVERYTHING = "*"  # stands for every application that is not off limits

_BROWSERS = frozenset("""
    brave-browser brave-origin com.brave.browser google-chrome com.google.chrome chromium chromium-browser
    org.chromium.chromium
    firefox org.mozilla.firefox firefox_firefox librewolf io.gitlab.librewolf-community zen app.zen_browser.zen
    vivaldi vivaldi-stable com.vivaldi.vivaldi microsoft-edge com.microsoft.edge opera com.opera.opera
    org.gnome.epiphany org.kde.falkon
""".split())

_FIELDS = {
    "click": ({"x", "y"}, {"button", "count"}),
    "drag": ({"x", "y", "to_x", "to_y"}, set()),
    "scroll": ({"x", "y", "direction", "notches"}, set()),
    "type": ({"text"}, set()),
    "key": ({"key"}, set()),
    "wait": ({"ms"}, set()),
    "wait_stable": (set(), {"ms"}),
}
_ALIASES = {
    "meta": "super", "esc": "escape", "pgup": "pageup", "pgdown": "pagedown",
    "del": "delete", "enter": "return", "page_up": "pageup", "page_down": "pagedown",
    "control_l": "ctrl", "alt_l": "alt", "shift_l": "shift", "super_l": "super",
    "-": "minus", "=": "equal", "[": "bracketleft", "]": "bracketright", "\\": "backslash",
    ";": "semicolon", "'": "apostrophe", ",": "comma", ".": "period", "/": "slash", "`": "grave",
}
_MODIFIERS = {"super", "ctrl", "alt", "shift"}


def is_shell(window):
    return "plasmashell" in re.findall(r"[a-z0-9]+", window.app.casefold()) or window.app == "gnome-shell"


def is_browser(app):
    return app.casefold() in _BROWSERS


def is_portal(app):
    """Whether this is a dialog in which the desktop asks the user about screen sharing, files and the like."""
    name = app.casefold()
    return "xdg-desktop-portal" in name or ".impl.portal." in name


def tier(app):
    """What the user is told about an application: "plain", "risky", or "never" because it is off limits."""
    name = app.casefold()
    parts = re.findall(r"[a-z0-9]+", name)
    # KWin's own windows: on Plasma 6.7 the lock screen reports this name.
    if (not parts or name in ("skytux", "kwin_wayland") or "gnome-shell" in name or "gnome.shell" in name or is_portal(app) or {"proton", "pass"} <= set(parts)
            or any(part in _NEVER or part.startswith(_NEVER_PREFIXES) or part.endswith("askpass") for part in parts)):
        return "never"
    if ("cosmic-term" in name or "gnome.console" in name
            or any(part in _RISKY or part.startswith(_RISKY_PREFIXES) or "terminal" in part or part.endswith("term")
                   for part in parts)):
        return "risky"
    return "plain"


def chord(parts):
    normalized = tuple(_ALIASES.get(part.casefold(), part.casefold()) for part in parts)
    return frozenset(normalized[:-1]), normalized[-1]


def read_shortcuts():
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    try:
        lines = (config / "kglobalshortcutsrc").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return set()
    shortcuts = set()
    launchers = False
    for line in lines:
        if line.startswith("["):
            launchers = line.startswith("[services]")
        if line.lstrip().startswith(("#", ";", "[")) or "=" not in line:
            continue
        name, value = line.split("=", 1)
        # Launchers are written as "_launch=Meta+S", everything else as "name=current,default,description".
        if not name.strip() or (not launchers and (name.lstrip().startswith("_") or value.count(",") < 2)):
            continue
        for binding in value.split(",", 1)[0].split(r"\t"):
            parts = binding.strip().split("+")
            if not all(parts) or any("\ufffd" in part for part in parts):
                continue
            modifiers, key = chord(parts)
            if (modifiers <= _MODIFIERS and len(modifiers) == len(parts) - 1
                    and key not in _MODIFIERS | {"none"} and re.fullmatch(r"[^\s]|[a-z0-9_]+", key)):
                shortcuts.add((modifiers, key))
    return shortcuts


def read_gnome_shortcuts():
    from gi.repository import Gio

    installed = Gio.SettingsSchemaSource.get_default()
    if installed is None:
        return set()
    keys = "org.gnome.settings-daemon.plugins.media-keys"
    sources = [(name, None) for name in (
        "org.gnome.desktop.wm.keybindings", "org.gnome.shell.keybindings", "org.gnome.mutter.keybindings",
        "org.gnome.mutter.wayland.keybindings", keys)]
    if installed.lookup(keys, True) is not None:
        sources += [(f"{keys}.custom-keybinding", path)
                    for path in Gio.Settings.new(keys).get_strv("custom-keybindings")]
    shortcuts = set()
    for name, path in sources:
        schema = installed.lookup(name, True)
        if schema is None:
            continue
        settings = Gio.Settings.new_full(schema, None, path)
        for entry in schema.list_keys():
            value = settings.get_value(entry).unpack()
            for binding in [value] if type(value) is str else value if type(value) is list else ():
                found = re.fullmatch(r"((?:<\w+>)*)(\w+)", binding) if type(binding) is str else None
                if found:
                    held = [part.replace("Control", "ctrl").replace("Primary", "ctrl")
                            for part in re.findall(r"<(\w+)>", found[1])]
                    shortcuts.add(chord([*held, found[2]]))
    return shortcuts


def _plain(value, limit):
    return (type(value) is str and 1 <= len(value) <= limit
            and all(c == "\u200d" or unicodedata.category(c) not in {"Cc", "Cs", "Cf"} for c in value))


def _integer(value, low, high=None):
    return type(value) is int and low <= value and (high is None or value <= high)


class Policy:
    def __init__(self, allowed_apps, taken_shortcuts):
        self.allowed_apps = {app.casefold() for app in allowed_apps}
        self._saved = set()  # those of them that the user has allowed for good
        self.taken_shortcuts = taken_shortcuts
        self.refused = {}  # application: until when it is not asked about again
        self.current = None  # the window the user allowed for the running call only

    def renew(self, saved):
        """Take over what the user has allowed for good by now, and drop what they have taken back."""
        self.allowed_apps = self.allowed_apps - (self._saved - saved) | saved
        self._saved = set(saved)

    def keep(self, app):
        """The user has just allowed this one for good."""
        self.allowed_apps.add(app)
        self._saved.add(app)

    def allows(self, window):
        if window is None or window.pid <= 0:
            return False
        if tier(window.app) == "never":
            return False
        return (self.current == (window.id, window.pid, window.app) or EVERYTHING in self.allowed_apps
                or window.app.casefold() in self.allowed_apps)

    def belongs(self, window, target, scene):
        if window is None or window.pid != target.pid or not self.allows(target) or tier(window.app) == "never":
            return False
        if window.id == target.id or window.popup:
            return True
        if not self.allows(window):
            return False
        seen = {window.id}
        while window.parent not in seen:
            parent = scene.window(window.parent)
            if parent is None or parent.pid != target.pid or tier(parent.app) == "never":
                return False
            if parent.id == target.id:
                return True
            seen.add(parent.id)
            window = parent
        return False

    def _check_key(self, key):
        from .keys import parse

        if not _plain(key, 100):
            raise Stop("Invalid key.")
        modifiers, name = chord(parse(key))
        if ("super" in modifiers or name == "f12"
                or (modifiers & {"ctrl", "alt"} and re.fullmatch(r"f[0-9]+", name))
                or ("alt" in modifiers and (modifiers != {"alt"} or name not in {"left", "right"}))
                or ("ctrl" in modifiers and name in {"escape", "tab", "`", "grave", "space"})
                or (modifiers, name) in self.taken_shortcuts):
            raise Stop("That shortcut is reserved.")

    def check_steps(self, steps):
        if type(steps) is not list or not 1 <= len(steps) <= 30:
            raise Stop("Expected 1 to 30 steps.")
        for i, step in enumerate(steps, 1):
            try:
                self._check_step(step)
            except Stop as error:
                raise Stop(f"Invalid step {i}. {error}") from None

    def check_unseen(self, app, steps):
        """Allow only steps that do no harm in a window the assistant has not looked at."""
        from .keys import parse

        inputs = [step for step in steps if step["do"] not in ("wait", "wait_stable")]
        if not inputs:
            return
        keys = [chord(parse(step["key"])) if step["do"] == "key" else None for step in inputs]
        if tier(app) != "risky" and all(key in {(frozenset(), name) for name in ("pageup", "pagedown", "home", "end")} for key in keys):
            return
        # A page can catch other shortcuts, but a new tab always takes the text itself. After Return that is over: the
        # next text could go into a chat.
        if keys[-1] == (frozenset(), "return"):
            inputs.pop()
        if is_browser(app) and keys[0] == (frozenset({"ctrl"}), "t") and all(step["do"] == "type" for step in inputs[1:]):
            return
        raise Stop("Take a screenshot of this window first. Without one, only Page_Up, Page_Down, Home and End work, and "
                   "in a browser ctrl+t followed by text and one Return. Terminals, code editors, "
                   "file managers and system settings always need one.")

    def _check_step(self, step):
        if type(step) is not dict or type(step.get("do")) is not str or step["do"] not in _FIELDS:
            raise Stop("Unknown step command.")
        command = step["do"]
        required, optional = _FIELDS[command]
        fields = step.keys() - {"do"}
        if not required <= fields <= required | optional:
            text = f"{command} needs {', '.join(sorted(required)) or 'no fields'}"
            raise Stop(text + (f" and may have {', '.join(sorted(optional))}." if optional else "."))
        if any(not _integer(step[field], 0) for field in fields & {"x", "y", "to_x", "to_y"}):
            raise Stop("Coordinates must be nonnegative integers.")
        if command == "click":
            if step.get("button", "left") not in ("left", "middle", "right"):
                raise Stop("Invalid mouse button.")
            if not _integer(step.get("count", 1), 1, 3):
                raise Stop("Click count must be between 1 and 3.")
        elif command == "scroll":
            if step["direction"] not in ("up", "down", "left", "right"):
                raise Stop("Invalid scroll direction.")
            if not _integer(step["notches"], 1, 50):
                raise Stop("Scroll notches must be between 1 and 50.")
        elif command == "type" and not _plain(step["text"], 2000):
            raise Stop("Expected 1 to 2000 text characters without control characters.")
        elif command == "key":
            self._check_key(step["key"])
        elif command == "wait" and not _integer(step["ms"], 0, 10000):
            raise Stop("Wait must be between 0 and 10000 ms.")
        elif command == "wait_stable" and not _integer(step.get("ms", 8000), 200, 15000):
            raise Stop("Stability wait must be between 200 and 15000 ms.")
