import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys import keymap  # noqa: E402
from airkeys.keymap import MOD_LCTRL, MOD_LSHIFT, MOD_RALT, KeyboardState  # noqa: E402


def keys(report):
    return [k for k in report[2:] if k]


class KeyboardStateTest(unittest.TestCase):
    def test_letter_press_release(self):
        kb = KeyboardState("us")
        (down,) = kb.press(30)            # a
        self.assertEqual(down[0], 0)
        self.assertEqual(keys(down), [0x04])
        (up,) = kb.release(30)
        self.assertEqual(up, bytes(8))

    def test_modifier_and_key(self):
        kb = KeyboardState("us")
        (r1,) = kb.press(29)              # ctrl
        self.assertEqual(r1[0], MOD_LCTRL)
        (r2,) = kb.press(46)              # c
        self.assertEqual((r2[0], keys(r2)), (MOD_LCTRL, [0x06]))

    def test_sym_layer_us(self):
        kb = KeyboardState("us")
        (r,) = kb.press(27)               # Sym '@'
        self.assertEqual((r[0], keys(r)), (MOD_LSHIFT, [0x1F]))

    def test_sym_layer_es_altgr(self):
        kb = KeyboardState("es")
        (r,) = kb.press(27)               # Sym '@' -> AltGr+2 on Spanish Windows
        self.assertEqual((r[0], keys(r)), (MOD_RALT, [0x1F]))

    def test_sym_without_shift_clears_physical_shift(self):
        kb = KeyboardState("us")
        kb.press(42)                      # physical shift held
        (r,) = kb.press(71)               # Sym '-' must not become '_'
        self.assertEqual((r[0], keys(r)), (0, [0x2D]))

    def test_dead_key_es_types_space(self):
        kb = KeyboardState("es")
        out = kb.press(43)                # Sym '^' is a dead key on Spanish Windows
        self.assertEqual(len(out), 4)
        self.assertEqual(keys(out[0]), [0x2F])
        self.assertEqual(keys(out[2]), [keymap.USAGE_SPACE])
        self.assertEqual(out[-1], bytes(8))
        self.assertEqual(kb.release(43), [])

    def test_release_pc_keeps_what_is_held(self):
        # Before dictated text: all up on the PC, but a Shift still held
        # makes the next key Shift+key again, with no lone Shift report.
        kb = KeyboardState("us")
        kb.press(42)                                       # shift
        kb.press(30)                                       # a
        self.assertEqual(kb.release_pc(), [bytes(8)])
        self.assertEqual(kb.release_pc(), [])              # already all up
        self.assertEqual(kb.release(30), [])
        (enter,) = kb.press(28)
        self.assertEqual((enter[0], keys(enter)), (MOD_LSHIFT, [0x28]))
        kb.release(28)
        self.assertEqual(kb.release(42), [bytes(8)])
        kb.press(42)
        kb.release_pc()
        self.assertEqual(kb.release(42), [])               # nothing to tell the PC

    def test_release_pc_masks_a_lone_alt_or_gui(self):
        # Alt (or Win) down alone on the PC: let go alone, it would open the
        # menu bar of the app in front (the Start menu). Ctrl goes down
        # inside it first. Not when anything else is down with it.
        lalt, lgui, ralt = keymap.MOD_LALT, keymap.MOD_LGUI, keymap.MOD_RALT
        for codes, out in (((56,), [bytes([MOD_LCTRL | lalt]) + bytes(7), bytes(8)]),
                           ((125,), [bytes([MOD_LCTRL | lgui]) + bytes(7), bytes(8)]),
                           ((100,), [bytes([MOD_LCTRL | ralt]) + bytes(7), bytes(8)]),
                           ((29, 56), [bytes(8)]),         # Ctrl+Alt
                           ((42, 56), [bytes(8)]),         # Shift+Alt
                           ((56, 15), [bytes(8)])):        # Alt+Tab
            kb = KeyboardState("us")
            for code in codes:
                kb.press(code)
            self.assertEqual(kb.release_pc(), out, codes)
            self.assertEqual((kb.last, kb.release_pc()), (bytes(8), []), codes)

    def test_fn_layer_arrows_and_fkeys(self):
        kb = KeyboardState("us")
        self.assertEqual(keys(kb.press(103)[0]), [0x52])   # up
        kb.release_all()
        self.assertEqual(keys(kb.press(59)[0]), [0x3A])    # F1

    def test_seventh_key_reports_error_rollover(self):
        kb = KeyboardState("us")
        kb.press(29)                                       # ctrl stays reported
        for code in (16, 17, 18, 19, 20, 21):              # q w e r t y
            (six,) = kb.press(code)
        (over,) = kb.press(22)                             # u: one too many
        self.assertEqual(over, bytes([MOD_LCTRL, 0] + [keymap.USAGE_ROLLOVER] * 6))
        # Releasing the 7th key goes back to the same 6 keys: the PC sees no
        # new press, so q (the oldest) is not typed again.
        (back,) = kb.release(22)
        self.assertEqual(back, six)

    def test_rollover_then_oldest_released(self):
        kb = KeyboardState("us")
        for code in (16, 17, 18, 19, 20, 21, 22):
            kb.press(code)
        (r,) = kb.release(16)                              # q up: w..u fit again
        self.assertEqual(keys(r), [0x1A, 0x08, 0x15, 0x17, 0x1C, 0x18])

    def test_same_usage_overlap_is_released_and_pressed_again(self):
        kb = KeyboardState("us")
        (plus,) = kb.press(72)                             # Sym '+' = Shift+0x2E
        self.assertEqual((plus[0], keys(plus)), (MOD_LSHIFT, [0x2E]))
        up, down = kb.press(73)                            # Sym '=' = 0x2E, '+' still held
        self.assertEqual(keys(up), [])                     # the PC sees 0x2E go up...
        self.assertEqual((down[0], keys(down)), (0, [0x2E]))   # ...and a fresh '='
        self.assertEqual(kb.release(72), [])               # '+' was already released
        self.assertEqual(kb.release(73), [bytes(8)])

    def test_same_usage_plain_and_sym_key(self):
        kb = KeyboardState("us")
        kb.press(13)                                       # base '=' key (0x2E)
        out = kb.press(72)                                 # Sym '+' (Shift+0x2E)
        self.assertEqual(len(out), 2)
        self.assertEqual(keys(out[0]), [])
        self.assertEqual((out[1][0], keys(out[1])), (MOD_LSHIFT, [0x2E]))

    def test_dead_key_with_same_usage_held_es(self):
        kb = KeyboardState("es")
        kb.press(74)                                       # Sym '[' = AltGr+0x2F
        out = kb.press(43)                                 # Sym '^' = dead Shift+0x2F
        self.assertEqual(keys(out[0]), [])                 # '[' released first
        self.assertEqual((out[1][0], keys(out[1])), (MOD_LSHIFT, [0x2F]))
        self.assertIn(keymap.USAGE_SPACE, keys(out[3]))
        self.assertEqual(out[-1], bytes(8))

    def test_dead_key_with_space_held_es(self):
        kb = KeyboardState("es")
        kb.press(57)                                       # Space held
        out = kb.press(69)                                 # Sym '`' = dead 0x2F
        self.assertEqual(keys(out[0]), [keymap.USAGE_SPACE, 0x2F])
        # The held Space goes up before the dead key's Space, so that one is
        # a new press and the PC really types the '`'.
        self.assertEqual(out[-3:], [bytes(8), bytes([0, 0, keymap.USAGE_SPACE, 0, 0, 0, 0, 0]),
                                    bytes(8)])

    def test_every_sym_char_has_both_layouts(self):
        for ch in keymap.SYM_CHARS.values():
            for layout in keymap.LAYOUTS.values():
                self.assertIn(ch, layout)

    def test_unknown_code_is_ignored(self):
        self.assertEqual(KeyboardState().press(383), [])

    def test_unknown_layout_falls_back(self):
        kb = KeyboardState("fr")
        self.assertEqual(kb.layout, "es")
        self.assertEqual(len(kb.press(27)), 1)             # Sym key does not crash
        kb.set_layout("xx")
        self.assertEqual(kb.layout, "es")


class LocalCharTest(unittest.TestCase):
    def test_characters_typed_on_the_device(self):
        lc = keymap.local_char
        self.assertEqual([lc(c) for c in (16, 30, 44, 50, 2, 11, 57)],
                         ["q", "a", "z", "m", "1", "0", " "])
        self.assertEqual([lc(c, True) for c in (16, 50, 2, 11, 12, 13)],
                         ["Q", "M", "!", ")", "_", "+"])
        self.assertEqual(lc(27), "@")                       # Sym layer
        self.assertEqual(lc(27, True), "@")
        for code in (1, 14, 28, 29, 42, 103, 383):
            self.assertIsNone(lc(code), code)


# ------------------------------------------------------------ PC systems
RALT, LSHIFT = keymap.MOD_RALT, keymap.MOD_LSHIFT

# What every Sym character is typed as: (usage, modifiers, dead key + Space).
# Written out by hand on purpose: a change to a table must change this too.
WINDOWS_ES = {
    "!": (0x1E, LSHIFT, False), '"': (0x1F, LSHIFT, False), "#": (0x20, RALT, False),
    "$": (0x21, LSHIFT, False), "%": (0x22, LSHIFT, False), "&": (0x23, LSHIFT, False),
    "/": (0x24, LSHIFT, False), "(": (0x25, LSHIFT, False), ")": (0x26, LSHIFT, False),
    "=": (0x27, LSHIFT, False), "'": (0x2D, 0, False), "?": (0x2D, LSHIFT, False),
    "|": (0x1E, RALT, False), "@": (0x1F, RALT, False), "~": (0x21, RALT, True),
    "^": (0x2F, LSHIFT, True), "`": (0x2F, 0, True), "[": (0x2F, RALT, False),
    "]": (0x30, RALT, False), "+": (0x30, 0, False), "*": (0x30, LSHIFT, False),
    "{": (0x34, RALT, False), "}": (0x31, RALT, False), "\\": (0x35, RALT, False),
    ";": (0x36, LSHIFT, False), ":": (0x37, LSHIFT, False), ",": (0x36, 0, False),
    ".": (0x37, 0, False), "-": (0x38, 0, False), "_": (0x38, LSHIFT, False),
    "<": (0x64, 0, False), ">": (0x64, LSHIFT, False),
}
WINDOWS_US = {
    "!": (0x1E, LSHIFT, False), "@": (0x1F, LSHIFT, False), "#": (0x20, LSHIFT, False),
    "$": (0x21, LSHIFT, False), "%": (0x22, LSHIFT, False), "^": (0x23, LSHIFT, False),
    "&": (0x24, LSHIFT, False), "*": (0x25, LSHIFT, False), "(": (0x26, LSHIFT, False),
    ")": (0x27, LSHIFT, False), "-": (0x2D, 0, False), "_": (0x2D, LSHIFT, False),
    "=": (0x2E, 0, False), "+": (0x2E, LSHIFT, False), "[": (0x2F, 0, False),
    "{": (0x2F, LSHIFT, False), "]": (0x30, 0, False), "}": (0x30, LSHIFT, False),
    "\\": (0x31, 0, False), "|": (0x31, LSHIFT, False), ";": (0x33, 0, False),
    ":": (0x33, LSHIFT, False), "'": (0x34, 0, False), '"': (0x34, LSHIFT, False),
    "`": (0x35, 0, False), "~": (0x35, LSHIFT, False), ",": (0x36, 0, False),
    "<": (0x36, LSHIFT, False), ".": (0x37, 0, False), ">": (0x37, LSHIFT, False),
    "/": (0x38, 0, False), "?": (0x38, LSHIFT, False),
}
EXPECTED = {
    ("windows", "es"): WINDOWS_ES,
    ("windows", "us"): WINDOWS_US,
    # Linux es: '~' is AltGr+Ñ (dead_tilde) then Space; nothing else differs.
    ("linux", "es"): dict(WINDOWS_ES, **{"~": (0x33, RALT, True)}),
    ("linux", "us"): WINDOWS_US,
    # Android's "Spanish" and "English (US)" are the Windows layouts.
    ("android", "es"): WINDOWS_ES,
    ("android", "us"): WINDOWS_US,
}
COMBOS = [(system, layout) for system in keymap.SYSTEMS for layout in keymap.LAYOUTS]


def typed(kb, code):
    """(usage, modifiers, dead) of what pressing a key sends, checking the
    shape of the reports on the way."""
    out = kb.press(code)
    if len(out) == 1:
        (r,) = out
        assert len(keys(r)) == 1, out
        kb.release(code)
        return keys(r)[0], r[0], False
    assert len(out) == 4, out
    assert out[1] == bytes(8) and out[3] == bytes(8), out
    assert out[2] == bytes([0, 0, keymap.USAGE_SPACE, 0, 0, 0, 0, 0]), out
    return keys(out[0])[0], out[0][0], True


def report(mods, *usages):
    return bytes([mods, 0] + list(usages) + [0] * (6 - len(usages)))


class SystemTablesTest(unittest.TestCase):
    def test_systems(self):
        self.assertEqual(keymap.SYSTEMS, ("windows", "linux", "android"))
        self.assertEqual(keymap.DEFAULT_SYSTEM, "windows")
        self.assertEqual(KeyboardState().system, "windows")
        # The Windows path must stay what 0.1.x sent.
        self.assertEqual(keymap.FORCE_MASK, keymap.SHIFT_BITS | keymap.MOD_RALT)
        self.assertEqual(set(keymap.ALTGR_KEYS), {("linux", "es"), ("android", "es")})

    def test_golden_table_covers_every_sym_char(self):
        chars = set(keymap.SYM_CHARS.values())
        self.assertEqual(len(chars), 32)
        for combo in COMBOS:
            self.assertEqual(set(EXPECTED[combo]), chars, combo)

    def test_every_sym_char_on_every_system_and_layout(self):
        for system, layout in COMBOS:
            for code, ch in keymap.SYM_CHARS.items():
                kb = KeyboardState(layout, system)
                self.assertIn(ch, kb._table)
                self.assertEqual(typed(kb, code), EXPECTED[(system, layout)][ch],
                                 (system, layout, ch))

    def test_only_tilde_differs_on_linux(self):
        for layout, differs in (("es", {"~"}), ("us", set())):
            win, lin = KeyboardState(layout, "windows"), KeyboardState(layout, "linux")
            self.assertEqual({ch for ch in keymap.SYM_CHARS.values()
                              if win._table[ch] != lin._table[ch]}, differs, layout)

    def test_linux_es_tilde(self):
        kb = KeyboardState("es", "linux")
        self.assertEqual(kb.press(55), [report(RALT, 0x33), bytes(8),
                                        report(0, keymap.USAGE_SPACE), bytes(8)])
        self.assertEqual(kb.release(55), [])

    def test_android_es_ctrl_alt(self):
        # Ctrl+Alt is not AltGr on Android: AirKeys sends AltGr itself, with
        # the keys of Android's "Spanish" layout (dead ~ on AltGr+4).
        for code, usage in ((2, 0x1E), (3, 0x1F), (4, 0x20), (5, 0x21), (7, 0x23), (18, 0x08)):
            kb = KeyboardState("es", "android")
            kb.press(29)
            kb.press(56)
            self.assertEqual(kb.press(code), [report(RALT, usage)], code)
        kb = KeyboardState("us", "android")
        kb.press(29)
        kb.press(56)
        self.assertEqual(kb.press(18), [report(keymap.MOD_LCTRL | keymap.MOD_LALT, 0x08)])

    def test_set_system(self):
        kb = KeyboardState("es")
        for bad in ("beos", None, 3, ["linux"], "Linux"):
            kb.set_system("linux")
            kb.set_system(bad)
            self.assertEqual(kb.system, "windows", bad)
            self.assertEqual(typed(kb, 55), WINDOWS_ES["~"])

    def test_layout_and_system_both_recompute_the_table(self):
        kb = KeyboardState("us", "linux")
        self.assertEqual(typed(kb, 55), WINDOWS_US["~"])
        kb.set_layout("es")
        self.assertEqual(typed(kb, 55), (0x33, RALT, True))
        kb.set_system("windows")
        self.assertEqual(typed(kb, 55), WINDOWS_ES["~"])
        kb.set_system("linux")
        self.assertEqual(typed(kb, 55), (0x33, RALT, True))
        kb.set_layout("us")
        self.assertEqual(typed(kb, 55), WINDOWS_US["~"])


CTRL, ALT, SHIFT, E = 29, 56, 42, 18


class AltGrEmulationTest(unittest.TestCase):
    """Linux + Spanish: Ctrl+Alt+1..6/E type what they type on Windows."""

    def chord(self, kb, code):
        """Ctrl+Alt+code (pressed in that order): the reports of the key."""
        kb.press(CTRL)
        kb.press(ALT)
        return kb.press(code)

    def test_ctrl_alt_e_is_euro(self):
        kb = KeyboardState("es", "linux")
        self.assertEqual(kb.press(CTRL), [report(MOD_LCTRL)])
        self.assertEqual(kb.press(ALT), [report(MOD_LCTRL | keymap.MOD_LALT)])
        self.assertEqual(kb.press(E), [bytes([0x40, 0, 0x08, 0, 0, 0, 0, 0])])
        # Ctrl and Alt stay hidden until they go up: no Ctrl+Alt (and no
        # lone Alt tap) reaches the PC after the €.
        self.assertEqual(kb.release(E), [bytes(8)])
        self.assertEqual(kb.release(ALT), [])
        self.assertEqual(kb.release(CTRL), [])

    def test_each_key(self):
        for code, usage in ((2, 0x1E), (3, 0x1F), (4, 0x20), (6, 0x08), (7, 0x23), (E, 0x08)):
            kb = KeyboardState("es", "linux")
            self.assertEqual(self.chord(kb, code), [report(RALT, usage)], code)

    def test_four_is_a_dead_tilde_without_space(self):
        kb = KeyboardState("es", "linux")
        self.assertEqual(self.chord(kb, 5), [report(RALT, 0x33)])     # AltGr+Ñ
        self.assertEqual(kb.release(5), [bytes(8)])

    def test_releasing_ctrl_first_keeps_altgr_e(self):
        kb = KeyboardState("es", "linux")
        self.chord(kb, E)
        self.assertEqual(kb.release(CTRL), [])
        self.assertEqual(kb.release(E), [bytes(8)])
        self.assertEqual(kb.release(ALT), [])

    def test_repeated_euro(self):
        kb = KeyboardState("es", "linux")
        self.assertEqual(self.chord(kb, E), [report(RALT, 0x08)])
        self.assertEqual(kb.release(E), [bytes(8)])
        self.assertEqual(kb.press(E), [report(RALT, 0x08)])
        self.assertEqual(kb.release(E), [bytes(8)])
        self.assertEqual(kb.press(6), [report(RALT, 0x08)])           # 5 is € too
        self.assertEqual(kb.release(6), [bytes(8)])

    def test_real_shortcut_after_a_euro_gets_ctrl_alt_back(self):
        kb = KeyboardState("es", "linux")
        self.chord(kb, E)
        kb.release(E)
        self.assertEqual(kb.press(20), [report(MOD_LCTRL | keymap.MOD_LALT, 0x17)])   # T

    def test_latch_ends_when_ctrl_and_alt_are_up(self):
        kb = KeyboardState("es", "linux")
        self.chord(kb, E)
        kb.release(E)
        kb.release(CTRL)
        kb.release(ALT)
        self.assertFalse(kb.altgr_latch)
        self.assertEqual(kb.press(ALT), [report(keymap.MOD_LALT)])    # a plain Alt again

    def test_release_all_clears_the_latch(self):
        kb = KeyboardState("es", "linux")
        self.chord(kb, E)
        kb.release_all()
        self.assertFalse(kb.altgr_latch)
        self.assertEqual(kb.press(CTRL), [report(MOD_LCTRL)])

    def test_other_ctrl_alt_combinations_pass_through(self):
        ctrl_alt = MOD_LCTRL | keymap.MOD_LALT
        for code, usage in ((20, 0x17), (59, 0x3A), (111, 0x4C), (14, 0x2A), (103, 0x52),
                            (105, 0x50), (8, 0x24), (11, 0x27), (30, 0x04)):
            kb = KeyboardState("es", "linux")
            self.assertEqual(self.chord(kb, code), [report(ctrl_alt, usage)], code)
            self.assertFalse(kb.altgr_latch)
            self.assertEqual(kb.release(code), [report(ctrl_alt)])
        kb = KeyboardState("es", "linux")
        self.assertEqual(self.chord(kb, 27), [report(ctrl_alt | RALT, 0x1F)])   # Sym '@'

    def test_needs_exactly_ctrl_and_alt(self):
        ctrl_alt = MOD_LCTRL | keymap.MOD_LALT
        cases = (((CTRL, ALT, SHIFT), ctrl_alt | LSHIFT), ((ALT,), keymap.MOD_LALT),
                 ((CTRL,), MOD_LCTRL), ((CTRL, ALT, 125), ctrl_alt | keymap.MOD_LGUI),
                 ((CTRL, 100), MOD_LCTRL | RALT), ((CTRL, ALT, 100), ctrl_alt | RALT))
        for mods, bits in cases:
            kb = KeyboardState("es", "linux")
            for m in mods:
                kb.press(m)
            self.assertEqual(kb.press(E), [report(bits, 0x08)], mods)

    def test_right_ctrl_counts_as_ctrl(self):
        kb = KeyboardState("es", "linux")
        kb.press(97)
        kb.press(ALT)
        self.assertEqual(kb.press(E), [report(RALT, 0x08)])

    def test_only_linux_spanish(self):
        for layout, system in (("es", "windows"), ("us", "linux"), ("us", "windows")):
            kb = KeyboardState(layout, system)
            self.assertEqual(self.chord(kb, E), [bytes([0x05, 0, 0x08, 0, 0, 0, 0, 0])],
                             (layout, system))
            self.assertEqual(kb.release(E), [report(MOD_LCTRL | keymap.MOD_LALT)])


class Legacy011KeyboardState:
    """KeyboardState exactly as AirKeys Zero 0.1.1 shipped it (minus
    comments), kept to prove that the Windows path did not change."""

    def __init__(self, layout="es"):
        self.layout = "es"
        self.set_layout(layout)
        self.physical_mods = 0
        self.held = []
        self.last = bytes(8)

    def set_layout(self, layout):
        if layout in keymap.LAYOUTS:
            self.layout = layout

    def _report(self):
        mods = self.physical_mods
        if self.held and self.held[-1][2] is not None:
            mods = (mods & ~(keymap.SHIFT_BITS | keymap.MOD_RALT)) | self.held[-1][2]
        if len(self.held) > 6:
            return bytes([mods & 0xFF, 0] + [keymap.USAGE_ROLLOVER] * 6)
        keys = [u for _, u, _ in self.held]
        keys += [0] * (6 - len(keys))
        return bytes([mods & 0xFF, 0] + keys)

    def _emit(self, out):
        report = self._report()
        if report != self.last:
            self.last = report
            out.append(report)

    def resolve(self, code):
        if code in keymap.SYM_CHARS:
            ch = keymap.SYM_CHARS[code]
            entry = keymap.LAYOUTS[self.layout].get(ch)
            if entry:
                return entry
        usage = keymap.USAGES.get(code)
        if usage is None:
            return None
        return usage, None, False

    def _drop_usage(self, usage, out):
        if any(h[1] == usage for h in self.held):
            self.held = [h for h in self.held if h[1] != usage]
            self._emit(out)

    def press(self, code):
        out = []
        if code in keymap.MODIFIERS:
            self.physical_mods |= keymap.MODIFIERS[code]
            self._emit(out)
            return out
        resolved = self.resolve(code)
        if resolved is None:
            return out
        usage, forced, dead = resolved
        if dead:
            self._drop_usage(usage, out)
            self.held.append((code, usage, forced))
            self._emit(out)
            self.held.pop()
            self._emit(out)
            self._drop_usage(keymap.USAGE_SPACE, out)
            self.held.append((code, keymap.USAGE_SPACE, 0))
            self._emit(out)
            self.held.pop()
            self._emit(out)
            return out
        self.held = [h for h in self.held if h[0] != code]
        self._drop_usage(usage, out)
        self.held.append((code, usage, forced))
        self._emit(out)
        return out

    def release(self, code):
        out = []
        if code in keymap.MODIFIERS:
            self.physical_mods &= ~keymap.MODIFIERS[code]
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
        out = []
        self._emit(out)
        return out


class WindowsDifferentialTest(unittest.TestCase):
    """Random typing (modifiers, Sym and dead keys, Ctrl+Alt+E/1-6, more than
    six keys, unknown codes) gives byte-identical reports to 0.1.1 for every
    combination that must not change: Windows on both layouts, and Linux with
    the US layout."""

    POOL = (sorted(keymap.MODIFIERS) + list(range(2, 12)) + [16, 17, 18, 19, 20, 30, 31, 44]
            + sorted(keymap.SYM_CHARS) + [14, 15, 28, 57, 59, 103, 111, 383, 464])

    def run_sequence(self, seed, layout, system):
        import random
        rnd = random.Random(seed)
        new, old = KeyboardState(layout, system), Legacy011KeyboardState(layout)
        down = set()
        for step in range(400):
            if rnd.random() < 0.01:
                self.assertEqual(new.release_all(), old.release_all())
                down.clear()
                continue
            # Mostly a few keys at a time (like real typing), sometimes more.
            if down and rnd.random() < 0.55:
                code = rnd.choice(sorted(down))
                down.discard(code)
                got, want = new.release(code), old.release(code)
            else:
                code = rnd.choice([c for c in self.POOL if c not in down])
                down.add(code)
                got, want = new.press(code), old.press(code)
            self.assertEqual(got, want, (seed, step, layout, system, code))

    def test_same_reports_as_0_1_1(self):
        for layout, system in (("es", "windows"), ("us", "windows"), ("us", "linux")):
            for seed in range(60):
                self.run_sequence(seed, layout, system)



# ---------------------------------------------------------------- text typer
N = bytes(8)        # all keys released


def press(mods, usage):
    return bytes([mods, 0, usage, 0, 0, 0, 0, 0])


def strokes(reports):
    """[(mods, usage)] of the press reports, checking that each is followed
    by an all-released report."""
    assert len(reports) % 2 == 0
    out = []
    for down, up in zip(reports[0::2], reports[1::2]):
        assert up == N and down != N, (down, up)
        assert down[1] == 0 and not any(down[3:]), down
        out.append((down[0], down[2]))
    return out


S, AG = MOD_LSHIFT, MOD_RALT
ACUTE, DIAERESIS = (0, 0x34), (S, 0x34)


class TypeTextGoldenTest(unittest.TestCase):
    PHRASE = "¿Qué tal, Ñandú?"
    ES = [(S, 0x2E), (S, 0x14), (0, 0x18), ACUTE, (0, 0x08), (0, 0x2C),
          (0, 0x17), (0, 0x04), (0, 0x0F), (0, 0x36), (0, 0x2C),
          (S, 0x33), (0, 0x04), (0, 0x11), (0, 0x07), ACUTE, (0, 0x18), (S, 0x2D)]
    US = [(S, 0x14), (0, 0x18), (0, 0x08), (0, 0x2C), (0, 0x17), (0, 0x04), (0, 0x0F),
          (0, 0x36), (0, 0x2C), (S, 0x11), (0, 0x04), (0, 0x11), (0, 0x07), (0, 0x18),
          (S, 0x38)]

    def test_spanish_windows_and_linux(self):
        # ¿ Q (dead ´) e ... : the strokes the prototype typed on a Windows ES PC.
        for system in keymap.SYSTEMS:
            reports, typed, dropped = keymap.type_text(self.PHRASE, "es", system)
            self.assertEqual(strokes(reports), self.ES, system)
            self.assertEqual((typed, dropped), (len(self.PHRASE), 0))

    def test_us_strips_accents_and_drops_inverted_marks(self):
        for system in keymap.SYSTEMS:
            reports, typed, dropped = keymap.type_text(self.PHRASE, "us", system)
            self.assertEqual(strokes(reports), self.US, system)
            self.assertEqual((typed, dropped), (len("Que tal, Nandu?"), 0))

    def test_every_press_is_followed_by_a_release(self):
        reports, _, _ = keymap.type_text("aa", "es")
        self.assertEqual(reports, [press(0, 0x04), N, press(0, 0x04), N])


class TypeTextSpanishTest(unittest.TestCase):
    def one(self, ch, system="windows", caps=False, layout="es"):
        reports, typed, dropped = keymap.type_text(ch, layout, system, caps)
        self.assertEqual((typed, dropped), (1, 0), ch)
        return strokes(reports)

    def test_spanish_letters_and_signs(self):
        table = {"ñ": [(0, 0x33)], "Ñ": [(S, 0x33)], "ç": [(0, 0x31)], "Ç": [(S, 0x31)],
                 "¡": [(0, 0x2E)], "¿": [(S, 0x2E)], "º": [(0, 0x35)], "ª": [(S, 0x35)],
                 "€": [(AG, 0x08)], "·": [(S, 0x20)]}
        for system in keymap.SYSTEMS:
            for ch, want in table.items():
                self.assertEqual(self.one(ch, system), want, (ch, system))

    def test_accented_vowels(self):
        vowels = dict(zip("aeiou", (0x04, 0x08, 0x0C, 0x12, 0x18)))
        for system in keymap.SYSTEMS:
            for base, usage in vowels.items():
                self.assertEqual(self.one("áéíóú"["aeiou".index(base)], system),
                                 [ACUTE, (0, usage)])
                self.assertEqual(self.one("ÁÉÍÓÚ"["aeiou".index(base)], system),
                                 [ACUTE, (S, usage)])
                self.assertEqual(self.one("äëïöü"["aeiou".index(base)], system),
                                 [DIAERESIS, (0, usage)])
                self.assertEqual(self.one("àèìòù"["aeiou".index(base)], system),
                                 [(0, 0x2F), (0, usage)])
                self.assertEqual(self.one("âêîôû"["aeiou".index(base)], system),
                                 [(S, 0x2F), (0, usage)])

    def test_u_diaeresis(self):
        self.assertEqual(self.one("ü"), [DIAERESIS, (0, 0x18)])
        self.assertEqual(self.one("Ü"), [DIAERESIS, (S, 0x18)])

    def test_marks_on_their_own(self):
        self.assertEqual(self.one("´"), [ACUTE, (0, 0x2C)])
        self.assertEqual(self.one("¨"), [DIAERESIS, (0, 0x2C)])

    def test_decomposed_input(self):
        self.assertEqual(self.one("e\u0301"), [ACUTE, (0, 0x08)])

    def test_other_marks_type_the_bare_letter(self):
        self.assertEqual(self.one("ã"), [(0, 0x04)])
        self.assertEqual(self.one("Ő"), [(S, 0x12)])

    def test_punctuation_comes_from_layouts(self):
        for ch, (usage, mods, dead) in keymap.LAYOUTS["es"].items():
            if ch == "~":
                continue
            want = [(mods, usage)] + ([(0, keymap.USAGE_SPACE)] if dead else [])
            self.assertEqual(self.one(ch), want, ch)

    def test_dead_key_symbols_use_system_overrides(self):
        self.assertEqual(self.one("~", "windows"), [(AG, 0x21), (0, 0x2C)])
        self.assertEqual(self.one("~", "linux"), [(AG, 0x33), (0, 0x2C)])
        self.assertEqual(self.one("^", "linux"), [(S, 0x2F), (0, 0x2C)])
        self.assertEqual(self.one("`", "windows"), [(0, 0x2F), (0, 0x2C)])

    def test_digits(self):
        reports, typed, _ = keymap.type_text("1234567890", "es")
        self.assertEqual(strokes(reports), [(0, u) for u in range(0x1E, 0x28)])
        self.assertEqual(typed, 10)


class TypeTextCapsLockTest(unittest.TestCase):
    def run_caps(self, text, layout="es"):
        return strokes(keymap.type_text(text, layout, caps=True)[0])

    def test_letters_flip(self):
        self.assertEqual(self.run_caps("aA"), [(S, 0x04), (0, 0x04)])
        self.assertEqual(self.run_caps("aA", "us"), [(S, 0x04), (0, 0x04)])

    def test_enye_and_cedilla_flip_on_spanish(self):
        self.assertEqual(self.run_caps("ñÑçÇ"), [(S, 0x33), (0, 0x33), (S, 0x31), (0, 0x31)])

    def test_vowel_after_dead_key_flips_not_the_dead_key(self):
        self.assertEqual(self.run_caps("á"), [ACUTE, (S, 0x04)])
        self.assertEqual(self.run_caps("Ú"), [ACUTE, (0, 0x18)])
        self.assertEqual(self.run_caps("ü"), [DIAERESIS, (S, 0x18)])

    def test_digits_punctuation_and_altgr_do_not_flip(self):
        self.assertEqual(self.run_caps("1.€¿"), [(0, 0x1E), (0, 0x37), (AG, 0x08), (S, 0x2E)])
        self.assertEqual(self.run_caps(";", "us"), [(0, 0x33)])     # 0x33 is not Ñ on US
        self.assertEqual(strokes(keymap.type_text("~", "es", "linux", True)[0]),
                         [(AG, 0x33), (0, 0x2C)])


class TypeTextSafetyTest(unittest.TestCase):
    SAMPLE = ("¿Qué tal, Ñandú? ¡Pingüino! «hola» “x” 50 € 3º 4ª ç Ç ~ ^ ` @ # | [ ] { } \\ "
              "' \" ; : , . - _ ( ) = + * / & % $ ! ? < > àâäéèêëíïóöôúùûü ÁÉÍÓÚ y ý … – —")

    def test_never_ctrl_alt_or_gui(self):
        for layout in keymap.TEXT_LAYOUTS:
            for system in keymap.SYSTEMS:
                for caps in (False, True):
                    reports, typed, _ = keymap.type_text(self.SAMPLE, layout, system, caps)
                    self.assertGreater(typed, 50)
                    allowed = MOD_LSHIFT | (MOD_RALT if layout == "es" else 0)
                    for mods, _usage in strokes(reports):
                        self.assertEqual(mods & ~allowed, 0, (layout, system, mods))

    def test_never_enter_from_text(self):
        for layout in keymap.TEXT_LAYOUTS:
            reports, typed, dropped = keymap.type_text("a\nb\r\tc\x00\x1b", layout)
            self.assertNotIn(keymap.USAGE_ENTER, [u for _m, u in strokes(reports)])
            self.assertEqual((typed, dropped), (3, 5))

    def test_enter_token(self):
        reports, typed, dropped = keymap.type_text(["Hola.", keymap.ENTER, "x"], "es")
        self.assertEqual(strokes(reports)[5], (0, keymap.USAGE_ENTER))
        self.assertEqual((typed, dropped), (7, 0))
        reports, typed, _ = keymap.type_text(keymap.ENTER, "us")
        self.assertEqual(reports, [press(0, 0x28), N])
        self.assertEqual(typed, 1)

    def test_unknown_characters_are_dropped_and_counted(self):
        reports, typed, dropped = keymap.type_text("a☃b😀c", "es")
        self.assertEqual(strokes(reports), [(0, 0x04), (0, 0x05), (0, 0x06)])
        self.assertEqual((typed, dropped), (3, 2))
        _, typed, dropped = keymap.type_text("€ß", "us")
        self.assertEqual((typed, dropped), (0, 2))

    def test_bad_pieces(self):
        with self.assertRaises(TypeError):
            keymap.type_text(["a", None], "es")

    def test_unknown_layout_and_system_fall_back(self):
        self.assertEqual(keymap.type_text("ñ~", "fr", "beos"), keymap.type_text("ñ~", "es", "windows"))

    def test_typographic_characters(self):
        self.assertEqual(keymap.type_text("«a»…–", "es")[0], keymap.type_text('"a"...-', "es")[0])
        self.assertEqual(keymap.type_text("“a” ‘b’", "us")[0], keymap.type_text("\"a\" 'b'", "us")[0])

    def test_empty(self):
        self.assertEqual(keymap.type_text("", "es"), ([], 0, 0))
        self.assertEqual(keymap.type_text([], "es"), ([], 0, 0))


class StripForUsTest(unittest.TestCase):
    def test_strip(self):
        self.assertEqual(keymap.strip_for_us("¿Qué año, niño? ¡Pingüino! Ça"),
                         "Que ano, nino? Pinguino! Ca")
        self.assertEqual(keymap.strip_for_us("«a» “b” ‘c’ …"), "\"a\" \"b\" 'c' ...")
        self.assertEqual(keymap.strip_for_us("3º 4ª"), "3o 4a")
        self.assertEqual(keymap.strip_for_us("plain text"), "plain text")


class TextStrokesTest(unittest.TestCase):
    def test_per_character(self):
        chars, dropped = keymap.text_strokes(["á", keymap.ENTER, "b"], "es")
        self.assertEqual([len(c) for c in chars], [4, 2, 2])
        self.assertEqual(dropped, 0)
        flat = [r for c in chars for r in c]
        self.assertEqual(flat, keymap.type_text(["á", keymap.ENTER, "b"], "es")[0])

    def test_chars_sent(self):
        chars, _ = keymap.text_strokes("ábc", "es")     # 4 + 2 + 2 reports
        for sent, done in ((0, 0), (3, 0), (4, 1), (5, 1), (6, 2), (8, 3), (99, 3)):
            self.assertEqual(keymap.chars_sent(chars, sent), done, sent)

    def test_cut_rest(self):
        chars, _ = keymap.text_strokes("ábc", "es")     # 4 + 2 + 2 reports
        a, b = chars[0], chars[1]
        for sent, rest in ((0, ()), (1, a[1:]), (2, a[2:]), (3, a[3:]), (4, ()), (5, b[1:]),
                           (6, ()), (8, ()), (99, ())):
            self.assertEqual(keymap.cut_rest(chars, sent), tuple(rest), sent)


class EditReportsTest(unittest.TestCase):
    def test_backspace(self):
        self.assertEqual(keymap.edit_reports("backspace", 3), [press(0, 0x2A), N] * 3)
        self.assertEqual(keymap.edit_reports("backspace"), [press(0, 0x2A), N])
        self.assertEqual(keymap.edit_reports("backspace", 0), [])

    def test_ctrl_keys(self):
        self.assertEqual(keymap.edit_reports("ctrl_backspace"), [press(MOD_LCTRL, 0x2A), N])
        self.assertEqual(keymap.edit_reports("ctrl_z"), [press(MOD_LCTRL, 0x1D), N])

    def test_unknown_kind(self):
        with self.assertRaises(KeyError):
            keymap.edit_reports("alt_f4")


if __name__ == "__main__":
    unittest.main()
