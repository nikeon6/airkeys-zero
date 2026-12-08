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

    def test_grouped_menu_texts(self):
        # The texts outside the menu that say where something is name the
        # real path: "Menu", then the group's own label (> between them, as
        # the README writes paths; the header itself shows "Menu › Group").
        for lang, table in TEXTS.items():
            self.assertEqual(table["crumb"].count("{}"), 1, lang)
            for key, group in (("sys_hint", "m_general"), ("os_note", "m_general"),
                               ("kb_note", "m_keyboard"), ("coex_info_4", "m_connection")):
                self.assertIn("%s > %s" % (table["menu"], table[group]), table[key], (lang, key))
            # The groups' bottom lines name "PC system" where it is: on General.
            self.assertIn(table["m_system"].lower(), table["g_general_hint"].lower(), lang)
            self.assertNotIn("Linux", table["g_keyboard_hint"], lang)
            # Nothing on the main menu changes with ←→: its own hint does not say so.
            self.assertNotIn("←→", table["menu_hint_root"], lang)
            self.assertIn("←→", table["menu_hint"], lang)
            for key in ("g_conn_hint", "g_mouse_hint", "g_keyboard_hint", "g_general_hint"):
                self.assertTrue(table[key].startswith("Enter: "), (lang, key))

    def test_the_command_for_a_terminal(self):
        # In a sandbox the app only shows the command: each screen with it
        # says where to type it, by the name of Gh0st OS's app.
        for lang, table in TEXTS.items():
            for key in ("man_setup", "man_svc", "man_2", "man_hint"):
                self.assertIn("Terminal", table[key], (lang, key))
            # After a disconnect, the line under the mode names two keys.
            self.assertRegex(table["let_go_hint"], "^Enter .+ · Esc .+$")

    def test_devices_texts(self):
        self.assertEqual((tr("en", "m_connection"), tr("es", "m_connection")),
                         ("Devices", "Dispositivos"))
        for lang, table in TEXTS.items():
            # The bottom lines of the Devices page and a device's name the keys.
            for key in ("dev_none_hint", "dev_on_hint", "dev_off_hint", "link_on_hint",
                        "link_off_hint", "forget_hint"):
                self.assertTrue(table[key].startswith("Enter "), (lang, key))
                self.assertIn("· Esc ", table[key], (lang, key))
            for key in ("dev_on_hint", "dev_off_hint"):
                self.assertIn("→", table[key], (lang, key))
            for on, off, hint in (("m_disconnect", "m_connect", "dev_%s_hint"),
                                  ("m_disconnect", "m_connect", "link_%s_hint")):
                self.assertIn(table[on].lower(), table[hint % "on"], lang)
                self.assertIn(" %s " % table[off].lower(), table[hint % "off"], lang)
            # What is said about a device goes by its name, and never calls it
            # a PC: it may be a phone.
            named = ("pair_ok", "pair_nokb", "pair_stale", "pair_retry", "pair_time_dev", "forgot",
                     "forgot_there", "e_dev_away", "e_dev_refused", "e_dev_unpaired")
            for key in named:
                self.assertEqual(table[key].count("{}"), 1, (lang, key))
            for key in named + ("pair_opening", "pair_wait", "pair_nokb_1", "pair_nokb_2",
                                "pair_stale_1", "pair_retry_1", "pair_time", "pair_stopped",
                                "m_forget", "dev_none", "g_conn_hint"):
                self.assertNotIn("PC", table[key], (lang, key))
            # The old rows' names are gone from every text.
            for key, text in table.items():
                for word in ("Conexión", "Connection", "Reconectar", "Reconnect"):
                    self.assertNotIn(word, text, (lang, key))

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
        args = {"v_mb": 1, "v_f_cmds": 3, "v_f_model_get": 1, "v_f_model_del": 1, "v_f_get": 1,
                "v_f_get_moonshine": 1, "v_f_get_vosk": 1, "v_capped": 1,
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
            # D3: Moonshine stopped for its lag points to the light engine,
            # by the name the menu gives it; behind, it only asks for a
            # pause (it catches up then, and dictation goes on). Vosk's
            # keeps today's memory words.
            self.assertIn(tr(lang, "v_eng_vosk"), tr(lang, "v_lag_toast"), lang)
            self.assertNotIn(tr(lang, "v_eng_vosk"), tr(lang, "v_i_behind"), lang)
            self.assertIn("pausa" if lang == "es" else "pause", tr(lang, "v_i_behind"))
            self.assertIn("memor" if lang == "es" else "memory", tr(lang, "v_i_slow"))
        # The wording, exactly (it fits: tests/test_texts_fit.py).
        self.assertEqual(tr("es", "v_i_behind"), "Voy con retraso: haz una pausa y me pongo al día")
        self.assertEqual(tr("en", "v_i_behind"), "Falling behind: pause a moment so it catches up")

    def test_extra_pause_texts(self):
        # D10: the setting, and its info line: other apps' services, not
        # named, and where their list is (the README names them).
        self.assertEqual(tr("es", "v_m_extra"), "Pausar también otras apps")
        self.assertEqual(tr("en", "v_m_extra"), "Also pause other apps")
        names = ("raspyjack", "desk mode", "cz-desk-mode", "caddy", "lldpd")
        for lang, other, maybe in (("es", "servicios de otras apps", "quizá no funcionen"),
                                   ("en", "other apps' services", "may not work")):
            footer = tr(lang, "v_f_extra")
            # The pause choice: Enter, other apps' services that may not
            # work, and where their list is; D is the desktop alone.
            choice = " ".join(tr(lang, "v_choice_%d" % i) for i in range(1, 6))
            # The ask screen as the choice, and once chosen (only in its
            # "other apps" lines).
            ask_c = tr(lang, "v_ask_4c") + " " + tr(lang, "v_ask_5c")
            ask = tr(lang, "v_ask_4x") + " " + tr(lang, "v_ask_5x")
            for text in (footer, choice, ask_c):
                self.assertIn("README", text, lang)
            for text in (footer, choice, ask_c, ask):
                self.assertIn(other, text.lower(), lang)
                for name in names:
                    self.assertNotIn(name, text.lower(), (lang, name))
            self.assertNotIn(other, tr(lang, "v_ask_4").lower(), lang)
            self.assertIn("Enter:", choice, lang)
            self.assertIn(maybe, choice, lang)
            self.assertIn("D ", tr(lang, "v_choice_hint"), lang)
            for key in ("v_ask_hint_ct", "v_ask_hint_cr"):
                self.assertIn("D ", tr(lang, key), (lang, key))

    def test_tap_only_and_the_pause_until_exit(self):
        # Ctrl+Alt+V is pressed to start and again to finish: no text speaks
        # of holding V. The desktop pause lasts until AirKeys closes: no text
        # says it comes back after 5 minutes without dictating.
        for lang, table in TEXTS.items():
            for key, text in table.items():
                low = text.lower()
                for word in ("mantén la v", "hold v", "release v", "suelta la v", "5 min"):
                    self.assertNotIn(word, low, (lang, key))
            for key in ("v_ptt_early", "v_h_ptt"):
                self.assertNotIn(key, table, lang)
        for lang, start, again in (("es", "empezar", "otra vez"), ("en", "start", "again")):
            for keys in (("v_f_dictate",), ("v_help_1", "v_help_2")):
                text = " ".join(tr(lang, k) for k in keys)
                self.assertIn("Ctrl+Alt+V", text, (lang, keys))
                self.assertIn(start, text, (lang, keys))
                self.assertIn(again, text, (lang, keys))
        for lang, exit_ in (("es", "salir"), ("en", "exit")):
            for keys in (("v_f_desk_now",), ("v_f_extra",), ("v_ask_4",), ("v_ask_4x", "v_ask_5x"),
                         ("v_ask_4c", "v_ask_5c"),
                         ["v_choice_%d" % i for i in range(1, 6)]):
                text = " ".join(tr(lang, k) for k in keys)
                self.assertIn(exit_, text, (lang, keys))
        # The dictation screen's line for it, too: not "while you dictate".
        self.assertEqual(tr("es", "v_i_desk"), "Escritorio HDMI en pausa hasta salir de AirKeys")
        self.assertEqual(tr("en", "v_i_desk"), "HDMI desktop paused until you exit AirKeys")

    def test_format_and_fallback(self):
        self.assertEqual(tr("en", "connected", "PC"), "Connected to PC")
        self.assertEqual(tr("xx", "mouse"), "MOUSE")


if __name__ == "__main__":
    unittest.main()
