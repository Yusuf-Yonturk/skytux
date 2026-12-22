from string import ascii_lowercase, digits

from .model import Stop


_MODIFIERS = {"ctrl": "Control_L", "alt": "Alt_L", "shift": "Shift_L", "super": "Super_L"}
_KEYS = set(ascii_lowercase + digits) | {
    "Return", "Tab", "Escape", "BackSpace", "Delete", "space", "Left", "Right", "Up", "Down",
    "Home", "End", "Page_Up", "Page_Down", *(f"F{i}" for i in range(1, 13)),
}
_PUNCTUATION = {
    "-": "minus", "=": "equal", "[": "bracketleft", "]": "bracketright", "\\": "backslash",
    ";": "semicolon", "'": "apostrophe", ",": "comma", ".": "period", "/": "slash", "`": "grave",
}
_NAMES = {
    "Enter": "Return", "Esc": "Escape", "Backspace": "BackSpace", "Del": "Delete", "Space": "space",
    "PageUp": "Page_Up", "PageDown": "Page_Down",
}
_HELP = ("Invalid key combination. Use letters, digits, Return, Tab, Escape, BackSpace, Delete, space, Left, Right, "
         "Up, Down, Home, End, Page_Up, Page_Down or F1 to F11, after ctrl+, alt+ or shift+ if needed.")


def parse(key):
    if not isinstance(key, str):
        raise Stop(_HELP)
    *modifiers, base = key.split("+")
    base = _NAMES.get(base, base)
    if len(set(modifiers)) != len(modifiers) or any(modifier not in _MODIFIERS for modifier in modifiers):
        raise Stop(_HELP)
    if base not in _KEYS and base not in _PUNCTUATION:
        raise Stop(_HELP)
    return (*(_MODIFIERS[modifier] for modifier in modifiers), _PUNCTUATION.get(base, base))
