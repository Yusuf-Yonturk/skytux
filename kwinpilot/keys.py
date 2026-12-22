"""Turns a key such as "ctrl+shift+t" into the keysym names that KDE's portal understands."""

from .model import Stop

_HOLD = {"ctrl": "Control_L", "shift": "Shift_L", "alt": "Alt_L", "super": "Super_L"}
_NAMED = "Return Escape Tab BackSpace Delete space Home End Page_Up Page_Down Left Right Up Down".split()
_SYMBOLS = dict(zip("`-=[]\\;',./", "grave minus equal bracketleft bracketright backslash semicolon apostrophe "
                                     "comma period slash".split()))
_PRESS = {name.lower(): name for name in _NAMED + [f"F{n}" for n in range(1, 13)]}
_PRESS |= {name.replace("_", ""): keysym for name, keysym in _PRESS.items()}
_PRESS |= {c: c for c in "abcdefghijklmnopqrstuvwxyz0123456789"} | _SYMBOLS
_PRESS |= {"enter": "Return", "esc": "Escape", "del": "Delete"}


def parse(key):
    # "Page_Down" and "ctrl+A" may be written in any case, but a lone "A" would come out as "a".
    parts = (key if len(key) == 1 else key.lower()).split("+") if isinstance(key, str) else [""]
    held, last = parts[:-1], parts[-1]
    if last not in _PRESS or not _HOLD.keys() >= set(held) or len(held) > len(set(held)):
        raise Stop(f"Invalid key combination. Use one letter, digit, punctuation mark, F1 to F11 or {', '.join(_NAMED)}, "
                   "with ctrl+, alt+ or shift+ before it if needed.")
    return tuple(_HOLD[name] for name in held) + (_PRESS[last],)
