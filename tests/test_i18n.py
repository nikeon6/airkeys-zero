import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys.i18n import TEXTS, tr  # noqa: E402


class I18nTest(unittest.TestCase):
    def test_same_keys_in_every_language(self):
        keys = set(TEXTS["en"])
        for lang, table in TEXTS.items():
            self.assertEqual(set(table), keys, lang)

    def test_format_and_fallback(self):
        self.assertEqual(tr("en", "connected", "PC"), "Connected to PC")
        self.assertEqual(tr("xx", "mouse"), "MOUSE")


if __name__ == "__main__":
    unittest.main()
