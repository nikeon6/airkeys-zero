"""Linux key codes from the CardputerZero keyboard -> USB HID keyboard reports.

The CardputerZero keyboard driver (tca8418_keypad_m5stack) has three layers:
base, Sym and Fn. Base and Fn emit ordinary Linux key codes. The Sym layer
re-uses otherwise unused key codes (keypad keys, brackets...) to say "the
symbol printed on this key", so those codes are first turned into the
character the user meant, and that character is then typed with whatever key
combination produces it on the PC's keyboard layout (US or Spanish).

LAYOUTS are the Windows tables. The PC's operating system (the "system" the
user picks when pairing, stored per PC by airkeysd) only changes the few
characters listed in SYSTEM_OVERRIDES, plus the Ctrl+Alt = AltGr emulation of
ALTGR_KEYS. With system "windows" (the default, also for PCs paired before
0.2.0) every report is exactly what 0.1.x sent.
"""

import unicodedata

# HID modifier bits (byte 0 of the keyboard report)
MOD_LCTRL, MOD_LSHIFT, MOD_LALT, MOD_LGUI = 0x01, 0x02, 0x04, 0x08
MOD_RCTRL, MOD_RSHIFT, MOD_RALT, MOD_RGUI = 0x10, 0x20, 0x40, 0x80
SHIFT_BITS = MOD_LSHIFT | MOD_RSHIFT
# Pressed and let go alone on the PC, Alt opens the menu bar of the app in
# front on Windows (and in many Linux apps), GUI the Start menu.
LONE_MODS = MOD_LALT | MOD_RALT | MOD_LGUI | MOD_RGUI

USAGE_SPACE = 0x2C
USAGE_ROLLOVER = 0x01   # ErrorRollOver: more keys held than the report can carry

# Linux key code -> modifier bit
MODIFIERS = {
    29: MOD_LCTRL, 42: MOD_LSHIFT, 56: MOD_LALT, 125: MOD_LGUI,
    97: MOD_RCTRL, 54: MOD_RSHIFT, 100: MOD_RALT, 126: MOD_RGUI,
}

# Linux key code -> HID keyboard usage (page 0x07)
USAGES = {
    1: 0x29, 14: 0x2A, 15: 0x2B, 28: 0x28, 57: 0x2C, 58: 0x39,
    12: 0x2D, 13: 0x2E, 26: 0x2F, 27: 0x30, 43: 0x31, 39: 0x33, 40: 0x34,
    41: 0x35, 51: 0x36, 52: 0x37, 53: 0x38, 86: 0x64,
    # letters
    30: 0x04, 48: 0x05, 46: 0x06, 32: 0x07, 18: 0x08, 33: 0x09, 34: 0x0A,
    35: 0x0B, 23: 0x0C, 36: 0x0D, 37: 0x0E, 38: 0x0F, 50: 0x10, 49: 0x11,
    24: 0x12, 25: 0x13, 16: 0x14, 19: 0x15, 31: 0x16, 20: 0x17, 22: 0x18,
    47: 0x19, 17: 0x1A, 45: 0x1B, 21: 0x1C, 44: 0x1D,
    # digits 1..9, 0
    2: 0x1E, 3: 0x1F, 4: 0x20, 5: 0x21, 6: 0x22, 7: 0x23, 8: 0x24, 9: 0x25,
    10: 0x26, 11: 0x27,
    # F1..F12
    59: 0x3A, 60: 0x3B, 61: 0x3C, 62: 0x3D, 63: 0x3E, 64: 0x3F, 65: 0x40,
    66: 0x41, 67: 0x42, 68: 0x43, 87: 0x44, 88: 0x45,
    # navigation
    99: 0x46, 70: 0x47, 119: 0x48, 110: 0x49, 102: 0x4A, 104: 0x4B, 111: 0x4C,
    107: 0x4D, 109: 0x4E, 106: 0x4F, 105: 0x50, 108: 0x51, 103: 0x52,
    127: 0x65, 138: 0x75,
    # keypad
    69: 0x53, 98: 0x54, 55: 0x55, 74: 0x56, 78: 0x57, 96: 0x58, 79: 0x59,
    80: 0x5A, 81: 0x5B, 75: 0x5C, 76: 0x5D, 77: 0x5E, 71: 0x5F, 72: 0x60,
    73: 0x61, 82: 0x62, 83: 0x63,
}

# Linux key code -> HID consumer usage (page 0x0C): media keys on the Fn layer
CONSUMER = {
    164: 0x00CD,  # play/pause
    165: 0x00B6,  # previous track
    163: 0x00B5,  # next track
    166: 0x00B7,  # stop
    113: 0x00E2,  # mute
    114: 0x00EA,  # volume down
    115: 0x00E9,  # volume up
    224: 0x0070,  # brightness down
    225: 0x006F,  # brightness up
}

# Sym layer (linux,keymap1 in the CardputerZero device tree) -> intended character.
# These codes never come from the base or Fn layers.
SYM_CHARS = {
    26: "!", 27: "@", 39: "#", 40: "$", 41: "%", 43: "^", 51: "&", 52: "*",
    53: "(", 94: ")", 55: "~", 69: "`", 70: "_", 71: "-", 72: "+", 73: "=",
    74: "[", 75: "]", 76: "{", 77: "}", 79: ";", 80: ":", 81: "'", 82: '"',
    83: "<", 85: ">", 86: "\\", 89: "|", 90: ",", 91: ".", 92: "/", 93: "?",
}

S, AG = MOD_LSHIFT, MOD_RALT

# character -> (usage, modifiers, dead_key) for each PC keyboard layout
LAYOUTS = {
    "us": {
        "!": (0x1E, S, False), "@": (0x1F, S, False), "#": (0x20, S, False),
        "$": (0x21, S, False), "%": (0x22, S, False), "^": (0x23, S, False),
        "&": (0x24, S, False), "*": (0x25, S, False), "(": (0x26, S, False),
        ")": (0x27, S, False), "-": (0x2D, 0, False), "_": (0x2D, S, False),
        "=": (0x2E, 0, False), "+": (0x2E, S, False), "[": (0x2F, 0, False),
        "{": (0x2F, S, False), "]": (0x30, 0, False), "}": (0x30, S, False),
        "\\": (0x31, 0, False), "|": (0x31, S, False), ";": (0x33, 0, False),
        ":": (0x33, S, False), "'": (0x34, 0, False), '"': (0x34, S, False),
        "`": (0x35, 0, False), "~": (0x35, S, False), ",": (0x36, 0, False),
        "<": (0x36, S, False), ".": (0x37, 0, False), ">": (0x37, S, False),
        "/": (0x38, 0, False), "?": (0x38, S, False),
    },
    # Windows "Spanish" (Spain, traditional sort) layout
    "es": {
        "!": (0x1E, S, False), '"': (0x1F, S, False), "#": (0x20, AG, False),
        "$": (0x21, S, False), "%": (0x22, S, False), "&": (0x23, S, False),
        "/": (0x24, S, False), "(": (0x25, S, False), ")": (0x26, S, False),
        "=": (0x27, S, False), "'": (0x2D, 0, False), "?": (0x2D, S, False),
        "|": (0x1E, AG, False), "@": (0x1F, AG, False), "~": (0x21, AG, True),
        "^": (0x2F, S, True), "`": (0x2F, 0, True), "[": (0x2F, AG, False),
        "]": (0x30, AG, False), "+": (0x30, 0, False), "*": (0x30, S, False),
        "{": (0x34, AG, False), "}": (0x31, AG, False), "\\": (0x35, AG, False),
        ";": (0x36, S, False), ":": (0x37, S, False), ",": (0x36, 0, False),
        ".": (0x37, 0, False), "-": (0x38, 0, False), "_": (0x38, S, False),
        "<": (0x64, 0, False), ">": (0x64, S, False),
    },
}

# The PC's operating system. "mac" can be added later with its own overrides.
# Android's "Spanish" and "English (US)" layouts are the Windows ones, key by
# key (AOSP keyboard_layout_spanish.kcm and _english_us.kcm): no overrides. On
# "Spanish" its dead keys then Space give ˜ ˆ ˋ, not ~ ^ `: no key of that
# layout types those three.
SYSTEMS = ("windows", "linux", "android")
DEFAULT_SYSTEM = "windows"

# (system, layout) -> characters typed differently from the Windows table.
SYSTEM_OVERRIDES = {
    # Linux es: AltGr+4 is a plain '~' on es(basic) but dead on es(deadtilde),
    # so the Windows "AltGr+4, Space" would type "~ " on es(basic). AltGr+Ñ is
    # dead_tilde on es(basic) and es(winkeys), so AltGr+Ñ then Space types '~'
    # there; es(deadtilde) and es(nodeadkeys) get a harmless "~ ".
    ("linux", "es"): {"~": (0x33, AG, True)},
}

# Modifier bits a key's forced modifiers replace (the rest of the physical ones
# stay): a Sym character is typed with exactly the Shift/AltGr its PC layout
# needs. Keep this exactly SHIFT_BITS | MOD_RALT: it is what 0.1.x did.
FORCE_MASK = SHIFT_BITS | MOD_RALT
# For an emulated AltGr key Ctrl and Alt go too: GTK and Qt would read
# Ctrl+Alt+AltGr+E as a shortcut instead of typing €.
ALTGR_MASK = SHIFT_BITS | MOD_RALT | MOD_LCTRL | MOD_RCTRL | MOD_LALT
CTRL_ALT_BITS = MOD_LCTRL | MOD_RCTRL | MOD_LALT

# (system, layout) -> {Linux key code: (usage, mods)} typed for Ctrl+Alt+key.
# On Windows Ctrl+Alt *is* AltGr, so Spanish users type € as Ctrl+Alt+E (the
# CardputerZero has no AltGr key). Linux has no such rule: AirKeys sends AltGr
# itself, for these keys only. Every other Ctrl+Alt shortcut (Ctrl+Alt+T,
# Ctrl+Alt+F2, Ctrl+Alt+Del...) reaches the PC unchanged.
ALTGR_KEYS = {
    ("linux", "es"): {
        2: (0x1E, AG),      # 1 -> |
        3: (0x1F, AG),      # 2 -> @
        4: (0x20, AG),      # 3 -> #
        5: (0x33, AG),      # 4 -> dead ~ (AltGr+Ñ, as Windows' dead AltGr+4)
        6: (0x08, AG),      # 5 -> € (AltGr+E: AltGr+5 is ½ on Linux)
        7: (0x23, AG),      # 6 -> ¬
        18: (0x08, AG),     # E -> €
    },
}
# Android does not read Ctrl+Alt as AltGr either. Its AltGr+Ñ is nothing: the
# dead ~ is on AltGr+4, as on Windows.
ALTGR_KEYS["android", "es"] = {**ALTGR_KEYS["linux", "es"], 5: (0x21, AG)}

# The Sym key. The keyboard driver itself switches to its Sym layer (SYM_CHARS)
# and gives the key these otherwise unused codes, the only ones no other key
# of the CardputerZero sends: like Fn, it means nothing to the PC.
SYM_KEYS = {383: "KEY_CD", 389: "KEY_DVD"}

# Bare letters that act as arrows in local menus (the CardputerZero arrows
# are Fn+F/Z/X/C, the same keys the official apps accept without Fn).
MENU_ARROWS = {33: 103, 45: 108, 44: 105, 46: 106}


def key_label(code):
    """Short human label for a Linux key code (for the on-screen 'last key')."""
    if code in SYM_CHARS:
        return SYM_CHARS[code]
    names = {1: "Esc", 14: "Bksp", 15: "Tab", 28: "Enter", 57: "Space",
             29: "Ctrl", 42: "Shift", 56: "Alt", 103: "↑", 108: "↓", 105: "←",
             106: "→", 111: "Del", 102: "Home", 107: "End", 104: "PgUp",
             109: "PgDn", 110: "Ins", 99: "PrtSc", 164: "Play", 165: "Prev",
             163: "Next", 113: "Mute", 114: "Vol-", 115: "Vol+"}
    if code in names:
        return names[code]
    if 59 <= code <= 68:
        return "F%d" % (code - 58)
    if code in (87, 88):
        return "F%d" % (code - 76)
    letters = "qwertyuiop"
    if 16 <= code <= 25:
        return letters[code - 16]
    if 30 <= code <= 38:
        return "asdfghjkl"[code - 30]
    if 44 <= code <= 50:
        return "zxcvbnm"[code - 44]
    if 2 <= code <= 11:
        return "1234567890"[code - 2]
    return "#%d" % code


# Characters typed on the CardputerZero itself (a password for sudo), as its
# Linux console (US keymap) reads them: base key -> (plain, with Shift).
LOCAL_CHARS = {57: (" ", " "), 12: ("-", "_"), 13: ("=", "+")}
for _code, _ch in zip(range(2, 12), "1234567890"):
    LOCAL_CHARS[_code] = (_ch, "!@#$%^&*()"["1234567890".index(_ch)])
for _row, _first in (("qwertyuiop", 16), ("asdfghjkl", 30), ("zxcvbnm", 44)):
    for _i, _ch in enumerate(_row):
        LOCAL_CHARS[_first + _i] = (_ch, _ch.upper())
del _code, _ch, _row, _first, _i


def local_char(code, shift=False):
    """The character a key types on the CardputerZero, or None (not a
    character key). Sym-layer codes always mean their printed symbol."""
    if code in SYM_CHARS:
        return SYM_CHARS[code]
    pair = LOCAL_CHARS.get(code)
    return pair[1 if shift else 0] if pair else None


class KeyboardState:
    """Tracks pressed keys and produces 8-byte boot-style keyboard reports.

    press()/release() return a list of reports (bytes) to send in order.
    """

    def __init__(self, layout="es", system=DEFAULT_SYSTEM):
        self.layout = "es"
        self.system = DEFAULT_SYSTEM
        self.set_layout(layout)     # an unknown layout (bad settings file) keeps "es"
        self.set_system(system)
        self.physical_mods = 0
        # [(code, usage, forced_mods or None, mask of the physical mods the
        # forced ones replace)] in press order
        self.held = []
        # After an emulated AltGr key, Ctrl and Alt stay hidden from the PC
        # until they are physically released (or another key is pressed):
        # otherwise the PC would see Ctrl+Alt pressed again between two €, and
        # a lone Alt press and release at the end (which focuses the menu bar
        # in many Linux apps).
        self.altgr_latch = False
        self.last = bytes(8)

    def set_layout(self, layout):
        if layout in LAYOUTS:
            self.layout = layout
        self._update_table()

    def set_system(self, system):
        """The PC's operating system. Anything unknown (a newer daemon, a bad
        status) means the Windows tables, which every PC got before 0.2.0."""
        self.system = system if system in SYSTEMS else DEFAULT_SYSTEM
        self._update_table()

    def _update_table(self):
        table = dict(LAYOUTS[self.layout])
        table.update(SYSTEM_OVERRIDES.get((self.system, self.layout), {}))
        self._table = table
        self._altgr = ALTGR_KEYS.get((self.system, self.layout), {})

    def _report(self):
        mods = self.physical_mods
        if self.altgr_latch:
            mods &= ~CTRL_ALT_BITS
        # The most recent key decides Shift/AltGr: a Sym-layer character must
        # be typed with exactly the modifiers the PC layout needs for it.
        if self.held and self.held[-1][2] is not None:
            mods = (mods & ~self.held[-1][3]) | self.held[-1][2]
        if len(self.held) > 6:
            # Boot reports carry 6 keys. Leaving the oldest one out would look
            # like a release to the PC, and it would be typed again when it
            # came back into the report: report ErrorRollOver instead, which
            # the PC ignores (it keeps the last valid set of keys).
            return bytes([mods & 0xFF, 0] + [USAGE_ROLLOVER] * 6)
        keys = [h[1] for h in self.held]
        keys += [0] * (6 - len(keys))
        return bytes([mods & 0xFF, 0] + keys)

    def _emit(self, out):
        report = self._report()
        if report != self.last:
            self.last = report
            out.append(report)

    def resolve(self, code):
        """(usage, forced_mods or None, dead) for a non-modifier key, or None."""
        if code in SYM_CHARS:
            ch = SYM_CHARS[code]
            entry = self._table.get(ch)
            if entry:
                return entry
        usage = USAGES.get(code)
        if usage is None:
            return None
        return usage, None, False

    def _drop_usage(self, usage, out):
        """Release another held key that sends the same HID usage. The PC only
        sees a set of usages: with Sym '+' held (0x2E+Shift on US), Sym '='
        (0x2E) would add nothing new and be lost. Releasing first makes the
        new key a fresh press."""
        if any(h[1] == usage for h in self.held):
            self.held = [h for h in self.held if h[1] != usage]
            self._emit(out)

    def _ctrl_alt_only(self):
        """Ctrl (either) and the left Alt held, and no Shift, AltGr or GUI:
        the chord Windows reads as AltGr."""
        mods = self.physical_mods
        return bool(mods & (MOD_LCTRL | MOD_RCTRL) and mods & MOD_LALT
                    and not mods & (SHIFT_BITS | MOD_RALT | MOD_LGUI | MOD_RGUI))

    def press(self, code):
        out = []
        if code in MODIFIERS:
            self.physical_mods |= MODIFIERS[code]
            self._emit(out)
            return out
        altgr = self._altgr.get(code)
        if altgr and self._ctrl_alt_only():
            # Ctrl+Alt+key typed as AltGr+key (see ALTGR_KEYS). Held like a
            # normal key: the PC repeats it, and it goes up on release.
            usage, forced = altgr
            self.held = [h for h in self.held if h[0] != code]
            self._drop_usage(usage, out)
            self.held.append((code, usage, forced, ALTGR_MASK))
            self.altgr_latch = True
            self._emit(out)
            return out
        resolved = self.resolve(code)
        if resolved is None:
            return out
        # Any other key is a real Ctrl+Alt shortcut again (Ctrl+Alt+T...).
        self.altgr_latch = False
        usage, forced, dead = resolved
        if dead:
            # Dead key on the PC layout: type it, then Space, to get the plain
            # character. Nothing is held, so the release is ignored.
            self._drop_usage(usage, out)
            self.held.append((code, usage, forced, FORCE_MASK))
            self._emit(out)
            self.held.pop()
            self._emit(out)
            self._drop_usage(USAGE_SPACE, out)
            self.held.append((code, USAGE_SPACE, 0, FORCE_MASK))
            self._emit(out)
            self.held.pop()
            self._emit(out)
            return out
        self.held = [h for h in self.held if h[0] != code]
        self._drop_usage(usage, out)
        self.held.append((code, usage, forced, FORCE_MASK))
        self._emit(out)
        return out

    def release(self, code):
        out = []
        if code in MODIFIERS:
            self.physical_mods &= ~MODIFIERS[code]
            if not self.physical_mods & CTRL_ALT_BITS:
                self.altgr_latch = False
            self._emit(out)
            return out
        before = len(self.held)
        self.held = [h for h in self.held if h[0] != code]
        if len(self.held) != before:
            self._emit(out)
        return out

    def release_all(self):
        self.held = []
        self.physical_mods = 0
        self.altgr_latch = False
        out = []
        self._emit(out)
        return out

    def release_pc(self):
        """Everything up on the PC (before typed text), but the modifiers
        still physically held are kept: the next key press carries them
        again (Shift+Enter, Ctrl+C after a dictated phrase). Only the all-up
        report, if the PC had anything down, and no lone modifier one. But
        Alt or GUI down alone there gets Ctrl inside it first: let go alone,
        Alt opens the menu bar of the app in front on Windows (and in many
        Linux apps), GUI the Start menu, and the text would go there."""
        self.held = []
        self.altgr_latch = False
        if self.last == bytes(8):
            return []
        out = []
        mods = self.last[0]
        if not any(self.last[2:]) and not mods & ~LONE_MODS:
            out.append(bytes([mods | MOD_LCTRL]) + bytes(7))
        self.last = bytes(8)
        return out + [bytes(8)]


# ---------------------------------------------------------------------------
# Typing text (voice dictation): characters -> HID keyboard reports.
#
# Dictated text is typed as key presses on the PC's keyboard layout, one
# character at a time: a press report, then an all-released report. Text never
# carries Ctrl, Alt or GUI (a word must never become a shortcut); the only
# modifiers are Shift and, on the Spanish layout, AltGr (Right Alt) for the
# characters that need it (€ @ # ...). Enter is never a character of the text:
# only the ENTER token, which only spoken commands produce, presses it, so
# whatever an engine returns can never send a chat message or run a command.

USAGE_ENTER = 0x28
USAGE_BACKSPACE = 0x2A
USAGE_Z = 0x1D            # Z on both layouts (QWERTY)
LEDS_CAPS = 0x02          # Caps Lock in the PC's LED output report (status "leds")


class Key:
    """A key typed as itself, not as a character of the text."""

    __slots__ = ("name", "usage")

    def __init__(self, name, usage):
        self.name, self.usage = name, usage

    def __repr__(self):
        return "<Key %s>" % self.name


ENTER = Key("Enter", USAGE_ENTER)

TEXT_LAYOUTS = tuple(LAYOUTS)

# Base strokes for each layout: character -> [(usage, mods), ...]. The
# punctuation of LAYOUTS (with SYSTEM_OVERRIDES) is added when typing.
TEXT_KEYS = {layout: {" ": [(USAGE_SPACE, 0)]} for layout in LAYOUTS}
for _layout in LAYOUTS:
    for _i, _ch in enumerate("abcdefghijklmnopqrstuvwxyz"):
        TEXT_KEYS[_layout][_ch] = [(0x04 + _i, 0)]
        TEXT_KEYS[_layout][_ch.upper()] = [(0x04 + _i, S)]
    for _i, _ch in enumerate("1234567890"):
        TEXT_KEYS[_layout][_ch] = [(0x1E + _i, 0)]
# Spanish (Spain), the same on Windows and on Linux es(basic) and es(winkeys).
# These are the strokes the dictation prototype typed on a Windows ES PC.
TEXT_KEYS["es"].update({
    "ñ": [(0x33, 0)], "Ñ": [(0x33, S)], "ç": [(0x31, 0)], "Ç": [(0x31, S)],
    "¡": [(0x2E, 0)], "¿": [(0x2E, S)], "º": [(0x35, 0)], "ª": [(0x35, S)],
    "€": [(0x08, AG)], "·": [(0x20, S)],
})
# Dead keys of the Spanish layout: ´ ¨ on the key right of Ñ, ` ^ on the key
# right of P. A dead key then a letter gives the accented letter.
ES_DEAD = {"\u0301": (0x34, 0), "\u0308": (0x34, S), "\u0300": (0x2F, 0), "\u0302": (0x2F, S)}
for _mark, _dead in ES_DEAD.items():
    for _base in "aeiouAEIOU":
        _ch = unicodedata.normalize("NFC", _base + _mark)
        TEXT_KEYS["es"][_ch] = [_dead] + TEXT_KEYS["es"][_base]
# The acute and the diaeresis on their own: the dead key, then Space.
TEXT_KEYS["es"]["´"] = [ES_DEAD["\u0301"], (USAGE_SPACE, 0)]
TEXT_KEYS["es"]["¨"] = [ES_DEAD["\u0308"], (USAGE_SPACE, 0)]
TEXT_KEYS["es"]["ý"] = [ES_DEAD["\u0301"], (0x1C, 0)]
TEXT_KEYS["es"]["Ý"] = [ES_DEAD["\u0301"], (0x1C, S)]
del _layout, _i, _ch, _mark, _dead, _base

# Usages Caps Lock changes like Shift: the letters (and Ñ, Ç on Spanish),
# never digits, punctuation or a dead key. Not with AltGr either.
CAPS_USAGES = {
    "us": frozenset(range(0x04, 0x1E)),
    "es": frozenset(range(0x04, 0x1E)) | {0x33, 0x31},
}

# Typographic characters an engine may give, as the plain ones both layouts have.
PLAIN = {
    "\u00a0": " ", "\u2007": " ", "\u202f": " ",
    "«": '"', "»": '"', "“": '"', "”": '"', "„": '"',
    "‘": "'", "’": "'", "‚": "'", "…": "...",
    "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-",
}


def strip_for_us(text):
    """Text the US layout can type: accents dropped (á->a, ñ->n, ç->c, ü->u),
    ¿ ¡ removed, typographic quotes and dashes made plain."""
    text = "".join(PLAIN.get(ch, ch) for ch in text)
    text = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in text
                   if ch not in "¿¡" and not unicodedata.combining(ch))


def _text_table(layout, system):
    table = dict(TEXT_KEYS[layout])
    symbols = dict(LAYOUTS[layout])
    symbols.update(SYSTEM_OVERRIDES.get((system, layout), {}))
    for ch, (usage, mods, dead) in symbols.items():
        # A dead-key symbol is the dead key then Space, as KeyboardState types it.
        table[ch] = [(usage, mods)] + ([(USAGE_SPACE, 0)] if dead else [])
    return table


def _char_strokes(ch, layout, table):
    """[(usage, mods)] for one character, or None if it cannot be typed."""
    strokes = table.get(ch)
    if strokes is not None:
        return strokes
    if layout == "es":
        # A letter with a mark the Spanish keys cannot make (ã, ő): the bare
        # letter keeps the word readable.
        base = unicodedata.normalize("NFD", ch)[0]
        if base != ch and base.isascii() and base.isalpha():
            return table.get(base)
    return None


def text_strokes(pieces, layout, system=DEFAULT_SYSTEM, caps=False):
    """The reports for each typed character: ([(report, ...), ...], dropped).

    pieces: a str, or a sequence of str and ENTER. Characters that cannot be
    typed on the layout (control characters and '\\n' included) are dropped
    and counted. caps: the PC has Caps Lock on (status "leds" & LEDS_CAPS), so
    Shift is flipped for letters to get the case that was asked for."""
    if layout not in LAYOUTS:
        layout = "es"
    if system not in SYSTEMS:
        system = DEFAULT_SYSTEM
    table = _text_table(layout, system)
    caps_usages = CAPS_USAGES[layout]
    if isinstance(pieces, (str, Key)):
        pieces = [pieces]
    chars, dropped = [], 0
    for piece in pieces:
        if piece is ENTER:
            chars.append((_report(0, USAGE_ENTER), bytes(8)))
            continue
        if not isinstance(piece, str):
            raise TypeError("text pieces are str or keymap.ENTER")
        piece = "".join(PLAIN.get(ch, ch) for ch in unicodedata.normalize("NFC", piece))
        if layout == "us":
            piece = strip_for_us(piece)
        for ch in piece:
            strokes = _char_strokes(ch, layout, table)
            if not strokes:
                dropped += 1
                continue
            reports = []
            for usage, mods in strokes:
                if caps and usage in caps_usages and not mods & MOD_RALT:
                    mods ^= MOD_LSHIFT
                reports += [_report(mods, usage), bytes(8)]
            chars.append(tuple(reports))
    return chars, dropped


def type_text(pieces, layout, system=DEFAULT_SYSTEM, caps=False):
    """(reports, typed_chars, dropped) that type `pieces` on the PC.

    Every press report is followed by an all-released report. typed_chars
    counts what the PC receives as characters: an accented letter made with
    a dead key, a dead-key symbol, an ENTER and each '.' of '...' are one each
    (the Backspaces that delete it again)."""
    chars, dropped = text_strokes(pieces, layout, system, caps)
    return [r for char in chars for r in char], len(chars), dropped


def chars_sent(chars, sent):
    """How many characters of text_strokes() are complete once the first
    `sent` reports have gone out."""
    done = 0
    for char in chars:
        if sent < len(char):
            break
        sent -= len(char)
        done += 1
    return done


def cut_rest(chars, sent):
    """The reports of text_strokes() still to go of the character the first
    `sent` reports stopped in the middle of, or () when they stopped between
    two characters. A cut after a Spanish dead key ('´' of 'á') leaves the
    dead key armed on the PC: its rest holds the letter's press."""
    for char in chars:
        if sent < len(char):
            return tuple(char[sent:]) if sent > 0 else ()
        sent -= len(char)
    return ()


EDIT_KEYS = {
    "backspace": (0, USAGE_BACKSPACE),
    "ctrl_backspace": (MOD_LCTRL, USAGE_BACKSPACE),
    "ctrl_z": (MOD_LCTRL, USAGE_Z),
}


def edit_reports(kind, count=1):
    """Reports for a fixed edit key, `count` times: 'backspace',
    'ctrl_backspace' (delete the word) or 'ctrl_z' (undo). The only reports
    of dictation that carry Ctrl."""
    mods, usage = EDIT_KEYS[kind]
    out = []
    for _ in range(max(0, int(count))):
        out += [_report(mods, usage), bytes(8)]
    return out


def _report(mods, usage):
    return bytes([mods, 0, usage, 0, 0, 0, 0, 0])
