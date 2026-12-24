"""Bidirectional key/button token mappings for Linux evdev & uinput."""

from __future__ import annotations

from typing import Dict, List, Optional

try:
    from evdev import ecodes as _ecodes  # type: ignore
except ImportError:
    _ecodes = None


def _code(name: str, fallback: int) -> int:
    if _ecodes is not None and hasattr(_ecodes, name):
        return int(getattr(_ecodes, name))
    return fallback


# App token -> Linux evdev KEY_*/BTN_* code (for output injection)
TOKEN_TO_ECODE: Dict[str, int] = {
    # Letters
    "a": _code("KEY_A", 30),
    "b": _code("KEY_B", 48),
    "c": _code("KEY_C", 46),
    "d": _code("KEY_D", 32),
    "e": _code("KEY_E", 18),
    "f": _code("KEY_F", 33),
    "g": _code("KEY_G", 34),
    "h": _code("KEY_H", 35),
    "i": _code("KEY_I", 23),
    "j": _code("KEY_J", 36),
    "k": _code("KEY_K", 37),
    "l": _code("KEY_L", 38),
    "m": _code("KEY_M", 50),
    "n": _code("KEY_N", 49),
    "o": _code("KEY_O", 24),
    "p": _code("KEY_P", 25),
    "q": _code("KEY_Q", 16),
    "r": _code("KEY_R", 19),
    "s": _code("KEY_S", 31),
    "t": _code("KEY_T", 20),
    "u": _code("KEY_U", 22),
    "v": _code("KEY_V", 47),
    "w": _code("KEY_W", 17),
    "x": _code("KEY_X", 45),
    "y": _code("KEY_Y", 21),
    "z": _code("KEY_Z", 44),
    # Numbers
    "1": _code("KEY_1", 2),
    "2": _code("KEY_2", 3),
    "3": _code("KEY_3", 4),
    "4": _code("KEY_4", 5),
    "5": _code("KEY_5", 6),
    "6": _code("KEY_6", 7),
    "7": _code("KEY_7", 8),
    "8": _code("KEY_8", 9),
    "9": _code("KEY_9", 10),
    "0": _code("KEY_0", 11),
    # Function keys
    "f1": _code("KEY_F1", 59),
    "f2": _code("KEY_F2", 60),
    "f3": _code("KEY_F3", 61),
    "f4": _code("KEY_F4", 62),
    "f5": _code("KEY_F5", 63),
    "f6": _code("KEY_F6", 64),
    "f7": _code("KEY_F7", 65),
    "f8": _code("KEY_F8", 66),
    "f9": _code("KEY_F9", 67),
    "f10": _code("KEY_F10", 68),
    "f11": _code("KEY_F11", 87),
    "f12": _code("KEY_F12", 88),
    # Punctuation
    "comma": _code("KEY_COMMA", 51),
    "period": _code("KEY_DOT", 52),
    "slash": _code("KEY_SLASH", 53),
    "semicolon": _code("KEY_SEMICOLON", 39),
    "apostrophe": _code("KEY_APOSTROPHE", 40),
    "minus": _code("KEY_MINUS", 12),
    "equal": _code("KEY_EQUAL", 13),
    "leftbracket": _code("KEY_LEFTBRACE", 26),
    "rightbracket": _code("KEY_RIGHTBRACE", 27),
    "backslash": _code("KEY_BACKSLASH", 43),
    "grave": _code("KEY_GRAVE", 41),
    # Modifiers
    "shift": _code("KEY_LEFTSHIFT", 42),
    "lshift": _code("KEY_LEFTSHIFT", 42),
    "rshift": _code("KEY_RIGHTSHIFT", 54),
    "ctrl": _code("KEY_LEFTCTRL", 29),
    "lctrl": _code("KEY_LEFTCTRL", 29),
    "rctrl": _code("KEY_RIGHTCTRL", 97),
    "alt": _code("KEY_LEFTALT", 56),
    "lalt": _code("KEY_LEFTALT", 56),
    "ralt": _code("KEY_RIGHTALT", 100),
    "super": _code("KEY_LEFTMETA", 125),
    # Special / Navigation
    "space": _code("KEY_SPACE", 57),
    "enter": _code("KEY_ENTER", 28),
    "tab": _code("KEY_TAB", 15),
    "esc": _code("KEY_ESC", 1),
    "backspace": _code("KEY_BACKSPACE", 14),
    "capslock": _code("KEY_CAPSLOCK", 58),
    "insert": _code("KEY_INSERT", 110),
    "delete": _code("KEY_DELETE", 111),
    "home": _code("KEY_HOME", 102),
    "end": _code("KEY_END", 107),
    "pageup": _code("KEY_PAGEUP", 104),
    "pagedown": _code("KEY_PAGEDOWN", 109),
    "up": _code("KEY_UP", 103),
    "down": _code("KEY_DOWN", 108),
    "left": _code("KEY_LEFT", 105),
    "right": _code("KEY_RIGHT", 106),
    # Mouse buttons
    "mouse_left": _code("BTN_LEFT", 0x110),
    "mouse_right": _code("BTN_RIGHT", 0x111),
    "mouse_middle": _code("BTN_MIDDLE", 0x112),
    "mouse_4": _code("BTN_SIDE", 0x113),
    "mouse_5": _code("BTN_EXTRA", 0x114),
}

# Gamepad BTN_* codes -> normalized app token
GAMEPAD_BTN_TO_TOKEN: Dict[int, str] = {
    _code("BTN_SOUTH", 0x130): "gamepad_a",
    _code("BTN_EAST", 0x131): "gamepad_b",
    _code("BTN_NORTH", 0x133): "gamepad_y",
    _code("BTN_WEST", 0x134): "gamepad_x",
    _code("BTN_TL", 0x136): "gamepad_lb",
    _code("BTN_TR", 0x137): "gamepad_rb",
    _code("BTN_TL2", 0x138): "gamepad_lt",
    _code("BTN_TR2", 0x139): "gamepad_rt",
    _code("BTN_SELECT", 0x13A): "gamepad_back",
    _code("BTN_START", 0x13B): "gamepad_start",
    _code("BTN_MODE", 0x13C): "gamepad_guide",
    _code("BTN_THUMBL", 0x13D): "gamepad_l3",
    _code("BTN_THUMBR", 0x13E): "gamepad_r3",
    _code("BTN_DPAD_UP", 0x220): "gamepad_dpad_up",
    _code("BTN_DPAD_DOWN", 0x221): "gamepad_dpad_down",
    _code("BTN_DPAD_LEFT", 0x222): "gamepad_dpad_left",
    _code("BTN_DPAD_RIGHT", 0x223): "gamepad_dpad_right",
}

# Linux evdev code -> canonical normalized token (for input listening)
ECODE_TO_TOKEN: Dict[int, str] = {}
for _tok, _c in TOKEN_TO_ECODE.items():
    if _tok in ("lshift", "rshift"):
        ECODE_TO_TOKEN[_c] = "shift"
    elif _tok in ("lctrl", "rctrl"):
        ECODE_TO_TOKEN[_c] = "ctrl"
    elif _tok in ("lalt", "ralt"):
        ECODE_TO_TOKEN[_c] = "alt"
    else:
        ECODE_TO_TOKEN.setdefault(_c, _tok)

# Also add gamepad buttons
for _c, _tok in GAMEPAD_BTN_TO_TOKEN.items():
    ECODE_TO_TOKEN[_c] = _tok

# Alias lookup for browser/user inputs
TOKEN_ALIASES: Dict[str, str] = {
    ",": "comma",
    ".": "period",
    "/": "slash",
    ";": "semicolon",
    "'": "apostrophe",
    "-": "minus",
    "=": "equal",
    "[": "leftbracket",
    "]": "rightbracket",
    "\\": "backslash",
    "`": "grave",
    " ": "space",
    "escape": "esc",
    "return": "enter",
    "control": "ctrl",
    "leftshift": "shift",
    "rightshift": "shift",
    "leftctrl": "ctrl",
    "rightctrl": "ctrl",
    "leftalt": "alt",
    "rightalt": "alt",
    "arrowup": "up",
    "arrowdown": "down",
    "arrowleft": "left",
    "arrowright": "right",
    "meta": "super",
    "win": "super",
}

# Human-readable labels matching the UI screenshots
DISPLAY_LABELS: Dict[str, str] = {
    "comma": ",",
    "period": ".",
    "slash": "/",
    "semicolon": ";",
    "apostrophe": "'",
    "minus": "-",
    "equal": "=",
    "leftbracket": "[",
    "rightbracket": "]",
    "backslash": "\\",
    "grave": "`",
    "shift": "Shift",
    "lshift": "L-Shift",
    "rshift": "R-Shift",
    "ctrl": "Ctrl",
    "lctrl": "L-Ctrl",
    "rctrl": "R-Ctrl",
    "alt": "Alt",
    "lalt": "L-Alt",
    "ralt": "R-Alt",
    "super": "Super",
    "space": "Space",
    "enter": "Enter",
    "tab": "Tab",
    "esc": "Esc",
    "backspace": "Backspace",
    "capslock": "Caps Lock",
    "insert": "Ins",
    "delete": "Del",
    "home": "Home",
    "end": "End",
    "pageup": "PgUp",
    "pagedown": "PgDn",
    "up": "↑",
    "down": "↓",
    "left": "←",
    "right": "→",
    "mouse_left": "Mouse L",
    "mouse_right": "Mouse R",
    "mouse_middle": "Mouse M",
    "mouse_4": "Mouse 4",
    "mouse_5": "Mouse 5",
    "gamepad_a": "A",
    "gamepad_b": "B",
    "gamepad_x": "X",
    "gamepad_y": "Y",
    "gamepad_lb": "LB",
    "gamepad_rb": "RB",
    "gamepad_lt": "LT",
    "gamepad_rt": "RT",
    "gamepad_l3": "L3",
    "gamepad_r3": "R3",
    "gamepad_back": "Back",
    "gamepad_start": "Start",
    "gamepad_guide": "Guide",
    "gamepad_dpad_up": "D-Pad Up",
    "gamepad_dpad_down": "D-Pad Down",
    "gamepad_dpad_left": "D-Pad Left",
    "gamepad_dpad_right": "D-Pad Right",
}

MODIFIER_TOKENS = {"ctrl", "shift", "alt", "super"}

VIRTUAL_DEVICE_NAME = "Game Macro Assistant Virtual Input"

# Keyboard + mouse evdev codes advertised by our virtual UInput device
VIRTUAL_KEY_CODES: List[int] = sorted(set(TOKEN_TO_ECODE.values()))


def normalize_token(token: str) -> str:
    """Normalize a key token string into our canonical lowercase form."""
    t = str(token or "").strip().lower()
    return TOKEN_ALIASES.get(t, t)


def token_to_ecode(token: str) -> Optional[int]:
    """Convert an app key token to a Linux evdev code, or None if unmapped."""
    norm = normalize_token(token)
    return TOKEN_TO_ECODE.get(norm)


def ecode_to_token(code: int) -> Optional[str]:
    """Convert a Linux evdev code to a canonical app token, or None."""
    return ECODE_TO_TOKEN.get(int(code))


def display_label(token: str) -> str:
    """Return a friendly display label for a key/button token."""
    norm = normalize_token(token)
    if norm in DISPLAY_LABELS:
        return DISPLAY_LABELS[norm]
    if len(norm) == 1:
        return norm.upper()
    if norm.startswith("f") and norm[1:].isdigit():
        return norm.upper()
    return norm.replace("_", " ").title()
