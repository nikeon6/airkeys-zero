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

    def test_voice_texts(self):
        # The values each text is formatted with in app.py (str.format
        # ignores extra ones: "Frees {} MB. To dictate in {} again" names
        # the language where the Spanish line leaves it for the next one).
        args = {"v_mb": 1, "v_f_cmds": 3, "v_f_model_get": 1, "v_f_model_del": 1, "v_capped": 1,
                "v_deleted": 1, "e_v_nopc": 1, "v_intro_4": 2, "v_intro_5": 1,
                "v_dl_source": 1, "v_dl_progress": 3,
                "e_v_space": 1, "v_help_4": 3, "v_help_5": 1, "v_st_loading": 1,
                "v_st_listening": 1, "v_i_quiet": 1, "v_i_cap": 1, "v_i_untyped": 1,
                "v_ask_1": 2, "v_ask_3": 1, "v_none_1": 2, "v_none_alt": 1, "v_del_title": 1,
                "v_del_1": 1}
        for lang, table in TEXTS.items():
            for key, text in table.items():
                if not key.startswith(("v_", "e_v_")):
                    continue
                n = args.get(key, 0)
                self.assertLessEqual(text.count("{}"), n, (lang, key))
                text.format(*(["x"] * n))
            # Where the model comes from and its licence (each model's own:
            # MIT for Moonshine's, Apache-2.0 for Vosk's), before and while
            # it downloads (AirKeys Zero's own GitHub release).
            for key in ("v_intro_5", "v_dl_source"):
                self.assertEqual(table[key].count("{}"), 1, (lang, key))
                self.assertIn("GitHub", table[key], (lang, key))
                self.assertIn("AirKeys Zero", table[key], (lang, key))
                for licence in ("MIT", "Apache-2.0"):
                    self.assertIn(licence, tr(lang, key, licence))
            # Honest about the microphone: AirKeys only stops using it.
            self.assertNotIn("apagado", table["v_off"])
            self.assertNotIn("graba", table["v_intro_3"])
            voice = " ".join(v for k, v in table.items() if k.startswith(("v_", "e_v_")))
            self.assertNotIn("WiFi", voice)
        # (Another engine's model of that language may still be there: the
        # delete screen says the model is needed again, not the language.)
        self.assertEqual(tr("es", "v_del_1", 44), "Libera 44 MB. Para volver a usarlo, habrá")
        self.assertEqual(tr("en", "v_del_1", 44), "Frees 44 MB. To use it again, you will")
        self.assertEqual(tr("en", "v_del_2"), "need to download it again.")

    def test_voice_engine_texts(self):
        # D2: the row and its two values, and the trade-off in plain words.
        self.assertEqual([tr("es", k) for k in ("v_m_engine", "v_eng_moonshine", "v_eng_vosk")],
                         ["Motor de voz", "Preciso", "Ligero"])
        self.assertEqual([tr("en", k) for k in ("v_m_engine", "v_eng_moonshine", "v_eng_vosk")],
                         ["Voice engine", "Accurate", "Light"])
        for lang, accurate, cpu, light, mistakes in (
                ("es", "Acierta más", "procesador", "ligero", "se equivoca"),
                ("en", "More accurate", "processor", "Lighter", "mistakes")):
            self.assertIn(accurate, tr(lang, "v_f_engine_moonshine"))
            self.assertIn(cpu, tr(lang, "v_f_engine_moonshine"))
            self.assertIn(light, tr(lang, "v_f_engine_vosk"))
            self.assertIn(mistakes, tr(lang, "v_f_engine_vosk"))
            # D3: Moonshine behind the voice points to the light engine, by
            # the name the menu gives it; Vosk's keeps today's memory words.
            for key in ("v_i_behind", "v_lag_toast"):
                self.assertIn(tr(lang, "v_eng_vosk"), tr(lang, key), (lang, key))
            self.assertIn("memor" if lang == "es" else "memory", tr(lang, "v_i_slow"))
        # D3's wording, exactly (it fits: tests/test_texts_fit.py).
        self.assertEqual(tr("es", "v_i_behind"), "Voy con retraso: prueba el motor Ligero en el menú")

    def test_extra_pause_texts(self):
        # D10: the setting, and its info line naming what it stops and that
        # they come back by themselves.
        self.assertEqual(tr("es", "v_m_extra"), "Pausar también otras apps")
        self.assertEqual(tr("en", "v_m_extra"), "Also pause other apps")
        names = ("RaspyJack", "Desk Mode", "caddy", "lldpd")
        for lang, back in (("es", "vuelven solos"), ("en", "auto-resumed")):
            footer = tr(lang, "v_f_extra")
            for name in names:
                self.assertIn(name, footer, lang)
            self.assertIn(back, footer, lang)
            # The one-time info and the ask screen name them only in their
            # "other apps" lines.
            extra = " ".join(tr(lang, "v_dinfo_x_%d" % i) for i in range(1, 6))
            plain = " ".join(tr(lang, "v_dinfo_%d" % i) for i in range(1, 6))
            ask = tr(lang, "v_ask_4x") + " " + tr(lang, "v_ask_5x")
            for name in names:
                self.assertIn(name, extra, lang)
                self.assertIn(name, ask, lang)
                self.assertNotIn(name, plain + " " + tr(lang, "v_ask_4"), lang)

    def test_format_and_fallback(self):
        self.assertEqual(tr("en", "connected", "PC"), "Connected to PC")
        self.assertEqual(tr("xx", "mouse"), "MOUSE")


if __name__ == "__main__":
    unittest.main()
