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

    def test_every_system_has_its_texts(self):
        from airkeys.keymap import SYSTEMS
        for lang, table in TEXTS.items():
            for system in SYSTEMS:
                for key in ["sys_" + system] + ["pair_%s_%d" % (system, i) for i in (1, 2, 3)]:
                    self.assertIn(key, table, (lang, key))

    def test_one_placeholder(self):
        for lang, table in TEXTS.items():
            for key in ("pair_title", "sys_for"):
                self.assertEqual(table[key].count("{}"), 1, (lang, key))
        self.assertEqual(tr("en", "pair_title", tr("en", "sys_linux")), "Pair with Linux")
        self.assertEqual(tr("es", "pair_title", tr("es", "sys_windows")), "Emparejar con Windows")

    def test_update_texts(self):
        from airkeys.updater import ERROR_KEYS, HINT_KEYS
        phases = ["upd_ph_" + p for p in ("check", "auth", "download", "verify", "preparing",
                                          "install", "restart")]
        for lang, table in TEXTS.items():
            for key in list(ERROR_KEYS.values()) + list(HINT_KEYS.values()) + phases:
                self.assertIn(key, table, (lang, key))
            for key in ("m_update", "upd_badge", "upd_toast", "upd_none", "upd_found", "upd_done",
                        "upd_reopen", "upd_pw_1", "upd_ph_download", "m_store", "upd_store_only"):
                self.assertEqual(table[key].count("{}"), 1, (lang, key))
            self.assertEqual(table["upd_versions"].count("{}"), 2, lang)
            for key in phases:
                if key != "upd_ph_download":     # formatted with the version all the same
                    self.assertEqual(table[key].count("{}"), 0, (lang, key))
        self.assertEqual(tr("es", "upd_ph_install", "0.2.1"), "Instalando…")
        self.assertEqual(tr("en", "upd_ph_preparing"), "Preparing the install…")
        self.assertEqual(tr("es", "upd_ph_preparing"), "Preparando la instalación…")

    def test_setup_screen_reassures(self):
        # Feedback from the device test: "it can be undone" next to "turns
        # off" sounded dangerous. The screen says why it is needed, that it is
        # needed once and that BLE keyboards keep working; how to undo it
        # stays in the menu row and the docs.
        for lang, table in TEXTS.items():
            text = " ".join(table[k] for k in ("setup_title", "setup_1", "setup_2",
                                                "setup_3", "setup_4", "setup_hint")).lower()
            for word in ("undo", "undone", "deshac", "turns off", "turn off", "apaga"):
                self.assertNotIn(word, text, (lang, word))
            self.assertIn("ble", text, lang)
            self.assertTrue("once" in text or "una vez" in text, lang)
        self.assertEqual(tr("en", "setup_hint"), "Enter set up · Esc not now")
        self.assertEqual(tr("es", "setup_hint"), "Enter preparar · Esc ahora no")

    def test_format_and_fallback(self):
        self.assertEqual(tr("en", "connected", "PC"), "Connected to PC")
        self.assertEqual(tr("xx", "mouse"), "MOUSE")


if __name__ == "__main__":
    unittest.main()
