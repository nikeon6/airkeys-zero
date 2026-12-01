"""Every on-screen text fits the 320 px LCD, measured with the real fonts.

Skipped where Pillow or the DejaVu fonts are missing; the device has both, and
the GitHub workflow installs them so these tests run there."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys.i18n import TEXTS  # noqa: E402

try:
    from PIL import ImageFont
except ImportError:          # pragma: no cover
    ImageFont = None

FONT_DIRS = ["/usr/share/fonts/truetype/dejavu/", "C:/Windows/Fonts/"]
W = 320
MARGIN = 10                  # texts start at x=10 and must end by x=310

# (font, size, keys) as drawn by app.py's setup, password, error and menu screens.
DRAWN = [
    ("DejaVuSans.ttf", 13, ["setup_1", "setup_2", "setup_3", "setup_4", "restore_1",
                            "restore_2", "restore_3", "restore_4", "pw_1", "working",
                            "manual", "e_denied", "e_missing", "e_timeout", "e_error",
                            "e_expired", "e_notapplied", "e_overridden", "see"]),
    ("DejaVuSans-Bold.ttf", 13, ["setup_title", "restore_title", "e_badpass"]),
    ("DejaVuSans.ttf", 11, ["setup_hint", "restore_hint", "pw_hint", "back_hint", "menu_hint"]),
]


def find_font(name):
    for d in FONT_DIRS:
        if os.path.exists(d + name):
            return d + name
    return None


@unittest.skipIf(ImageFont is None or not find_font("DejaVuSans.ttf"), "needs Pillow + DejaVu")
class TextsFitTest(unittest.TestCase):
    def test_setup_texts_fit(self):
        for name, size, keys in DRAWN:
            font = ImageFont.truetype(find_font(name), size)
            for lang, table in TEXTS.items():
                for key in keys:
                    width = font.getlength(table[key])
                    self.assertLessEqual(width, W - 2 * MARGIN,
                                         "%s/%s is %d px wide" % (lang, key, width))

    def test_toasts_fit(self):
        # Bold, at x=12 on the main screen (x=10 in the menu).
        font = ImageFont.truetype(find_font("DejaVuSans-Bold.ttf"), 13)
        for lang, table in TEXTS.items():
            for key in ("bt_done", "bt_restored", "bt_saved", "bt_restored_saved", "no_service"):
                self.assertLessEqual(font.getlength(table[key]), W - 12 - MARGIN, (lang, key))

    def test_status_line_fits(self):
        # Drawn at x=28 after the status dot.
        font = ImageFont.truetype(find_font("DejaVuSans.ttf"), 13)
        for lang, table in TEXTS.items():
            for key in ("bt_needed", "err_hid_busy"):
                self.assertLessEqual(font.getlength(table[key]), W - 28 - MARGIN, (lang, key))

    def test_fit_text(self):
        from PIL import Image, ImageDraw
        stub = "fcntl" not in sys.modules
        try:
            import fcntl  # noqa: F401
            stub = False
        except ImportError:     # Windows: app.py only needs it on the device
            sys.modules["fcntl"] = __import__("types").ModuleType("fcntl")
        try:
            from airkeys.app import fit_text
        finally:
            if stub:
                sys.modules.pop("fcntl", None)
        d = ImageDraw.Draw(Image.new("RGB", (W, 20)))
        font = ImageFont.truetype(find_font("DejaVuSans.ttf"), 13)
        self.assertEqual(fit_text(d, "Connected to PC", font, 282), "Connected to PC")
        self.assertEqual(fit_text(d, "Line1\nLine2", font, 282), "Line1 Line2")
        # Cut at 120 characters even where they would fit (zero-width): still "…".
        self.assertTrue(fit_text(d, "\u200b" * 130 + "PC", font, 282).endswith("…"))
        for name in ("LAPTOP-WORKSTATION-01" * 3, "W" * 248, ""):
            out = fit_text(d, "Conectando con " + name, font, 282)
            self.assertLessEqual(d.textlength(out, font=font), 282)
            self.assertNotIn("\n", out)

    def test_menu_bt_row_fits(self):
        # Label at x=14 (bold when selected), value right-aligned at W-14.
        bold = ImageFont.truetype(find_font("DejaVuSans-Bold.ttf"), 13)
        plain = ImageFont.truetype(find_font("DejaVuSans.ttf"), 13)
        for lang, table in TEXTS.items():
            for value in ("bt_ready_v", "bt_needed_v", "bt_stopped_v"):
                gap = (W - 14 - plain.getlength(table[value])) - (14 + bold.getlength(table["m_bt"]))
                self.assertGreater(gap, 12, (lang, value))

    def test_manual_command_fits(self):
        font = ImageFont.truetype(find_font("DejaVuSansMono.ttf") or find_font("DejaVuSans.ttf"), 13)
        for cmd in ("sudo airkeys-zero-bluetooth enable", "sudo airkeys-zero-bluetooth disable",
                    "systemctl cat bluetooth"):
            self.assertLessEqual(font.getlength(cmd), W - 2 * MARGIN)


if __name__ == "__main__":
    unittest.main()
