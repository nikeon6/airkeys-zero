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
        self.assertEqual(keymap.SYSTEMS, ("windows", "linux"))
        self.assertEqual(keymap.DEFAULT_SYSTEM, "windows")
        self.assertEqual(KeyboardState().system, "windows")
        # The Windows path must stay what 0.1.x sent.
        self.assertEqual(keymap.FORCE_MASK, keymap.SHIFT_BITS | keymap.MOD_RALT)
        self.assertEqual(set(keymap.ALTGR_KEYS), {("linux", "es")})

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


if __name__ == "__main__":
    unittest.main()
