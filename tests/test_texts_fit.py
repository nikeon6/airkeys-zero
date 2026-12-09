"""Every on-screen text fits the 320 px LCD, measured with the real fonts.

Skipped where Pillow or the DejaVu fonts are missing; the device has both, and
the GitHub workflow installs them so these tests run there."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys.i18n import TEXTS  # noqa: E402
from airkeys.keymap import SYSTEMS  # noqa: E402
from airkeys.updater import ERROR_KEYS  # noqa: E402
from airkeys.voicemodels import ENGINES, LANGS, LICENSES, model  # noqa: E402

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:          # pragma: no cover
    ImageFont = None

FONT_DIRS = ["/usr/share/fonts/truetype/dejavu/", "C:/Windows/Fonts/"]
# The header's title font on the device (app.TITLE_FONT). Where it is missing,
# DejaVuSans-Bold stands in: about 8 % wider than Montserrat-Bold for the
# menu's titles, so a title that fits in it fits on the device.
TITLE_FONTS = ["/usr/share/APPLaunch/share/font/Montserrat-Bold.ttf"]
W = 320
MARGIN = 10                  # texts start at x=10 and must end by x=310

# (font, size, keys) as drawn by app.py's setup, password, error and menu screens.
DRAWN = [
    ("DejaVuSans.ttf", 13, ["setup_1", "setup_2", "setup_3", "setup_4", "restore_1",
                            "restore_2", "restore_3", "restore_4", "pw_1", "working",
                            "manual", "e_denied", "e_missing", "e_timeout", "e_error",
                            "e_expired", "e_notapplied", "e_service", "e_overridden", "see",
                            "os_q", "kb_q", "kb_q_phone",
                            # the command to type in a terminal (a sandbox)
                            "man_setup", "svc_1", "svc_2", "man_svc", "man_1", "man_2", "man_back",
                            # the pairing screen once the new device is known
                            "pair_opening", "pair_nokb_1", "pair_stale_1"]
     + ["pair_%s_%d" % (system, i) for system in SYSTEMS for i in (1, 2, 3)]
     # the update screen
     + ["upd_1", "upd_2", "upd_3", "upd_keep_on", "upd_store_hint", "upd_retry_hint"]
     + ["upd_ph_" + phase for phase in ("check", "auth", "verify", "preparing", "install",
                                        "restart")]
     + sorted(set(ERROR_KEYS.values()))
     # restarting the Bluetooth chip
     + ["chip_working", "chip_wait", "e_not_uart", "chip_reboot_hint", "e_chip_error",
        "e_chip_timeout"]
     # WiFi/BT coexistence: the one-time info, the undo ask, working and errors
     + ["coex_info_%d" % i for i in (1, 2, 3, 4)] + ["uncoex_%d" % i for i in (1, 2, 3, 4)]
     + ["coex_working", "coex_off_working", "e_coex_error", "e_coex_unsupported",
        "coex_keeps"]
     # voice dictation: the intro, download, help, ask, low memory, the
     # one-time pause choice, password and delete screens (body lines)
     + ["v_intro_1", "v_intro_2", "v_intro_3", "v_dl_unpack", "v_dl_once",
        "e_v_offline", "e_v_bad", "e_v_error", "v_help_1", "v_help_2",
        "v_help_3", "v_ask_2t", "v_ask_2r", "v_ask_4", "v_none_2", "v_none_3", "v_none_2n",
        "v_none_3n", "v_none_2h", "v_none_3h", "v_none_2r", "v_none_3r", "v_none_2g", "v_pw_1",
        "v_del_2"]
     + ["v_choice_%d" % i for i in range(1, 6)]
     # (the ask screen with "Also pause other apps" on, and as the pause choice)
     + ["v_ask_4x", "v_ask_5x", "v_ask_4c", "v_ask_5c"]),
    ("DejaVuSans-Bold.ttf", 13, ["setup_title", "restore_title", "e_badpass", "m_pair",
                                 "upd_title", "upd_working", "chip_title", "no_daemon",
                                 "esc_hold",        # the menu's toast while Esc is held
                                 "coex_info_title", "uncoex_title",
                                 "m_coex",          # (also the coexistence screens' title)
                                 # voice dictation's titles
                                 "m_voice", "v_dl_title", "v_m_help", "v_ask_title",
                                 "v_none_title", "v_choice_title"]
     + ["sys_" + system for system in SYSTEMS]),
    ("DejaVuSans.ttf", 11, ["setup_hint", "restore_hint", "pw_hint", "back_hint", "menu_hint",
                            "man_hint",
                            # the main menu's bottom lines: its own, the groups', Exit's
                            "menu_hint_root", "g_conn_hint",
                            "g_mouse_hint", "g_keyboard_hint", "g_general_hint", "exit_hint",
                            "version_hint",
                            # the Devices page's and a device's own page's
                            "dev_none_hint", "dev_on_hint", "dev_off_hint", "link_on_hint",
                            "link_off_hint", "forget_hint",
                            "pair_again", "pair_again_phone", "pair_wait", "pair_nokb_2",
                            "os_note", "os_hint", "os_hint_next", "kb_note",
                            "upd_hint", "upd_cancel_hint", "upd_wait_hint",
                            "upd_slow", "upd_closing", "upd_row_hint", "upd_exit_hint",
                            "upd_store_hint",       # (also the "store" menu row's footer)
                            "chip_row_hint",        # the "chip" menu row's footer
                            "chip_working",         # every row's footer while it restarts
                            "err_bt_off",           # "pair" and "connection" while it is off
                            "no_daemon",            # "connection" without airkeysd
                            "coex_info_hint", "uncoex_hint",
                            # the "coex" menu row's footers
                            "coex_row_hint", "coex_pending_hint", "coex_retry_hint",
                            "coex_nowifi_hint", "coex_system_hint",
                            # voice dictation: menu footers, hints, the main
                            # screen's hint and the dictation screen's info line
                            "v_row_hint", "v_row_nomodel", "hint_kb", "hint_kb_voice", "v_f_dictate",
                            "v_f_lang", "v_f_desk_auto", "v_f_desk_ask",
                            "v_f_desk_never", "v_f_desk_now", "v_f_model_dl", "v_intro_hint",
                            "v_retry_hint",
                            # the engine's trade-off, and what "Also pause other apps" stops
                            "v_f_engine_moonshine", "v_f_engine_vosk", "v_f_extra",
                            "v_f_extra_never",
                            "v_help_hint", "v_i_tight", "v_i_desk", "v_i_desk_x", "v_i_hdmi",
                            "v_i_remote", "v_i_us",
                            # behind the voice: Vosk's (memory) and Moonshine's (pause a moment)
                            "v_i_slow", "v_i_behind",
                            "v_i_nothing", "v_i_lost", "v_i_cut", "e_v_mic",
                            "e_v_engine", "e_v_killed", "e_v_restart", "v_h_toggle",
                            "v_h_typing", "v_h_paused", "v_ask_hint_t", "v_ask_hint_r",
                            "v_ask_hint_ct", "v_ask_hint_cr", "v_choice_hint", "v_del_hint"]),
]
# A typical long version for the texts that show one ("0.10.10"); longer
# offers are still allowed, and the app shortens those texts to fit.
VERSION = "0.10.10"


def find_font(name):
    for d in FONT_DIRS:
        if os.path.exists(d + name):
            return d + name
    return None


def import_app():
    stub = "fcntl" not in sys.modules
    try:
        import fcntl  # noqa: F401
        stub = False
    except ImportError:     # Windows: app.py only needs it on the device
        sys.modules["fcntl"] = __import__("types").ModuleType("fcntl")
    try:
        from airkeys import app
    finally:
        if stub:
            sys.modules.pop("fcntl", None)
    return app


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
            for key in ("bt_done", "bt_restored", "bt_saved", "bt_restored_saved", "no_service",
                        "no_daemon", "err_bt_off", "bt_starting", "bt_needed", "err_hid_busy",
                        "err_hid_listen",
                        "let_go_hint",      # (drawn in their place: what the keys do)
                        "no_pc", "sys_hint", "disconnected", "pair_time", "pair_stopped",
                        "upd_checking", "upd_offline", "upd_failed",
                        "upd_cancelled", "upd_auto_on", "upd_auto_off",
                        # the chip: its toasts, and the hints drawn (bold, x=12) where they go
                        "chip_done", "err_bt_stuck", "chip_hint", "e_not_uart", "chip_working",
                        # WiFi/BT coexistence: results, and what Enter on its row says
                        "coex_done", "coex_saved", "coex_off_done", "coex_off_later",
                        "coex_system_hint", "coex_retry_hint", "e_upd_busy",
                        # voice dictation
                        "v_on", "v_off", "v_quiet", "v_discarded", "v_type_stopped",
                        "v_keys_dropped", "v_desk_paused", "v_desk_back", "v_desk_hdmi",
                        "v_model_ok", "v_dl_cancelled", "v_undone", "e_v_desk", "e_v_restart",
                        "v_oom_toast", "e_v_killed", "v_mic_toast",
                        "v_lag_toast", "v_desk_paused_x", "v_desk_back_x"):
                self.assertLessEqual(font.getlength(table[key]), W - 12 - MARGIN, (lang, key))
            for key in ("upd_toast", "upd_none", "upd_found", "upd_done", "upd_store_only"):
                text = table[key].format(VERSION)
                self.assertLessEqual(font.getlength(text), W - 12 - MARGIN, (lang, key))
            # Where to update, also with a test build's version.
            for version in ("0.3.0~rc1", "0.3.0~test1"):
                text = table["upd_store_only"].format(version)
                self.assertLessEqual(font.getlength(text), W - 12 - MARGIN, (lang, text))

    def test_update_texts_with_versions(self):
        text = ImageFont.truetype(find_font("DejaVuSans.ttf"), 13)
        bold = ImageFont.truetype(find_font("DejaVuSans-Bold.ttf"), 13)
        small = ImageFont.truetype(find_font("DejaVuSans.ttf"), 11)
        for lang, table in TEXTS.items():
            for font, line in ((text, table["upd_versions"].format("0.10.9", VERSION)),
                               (text, table["upd_ph_download"].format(VERSION) + "  100%"),
                               (text, table["upd_ph_install"] + "  100%"),
                               (text, table["upd_reopen"].format(VERSION)),
                               (text, table["upd_pw_1"].format(VERSION)),
                               # the menu rows' labels, bold at x=14 (no value on them)
                               (bold, table["m_update"].format(VERSION)),
                               (bold, table["m_store"].format(VERSION))):
                self.assertLessEqual(font.getlength(line), W - 2 * MARGIN - 4, (lang, line))
            # The phase line while the bar says how far the whole update is.
            for key in ("upd_ph_preparing", "upd_ph_restart", "upd_ph_check", "upd_ph_auth"):
                self.assertLessEqual(text.getlength(table[key]), W - 2 * MARGIN - 4, (lang, key))
            # The header pill (small, beside CAPS and the battery).
            self.assertLessEqual(small.getlength(table["upd_badge"].format(VERSION)), 80, lang)

    def test_update_bar_percentage_fits(self):
        # The whole update's percentage, right of the bar (which ends at
        # W-52) and right-aligned at W-10: at least 4 px of gap.
        text = ImageFont.truetype(find_font("DejaVuSans.ttf"), 13)
        for pct in range(101):
            self.assertLessEqual(text.getlength("%d%%" % pct), 52 - 10 - 4, pct)

    def test_menu_updates_row_fits(self):
        bold = ImageFont.truetype(find_font("DejaVuSans-Bold.ttf"), 13)
        plain = ImageFont.truetype(find_font("DejaVuSans.ttf"), 13)
        for lang, table in TEXTS.items():
            for value in ("‹ %s ›" % table["upd_auto"], "‹ %s ›" % table["off"], "…"):
                gap = (W - 14 - plain.getlength(value)) - (14 + bold.getlength(table["m_updates"]))
                self.assertGreater(gap, 12, (lang, value))

    def test_pair_title_fits(self):
        font = ImageFont.truetype(find_font("DejaVuSans-Bold.ttf"), 13)
        for lang, table in TEXTS.items():
            for system in SYSTEMS:
                title = table["pair_title"].format(table["sys_" + system])
                self.assertLessEqual(font.getlength(title), W - 2 * MARGIN, (lang, system))

    def test_main_screen_system_label_fits(self):
        # Right-aligned at W-16 on its own line above the layout name; it must
        # stay right of KEYBOARD/TECLADO (Montserrat 30, ends at x=194).
        font = ImageFont.truetype(find_font("DejaVuSans.ttf"), 11)
        for lang, table in TEXTS.items():
            for system in SYSTEMS:
                self.assertLessEqual(font.getlength(table["sys_" + system]), 104, (lang, system))

    def test_menu_system_footer_fits(self):
        # "Applies to: <PC>" (fit_text shortens long names): with a typical
        # 20-character name it is shown whole. The same for the Devices row's
        # "Connected to <PC>" and "Connecting to <PC>…".
        font = ImageFont.truetype(find_font("DejaVuSans.ttf"), 11)
        for lang, table in TEXTS.items():
            for key in ("sys_for", "connected", "connecting"):
                text = table[key].format("DESKTOP-ABCDEFGHIJKL")
                self.assertLessEqual(font.getlength(text), W - 2 * MARGIN, (lang, key))

    def test_menu_rows_fit(self):
        # Every row of every page: the label at x=14 (bold when selected),
        # the value right-aligned at W-14, between ‹ › on the rows ←→ change.
        bold = ImageFont.truetype(find_font("DejaVuSans-Bold.ttf"), 13)
        plain = ImageFont.truetype(find_font("DejaVuSans.ttf"), 13)
        for lang, table in TEXTS.items():
            arrows = ["‹ %s ›" % table[v] for v in ("air", "tilt", "off")]
            rows = [(table["m_motion"], arrows),
                    (table["m_sens"], ["‹ %d ›" % n for n in range(1, 11)]),
                    (table["m_invert"], ["‹ %s ›" % v for v in (table["inv_none"], "X+Y")]),
                    # the tightest row of all
                    (table["m_layout"], ["‹ %s ›" % table[v] for v in ("lay_es", "lay_us")]),
                    (table["m_lang"], ["‹ %s ›" % v for v in ("Español", "English")]),
                    (table["m_system"], ["‹ %s ›" % table["sys_" + v] for v in SYSTEMS]),
                    (table["m_version"], [VERSION + "~test10"])]
            rows += [(table[key], [""]) for key in ("m_pair", "m_connect", "m_disconnect",
                                                    "m_forget", "m_exit", "dev_none",
                                                    # (in its place without airkeysd)
                                                    "no_service", "no_daemon", "bt_starting",
                                                    "bt_needed", "err_bt_off")]
            # A device with a usual name (a Windows PC's has at most 15
            # characters) whole next to its state; a longer one is shortened.
            # (Its row ends in "›", 8 px after the state: two spaces' worth.)
            rows += [("DESKTOP-A1B2C3D", [table["dev_connected"] + "  ›",
                                          table["dev_connecting"] + "  ›"])]
            for label, values in rows:
                for value in values:
                    gap = (W - 14 - plain.getlength(value)) - (14 + bold.getlength(label))
                    self.assertGreater(gap, 12, (lang, label, value))

    def test_menu_group_rows_fit(self):
        # The main menu's group rows: the label and a "›" at the right edge.
        bold = ImageFont.truetype(find_font("DejaVuSans-Bold.ttf"), 13)
        plain = ImageFont.truetype(find_font("DejaVuSans.ttf"), 13)
        for lang, table in TEXTS.items():
            for key in ("m_connection", "m_mouse", "m_keyboard", "m_voice", "m_general"):
                gap = (W - 14 - plain.getlength("›")) - (14 + bold.getlength(table[key]))
                self.assertGreater(gap, 12, (lang, key))

    def test_menu_titles_fit(self):
        # A page's header: "Menu › Mouse" from x=10, then 8 px before the
        # battery and the microphone. With CAPS on too, the page's name alone
        # (the app drops "Menu ›" when the path does not fit) still leaves
        # room for an update badge, shortened if need be (at worst "↑ 0…").
        path = next((p for p in TITLE_FONTS if os.path.exists(p)), None)
        title = ImageFont.truetype(path or find_font("DejaVuSans-Bold.ttf"), 15)
        small = ImageFont.truetype(find_font("DejaVuSans.ttf"), 11)
        for lang, table in TEXTS.items():
            right = W - MARGIN - (small.getlength("100%") + 8) - 18     # battery, microphone
            crowded = right - (small.getlength(table["caps"]) + 16)
            badge = small.getlength(table["upd_badge"].format("0…")) + 8
            for key in ("m_connection", "m_mouse", "m_keyboard", "m_voice", "m_general"):
                crumb = table["crumb"].format(table["menu"]) + " "
                self.assertLessEqual(10 + title.getlength(crumb + table[key]) + 8, right,
                                     (lang, key))
                self.assertLessEqual(10 + title.getlength(table[key]) + 8, crowded - badge,
                                     (lang, key))

    def test_texts_with_a_devices_name_fit(self):
        # The toasts (bold, in up to two lines) and the pairing screen's titles
        # (up to three) with a device's name, which is cut at NAME_MAX: what
        # is said about it is never what gets shortened.
        app = import_app()
        a = app.App.__new__(app.App)
        d = ImageDraw.Draw(Image.new("RGB", (W, 20)))
        bold = ImageFont.truetype(find_font("DejaVuSans-Bold.ttf"), 13)
        names = ("PC", "DESKTOP-A1B2C3D", "LIVING ROOM NOTEBOOK PRO 360", "LAPTOP-WORKSTATION-01-B",
                 "Tablet Ultra 9 of the living room", "linux-workstation-01.example.org")
        titles = sorted({stage[1] for stage in app.PAIR_STAGES.values()})
        for lang, table in TEXTS.items():
            for keys, lines in ((["e_dev_away", "e_dev_refused", "e_dev_unpaired", "e_v_nopc",
                                  "forgot", "forgot_there", "pair_time_dev", "connected"], 2),
                                (titles, 3)):
                for key in keys:
                    self.assertEqual(table[key].count("{}"), 1, (lang, key))
                    for name in names:
                        text = table[key].format(app.short_name(name))
                        shown = a.wrap_text(d, text, bold, W - 22, lines)
                        self.assertEqual(" ".join(shown), text, (lang, key))
                        for line in shown:
                            self.assertLessEqual(bold.getlength(line), W - 20, (lang, line))
            # (Without a name, but in two lines too.)
            shown = a.wrap_text(d, table["e_v_engine"], bold, W - 22)
            self.assertEqual(" ".join(shown), table["e_v_engine"], lang)

    def test_the_pairing_stages_fit(self):
        # Title, body and small print end above the code (y=129), whatever the
        # stage and the name.
        app = import_app()
        a = app.App.__new__(app.App)
        a.f_bold = ImageFont.truetype(find_font("DejaVuSans-Bold.ttf"), 13)
        a.f_text = ImageFont.truetype(find_font("DejaVuSans.ttf"), 13)
        a.f_small = ImageFont.truetype(find_font("DejaVuSans.ttf"), 11)
        for lang in TEXTS:
            a.settings = {"lang": lang}
            for stage in app.PAIR_STAGES:
                for name in ("PC", "LAPTOP-WORKSTATION-01-B", "W" * 48):
                    im = Image.new("RGB", (W, 170))
                    a.render_pair_stage(ImageDraw.Draw(im), stage, app.short_name(name))
                    left, top, right, bottom = im.getbbox()
                    self.assertLessEqual(bottom, 130, (lang, stage, name))
                    self.assertLessEqual(right, W - MARGIN, (lang, stage, name))

    def test_status_line_fits(self):
        # Drawn at x=28 after the status dot.
        font = ImageFont.truetype(find_font("DejaVuSans.ttf"), 13)
        for lang, table in TEXTS.items():
            for key in ("bt_needed", "bt_starting", "err_hid_busy", "err_hid_listen", "no_service",
                        "no_daemon", "err_bt_stuck", "err_bt_off", "chip_working"):
                self.assertLessEqual(font.getlength(table[key]), W - 28 - MARGIN, (lang, key))

    def test_fit_text(self):
        fit_text = import_app().fit_text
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

    def test_menu_chip_row_fits(self):
        # "Restart Bluetooth chip": a label alone, bold when selected, at x=14.
        bold = ImageFont.truetype(find_font("DejaVuSans-Bold.ttf"), 13)
        for lang, table in TEXTS.items():
            self.assertLessEqual(bold.getlength(table["m_chip"]), W - 28, lang)

    def test_chip_status_and_hint_would_not_fit_on_one_line(self):
        # Why "Enter: restart the chip" is a line of its own under the status.
        font = ImageFont.truetype(find_font("DejaVuSans.ttf"), 13)
        for lang, table in TEXTS.items():
            line = table["err_bt_stuck"] + " · " + table["chip_hint"]
            self.assertGreater(font.getlength(line), W - 28 - MARGIN, lang)

    def test_menu_bt_row_fits(self):
        # Label at x=14 (bold when selected), value right-aligned at W-14.
        bold = ImageFont.truetype(find_font("DejaVuSans-Bold.ttf"), 13)
        plain = ImageFont.truetype(find_font("DejaVuSans.ttf"), 13)
        for lang, table in TEXTS.items():
            for value in ("bt_ready_v", "bt_needed_v", "bt_stopped_v"):
                gap = (W - 14 - plain.getlength(table[value])) - (14 + bold.getlength(table["m_bt"]))
                self.assertGreater(gap, 12, (lang, value))

    def test_menu_coex_row_fits(self):
        # "WiFi/BT coexistence": label at x=14 (bold when selected), value
        # right-aligned at W-14 (never between ‹ ›: ←→ do nothing there).
        bold = ImageFont.truetype(find_font("DejaVuSans-Bold.ttf"), 13)
        plain = ImageFont.truetype(find_font("DejaVuSans.ttf"), 13)
        for lang, table in TEXTS.items():
            for value in ("coex_on_v", "off", "coex_pending_v"):
                gap = (W - 14 - plain.getlength(table[value])) - (14 + bold.getlength(table["m_coex"]))
                self.assertGreater(gap, 12, (lang, value))

    def test_menu_system_row_fits(self):
        # Selected: bold label, value between ‹ › (or a plain "—" without a PC).
        bold = ImageFont.truetype(find_font("DejaVuSans-Bold.ttf"), 13)
        plain = ImageFont.truetype(find_font("DejaVuSans.ttf"), 13)
        for lang, table in TEXTS.items():
            for value in ["‹ %s ›" % table["sys_" + s] for s in SYSTEMS] + [table["sys_none"]]:
                gap = (W - 14 - plain.getlength(value)) - (14 + bold.getlength(table["m_system"]))
                self.assertGreater(gap, 12, (lang, value))

    def test_voice_texts_with_values(self):
        """The voice texts that carry a value, with the longest one each
        can get, in both screen languages and both dictation languages."""
        body = ImageFont.truetype(find_font("DejaVuSans.ttf"), 13)
        bold = ImageFont.truetype(find_font("DejaVuSans-Bold.ttf"), 13)
        small = ImageFont.truetype(find_font("DejaVuSans.ttf"), 11)
        examples = {"es": ("punto", "coma", "nueva línea"), "en": ("period", "comma", "new line")}
        commands = {"es": ("punto", "coma", "borra eso"), "en": ("period", "comma", "scratch that")}
        for lang, table in TEXTS.items():
            # The model as the intro and delete screens name it: its
            # language and engine ("español (Preciso)"), with its own size.
            for dl in LANGS:
                for engine in ENGINES:
                    title = "%s (%s)" % (table["v_model_" + dl], table["v_eng_" + engine])
                    pin = model(dl, engine=engine)
                    for font, limit, key, args in (
                            (body, W - 2 * MARGIN, "v_intro_4", (title, pin["zip_mb"])),
                            (body, W - 2 * MARGIN, "v_del_1", (pin["disk_mb"],)),
                            (bold, W - 2 * MARGIN, "v_del_title", (title,)),
                            (bold, W - 12 - MARGIN, "v_deleted", (title,))):
                        text = table[key].format(*args)
                        self.assertLessEqual(font.getlength(text), limit, (lang, key, text))
            # Where it comes from, with each model's licence.
            for licence in set(LICENSES.values()):
                for font, key in ((body, "v_intro_5"), (small, "v_dl_source")):
                    text = table[key].format(licence)
                    self.assertLessEqual(font.getlength(text), W - 2 * MARGIN, (lang, text))
            for dl in ("es", "en"):
                model_name = table["v_model_" + dl]
                for font, limit, key, args in (
                        (body, W - 2 * MARGIN, "v_help_4", examples[dl]),
                        (body, W - 2 * MARGIN, "v_help_5", (examples[dl][2],)),
                        (body, W - 2 * MARGIN, "e_v_space", ("122",)),
                        (body, W - 2 * MARGIN, "v_ask_1", ("999", "175")),
                        (body, W - 2 * MARGIN, "v_ask_3", ("45",)),
                        (body, W - 2 * MARGIN, "v_none_1", ("999", "175")),
                        # the engine whose model would load where this one cannot
                        (body, W - 2 * MARGIN, "v_none_alt", (table["v_eng_moonshine"],)),
                        (body, W - 2 * MARGIN, "v_none_alt", (table["v_eng_vosk"],)),
                        # the download's progress, with its percentage
                        (body, W - 2 * MARGIN, "v_dl_progress", (model_name, "41", "41")),
                        (small, W - 2 * MARGIN, "v_f_cmds", commands[dl]),
                        (small, W - 2 * MARGIN, "v_f_model_get", ("41",)),
                        (small, W - 2 * MARGIN, "v_f_get", ("41",)),
                        (small, W - 2 * MARGIN, "v_f_get_moonshine", ("41",)),
                        (small, W - 2 * MARGIN, "v_f_get_vosk", ("41",)),
                        (small, W - 2 * MARGIN, "v_f_model_del", ("68",)),
                        (small, W - 2 * MARGIN, "v_i_quiet", ("5",)),
                        (small, W - 2 * MARGIN, "v_i_cap", ("10",)),
                        # (a longer phrase is shortened with fit_text)
                        (small, W - 2 * MARGIN, "v_i_untyped", ("Hola, ¿qué tal?",)),
                        (bold, W - 12 - MARGIN, "v_capped", ("3",)),
                        (bold, W - 12 - MARGIN, "e_v_nopc", ("DESKTOP-PC",)),
                        # the status line: right of the dot, left of the level meter
                        (body, 212, "v_st_loading", ("30",)),
                        (body, 212, "v_st_listening", (model_name,))):
                    text = table[key].format(*args)
                    if key == "v_dl_progress":
                        text += "  100%"
                    self.assertLessEqual(font.getlength(text), limit, (lang, key, text))
            for key in ("v_st_typing", "v_st_finishing", "v_st_paused", "v_st_pausing",
                        "v_st_back"):
                self.assertLessEqual(body.getlength(table[key]), 212, (lang, key))
            # The dictation screen's box, inside its rounded rectangle.
            for key in ("v_ph", "v_ph_loading", "v_ph_keys"):
                self.assertLessEqual(body.getlength(table[key]), W - 36, (lang, key))

    def test_voice_menu_rows_fit(self):
        # Label at x=14 (bold when selected), value right-aligned at W-14,
        # between ‹ › on the rows ←→ change.
        bold = ImageFont.truetype(find_font("DejaVuSans-Bold.ttf"), 13)
        plain = ImageFont.truetype(find_font("DejaVuSans.ttf"), 13)
        for lang, table in TEXTS.items():
            langs = [table["off"], table["v_lang_es"], table["v_lang_en"]]
            rows = [(table["m_voice"], ["‹ %s ›" % v for v in langs]),
                    (table["v_m_lang"], ["‹ %s ›" % v for v in langs]),
                    (table["v_m_engine"], ["‹ %s ›" % table["v_eng_" + e] for e in ENGINES]),
                    (table["v_m_cmds"], ["‹ %s ›" % table[v] for v in ("on", "off")]),
                    (table["v_m_desk"],
                     ["‹ %s ›" % table["v_mem_" + v] for v in ("auto", "ask", "never")]),
                    (table["v_m_extra"], ["‹ %s ›" % table[v] for v in ("on", "off")]),
                    (table["v_m_dictate"], ["Ctrl+Alt+V"]),
                    (table["v_m_download"], [table["v_mb"].format(41)]),
                    (table["v_m_help"], [""])]
            # A model row: "Modelo español (Preciso)", its size or "—".
            for dl in LANGS:
                for engine in ENGINES:
                    label = "%s (%s)" % (table["v_m_model_" + dl], table["v_eng_" + engine])
                    rows.append((label, [table["v_mb"].format(68), "—"]))
            for label, values in rows:
                for value in values:
                    gap = (W - 14 - plain.getlength(value)) - (14 + bold.getlength(label))
                    self.assertGreater(gap, 12, (lang, label, value))

    def test_manual_command_fits(self):
        font = ImageFont.truetype(find_font("DejaVuSansMono.ttf") or find_font("DejaVuSans.ttf"), 13)
        for cmd in ("sudo airkeys-zero-bluetooth enable", "sudo airkeys-zero-bluetooth disable",
                    "sudo airkeys-zero-bluetooth coex-on", "sudo airkeys-zero-bluetooth coex-off",
                    "systemctl cat bluetooth"):
            self.assertLessEqual(font.getlength(cmd), W - 2 * MARGIN)


if __name__ == "__main__":
    unittest.main()
