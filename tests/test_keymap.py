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


if __name__ == "__main__":
    unittest.main()
