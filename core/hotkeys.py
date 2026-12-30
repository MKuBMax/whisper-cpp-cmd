"""Shortcut values and labels shared by the recorder and global listener."""

from __future__ import annotations

import re


LEGACY_HOTKEY_LABELS = {
    "cmd_r": "右 Command",
    "cmd_l": "左 Command",
    "alt_l": "左 Option",
    "alt_r": "右 Option",
    "shift_l": "左 Shift",
    "shift_r": "右 Shift",
    "ctrl_l": "左 Control",
    "ctrl_r": "右 Control",
    "f13": "F13",
    "f14": "F14",
}

MODIFIER_ORDER = ("control", "option", "shift", "command")
MODIFIER_SYMBOLS = {
    "control": "⌃",
    "option": "⌥",
    "shift": "⇧",
    "command": "⌘",
}

# macOS virtual key codes. The stored code identifies the physical key, so a
# shortcut remains stable if the user changes the active input source.
KEYCODE_LABELS = {
    0: "A", 1: "S", 2: "D", 3: "F", 4: "H", 5: "G", 6: "Z", 7: "X",
    8: "C", 9: "V", 11: "B", 12: "Q", 13: "W", 14: "E", 15: "R", 16: "Y",
    17: "T", 18: "1", 19: "2", 20: "3", 21: "4", 22: "6", 23: "5",
    24: "=", 25: "9", 26: "7", 27: "-", 28: "8", 29: "0", 30: "]",
    31: "O", 32: "U", 33: "[", 34: "I", 35: "P", 36: "Return", 37: "L",
    38: "J", 39: "'", 40: "K", 41: ";", 42: "\\", 43: ",", 44: "/",
    45: "N", 46: "M", 47: ".", 48: "Tab", 49: "Space", 50: "`",
    51: "Delete", 53: "Esc", 65: "Keypad .", 67: "Keypad *", 69: "Keypad +",
    71: "Keypad Clear", 75: "Keypad /", 76: "Keypad Enter", 78: "Keypad -",
    81: "Keypad =", 82: "Keypad 0", 83: "Keypad 1", 84: "Keypad 2",
    85: "Keypad 3", 86: "Keypad 4", 87: "Keypad 5", 88: "Keypad 6",
    89: "Keypad 7", 91: "Keypad 8", 92: "Keypad 9", 96: "F5", 97: "F6",
    98: "F7", 99: "F3", 100: "F8", 101: "F9", 103: "F11", 105: "F13",
    106: "F16", 107: "F14", 109: "F10", 111: "F12", 113: "F15",
    115: "Home", 116: "Page Up", 117: "Forward Delete", 118: "F4", 119: "End",
    120: "F2", 121: "Page Down", 122: "F1", 123: "←", 124: "→", 125: "↓",
    126: "↑",
}

MODIFIER_KEYCODE_NAMES = {
    54: "cmd_r",
    55: "cmd_l",
    58: "alt_l",
    59: "ctrl_l",
    60: "shift_r",
    61: "alt_r",
    62: "ctrl_r",
    56: "shift_l",
}
MODIFIER_KEYCODE_FLAGS = {
    54: "command", 55: "command", 58: "option", 61: "option",
    56: "shift", 60: "shift", 59: "control", 62: "control",
}

_CUSTOM_RE = re.compile(r"^custom:(\d{1,3})(?::([a-z]+(?:\+[a-z]+)*))?$")
_LEGACY_MODIFIER_KEYCODES = {
    "cmd_r": 54,
    "cmd_l": 55,
    "alt_l": 58,
    "alt_r": 61,
    "shift_l": 56,
    "shift_r": 60,
    "ctrl_l": 59,
    "ctrl_r": 62,
}
_MODIFIER_KEYCODES = frozenset(MODIFIER_KEYCODE_NAMES)


def make_custom_hotkey(keycode: int, modifiers=()) -> str | None:
    """Build a validated custom shortcut from a macOS key code and modifiers."""
    try:
        keycode = int(keycode)
    except (TypeError, ValueError):
        return None
    if keycode < 0 or keycode > 127 or keycode in _MODIFIER_KEYCODES:
        return None
    modifier_set = set(modifiers or ())
    if not modifier_set.issubset(MODIFIER_ORDER):
        return None
    ordered = [name for name in MODIFIER_ORDER if name in modifier_set]
    suffix = "+".join(ordered)
    return f"custom:{keycode}:{suffix}" if suffix else f"custom:{keycode}"


def parse_hotkey(value: str | None) -> dict | None:
    """Return a normalized shortcut description, or None for invalid values."""
    if isinstance(value, str) and value in LEGACY_HOTKEY_LABELS:
        if value in _LEGACY_MODIFIER_KEYCODES:
            return {
                "kind": "modifier",
                "name": value,
                "keycode": _LEGACY_MODIFIER_KEYCODES[value],
                "modifiers": frozenset(),
            }
        return {"kind": "key", "name": value, "keycode": 105 if value == "f13" else 107,
                "modifiers": frozenset()}
    if not isinstance(value, str):
        return None
    match = _CUSTOM_RE.fullmatch(value.strip())
    if not match:
        return None
    keycode = int(match.group(1))
    raw_modifiers = match.group(2) or ""
    modifiers = frozenset(raw_modifiers.split("+")) if raw_modifiers else frozenset()
    normalized = make_custom_hotkey(keycode, modifiers)
    if normalized != value.strip():
        return None
    return {
        "kind": "custom",
        "name": normalized,
        "keycode": keycode,
        "modifiers": modifiers,
    }


def is_valid_hotkey(value: str | None) -> bool:
    return parse_hotkey(value) is not None


def format_hotkey(value: str | None) -> str:
    spec = parse_hotkey(value)
    if spec is None:
        return LEGACY_HOTKEY_LABELS["cmd_r"]
    if spec["kind"] != "custom":
        return LEGACY_HOTKEY_LABELS[spec["name"]]
    prefix = "".join(MODIFIER_SYMBOLS[name] for name in MODIFIER_ORDER if name in spec["modifiers"])
    key_label = KEYCODE_LABELS.get(spec["keycode"], f"Key {spec['keycode']}")
    return prefix + key_label


def custom_hotkey_keycode(value: str | None) -> int | None:
    spec = parse_hotkey(value)
    if spec is None or spec["kind"] != "custom":
        return None
    return spec["keycode"]


def custom_hotkey_modifiers(value: str | None) -> frozenset[str]:
    spec = parse_hotkey(value)
    if spec is None or spec["kind"] != "custom":
        return frozenset()
    return spec["modifiers"]
