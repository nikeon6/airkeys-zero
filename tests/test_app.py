"""App logic without the device: no framebuffer, keyboard, IMU or daemon."""

import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# app.py needs fcntl (Linux) and Pillow only for the device side; stand-ins
# let its logic be tested on any machine. They are removed again after the
# import so no other test sees them.
_stubs = []
try:
    import fcntl  # noqa: F401
except ImportError:
    sys.modules["fcntl"] = types.ModuleType("fcntl")
    _stubs.append("fcntl")
try:
    import PIL  # noqa: F401
except ImportError:
    _pil = types.ModuleType("PIL")
    for _name in ("Image", "ImageDraw", "ImageFont"):
        setattr(_pil, _name, types.ModuleType("PIL." + _name))
        sys.modules["PIL." + _name] = getattr(_pil, _name)
        _stubs.append("PIL." + _name)
    sys.modules["PIL"] = _pil
    _stubs.append("PIL")

from airkeys import app, ipc  # noqa: E402

for _name in _stubs:
    del sys.modules[_name]

DOWN, UP, REPEAT = 1, 0, 2


class FakeSock:
    def __init__(self):
        self.sent = []

    def send(self, msg):
        self.sent.append(msg)

    def close(self):
        pass

    def commands(self):
        return [ipc.decode_json(m) for m in self.sent if m[:1] == b"J"]

    def mice(self):
        return [m for m in self.sent if m[:1] == b"M"]

    def keyboards(self):
        return [m[1:] for m in self.sent if m[:1] == b"K"]


class FakePointer:
    def __init__(self, error=None, move=(0, 0)):
        self.error, self.move = error, move
        self.style, self.sensitivity, self.invert_x, self.invert_y = "air", 5, False, False

    def update(self, dt):
        if self.error:
            raise self.error
        return self.move

    def reset(self):
        pass


_TMP_DIRS = []


def tearDownModule():
    for path in _TMP_DIRS:
        shutil.rmtree(path, True)


def make_app(settings=None):
    tmp = tempfile.mkdtemp()
    _TMP_DIRS.append(tmp)
    path = os.path.join(tmp, "settings.json")
    if settings is not None:
        with open(path, "w") as f:
            json.dump(settings, f)
    with mock.patch.object(app, "SETTINGS_FILE", path), \
            mock.patch.object(app, "find_bmi270", return_value=None), \
            mock.patch.object(app, "dark_time", return_value=0), \
            mock.patch.object(app.App, "load_fonts"):
        a = app.App()
    a.daemon = FakeSock()
    a.bt_probe = lambda: "ready"         # never the real /proc or sudo
    a.bt_saved = lambda: False
    a.bt_helper = mock.Mock(side_effect=AssertionError("unexpected sudo"))
    return a


class SettingsTest(unittest.TestCase):
    def test_valid_values_are_kept(self):
        s = app.clean_settings({"layout": "us", "lang": "en", "motion": "tilt",
                                "invert": "xy", "sensitivity": 9, "other": 1})
        self.assertEqual(s, {"layout": "us", "lang": "en", "motion": "tilt",
                             "invert": "xy", "sensitivity": 9})

    def test_bad_values_fall_back_to_defaults(self):
        s = app.clean_settings({"layout": "fr", "lang": "fr", "motion": ["air"],
                                "invert": None, "sensitivity": "5"})
        self.assertEqual(s, app.DEFAULTS)
        for sens in (0, 11, True, 5.0):
            self.assertEqual(app.clean_settings({"sensitivity": sens})["sensitivity"],
                             app.DEFAULTS["sensitivity"])

    def test_file_that_is_not_an_object(self):
        for raw in (None, [], "x", 3):
            self.assertEqual(app.clean_settings(raw), app.DEFAULTS)

    def test_app_starts_and_menu_renders_with_bad_file(self):
        a = make_app({"lang": "fr", "layout": "fr", "sensitivity": "5"})
        self.assertEqual([k for k, _, _ in a.menu_items()][0], "pair")
        a.handle_key(27, DOWN)                       # Sym key with the fallback layout


class DarkTimeTest(unittest.TestCase):
    def config(self, content):
        f = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        f.write(content)
        f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    def test_values(self):
        self.assertEqual(app.dark_time(self.config('{"dark_time": 60}')), 60)
        self.assertEqual(app.dark_time(self.config('{"dark_time": 0}')), 0)
        for bad in ('{"dark_time": -5}', '{"dark_time": "60"}', '{"dark_time": true}',
                    '{"dark_time": 2.5}', '{}', '[]', 'not json'):
            self.assertEqual(app.dark_time(self.config(bad)), app.DARK_TIME, bad)
        self.assertEqual(app.dark_time(os.path.join(tempfile.gettempdir(), "no-such-file")),
                         app.DARK_TIME)


class BacklightTest(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp()
        os.write(fd, b"80\n")
        os.close(fd)
        self.addCleanup(os.unlink, self.path)

    def level(self):
        with open(self.path) as f:
            return int(f.read())

    def test_goes_dark_after_timeout_and_wakes(self):
        bl = app.Backlight(30, self.path, now=0)
        bl.check(29)
        self.assertFalse(bl.dark)
        bl.check(30)
        self.assertTrue(bl.dark)
        self.assertEqual(self.level(), 0)
        self.assertTrue(bl.activity(31))
        self.assertFalse(bl.dark)
        self.assertEqual(self.level(), 80)
        bl.check(60)                                 # timer restarted at 31
        self.assertFalse(bl.dark)

    def test_activity_restarts_timer(self):
        bl = app.Backlight(30, self.path, now=0)
        self.assertFalse(bl.activity(20))
        bl.check(40)
        self.assertFalse(bl.dark)

    def test_zero_means_never(self):
        bl = app.Backlight(0, self.path, now=0)
        bl.check(10 ** 6)
        self.assertFalse(bl.dark)
        self.assertEqual(self.level(), 80)

    def test_unreadable_file_disables(self):
        bl = app.Backlight(30, self.path + ".missing", now=0)
        self.assertFalse(bl.enabled)
        bl.check(100)
        self.assertFalse(os.path.exists(self.path + ".missing"))

    def test_restore_on_exit(self):
        bl = app.Backlight(5, self.path, now=0)
        bl.check(10)
        bl.restore()
        self.assertEqual(self.level(), 80)
        self.assertFalse(bl.dark)

    def test_already_off_is_left_alone(self):
        with open(self.path, "w") as f:
            f.write("0")
        bl = app.Backlight(5, self.path, now=0)
        bl.check(10)
        self.assertFalse(bl.dark)


class AppBacklightTest(unittest.TestCase):
    def test_waking_key_is_still_sent(self):
        a = make_app()
        fd, path = tempfile.mkstemp()
        os.write(fd, b"50")
        os.close(fd)
        self.addCleanup(os.unlink, path)
        a.backlight = app.Backlight(1, path, now=0)
        a.backlight.check(5)
        self.assertTrue(a.backlight.dark)
        a.dirty = False
        a.handle_key(30, DOWN)                       # 'a' wakes the screen...
        self.assertFalse(a.backlight.dark)
        self.assertTrue(a.dirty)
        self.assertEqual(a.daemon.keyboards()[-1][2], 0x04)   # ...and is typed


class PairTest(unittest.TestCase):
    def setUp(self):
        self.a = make_app()
        self.a.status = {"state": "connected", "host": "A"}
        self.a.open_menu(0)
        self.a.handle_key(app.KEY_ENTER, DOWN)       # "Pair a new PC"
        self.assertEqual(self.a.screen, "pair")
        self.assertEqual(self.a.daemon.commands()[-1], {"cmd": "pair", "on": True})

    def status(self, **st):
        self.a.daemon.sent.clear()
        with mock.patch.object(self.a.daemon, "recv", create=True,
                               side_effect=[ipc.status(**st), BlockingIOError()]):
            self.a.read_daemon()

    def test_old_connection_is_not_success(self):
        self.status(state="connected", host="A")     # sent before pairing started
        self.assertEqual(self.a.screen, "pair")

    def test_pairing_then_connected_is_success(self):
        self.status(state="pairing")
        self.assertEqual(self.a.screen, "pair")
        self.status(state="connected", host="B")
        self.assertEqual(self.a.screen, "main")
        self.assertNotIn({"cmd": "pair", "on": False}, self.a.daemon.commands())

    def test_esc_cancels(self):
        self.a.handle_key(app.KEY_ESC, DOWN)
        self.assertEqual(self.a.screen, "menu")
        self.assertEqual(self.a.daemon.commands()[-1], {"cmd": "pair", "on": False})

    def test_grace_without_pairing_state_cancels(self):
        self.status(state="connected", host="A")
        self.a.pair_started -= app.PAIR_GRACE + 0.1
        self.a.tick(0.01)
        self.assertEqual(self.a.screen, "menu")
        self.assertEqual(self.a.daemon.commands()[-1], {"cmd": "pair", "on": False})

    def test_timeout_cancels(self):
        self.status(state="pairing")
        self.a.daemon.sent.clear()
        self.a.pair_started -= app.PAIR_SECONDS
        self.a.tick(0.01)
        self.assertEqual(self.a.screen, "menu")
        self.assertEqual(self.a.daemon.commands(), [{"cmd": "pair", "on": False}])

    def test_pairing_ended_by_daemon_returns_to_menu(self):
        self.status(state="pairing")
        self.status(state="idle")
        self.a.pair_started -= app.PAIR_GRACE + 0.1
        self.a.tick(0.01)
        self.assertEqual(self.a.screen, "menu")

    def test_still_pairing_stays(self):
        self.status(state="pairing")
        self.a.pair_started -= 60
        self.a.daemon.sent.clear()
        self.a.tick(0.01)
        self.assertEqual(self.a.screen, "pair")
        self.assertEqual(self.a.daemon.commands(), [])


class KeyRepeatOnMenuTest(unittest.TestCase):
    def test_repeated_esc_does_not_close_the_menu_it_opened(self):
        a = make_app()
        for code in (app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_ESC):
            a.handle_key(code, DOWN)
        self.assertEqual(a.screen, "menu")
        a.handle_key(app.KEY_ESC, REPEAT)
        self.assertEqual(a.screen, "menu")

    def test_held_enter_cycles_once(self):
        a = make_app()
        a.open_menu(2)                               # "motion"
        with mock.patch.object(app, "save_settings") as save:
            a.handle_key(app.KEY_ENTER, DOWN)
            for _ in range(10):
                a.handle_key(app.KEY_ENTER, REPEAT)
        self.assertEqual(save.call_count, 1)

    def test_repeat_scrolls_the_list(self):
        a = make_app()
        a.open_menu(0)
        a.handle_key(33, DOWN)                       # F = up
        a.handle_key(33, REPEAT)
        a.handle_key(app.KEY_DOWN, REPEAT)
        self.assertEqual(a.menu_index, len(a.menu_items()) - 1)

    def test_disconnect_item_sends_disconnect(self):
        a = make_app()
        keys = [k for k, _, _ in a.menu_items()]
        a.open_menu(keys.index("disconnect"))
        a.daemon.sent.clear()
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(a.daemon.commands(), [{"cmd": "disconnect"}])
        self.assertEqual(a.screen, "main")


class MouseModeTest(unittest.TestCase):
    def setUp(self):
        self.a = make_app()
        self.a.set_mode("mouse")
        self.a.daemon.sent.clear()

    def test_shift_is_not_sent_to_the_pc(self):
        self.a.handle_key(app.KEY_LEFTSHIFT, DOWN)
        self.a.handle_key(app.KEY_SPACE, DOWN)
        self.assertEqual(self.a.daemon.keyboards(), [])
        self.assertEqual(self.a.daemon.mice(), [ipc.mouse(1)])
        self.a.handle_key(app.KEY_LEFTSHIFT, UP)
        self.assertEqual(self.a.daemon.keyboards(), [])

    def test_shift_still_slows_arrows(self):
        self.a.handle_key(app.KEY_RIGHT, DOWN)
        self.a.move_keys[app.KEY_RIGHT] -= 1.0       # held for a second: full speed
        self.a.tick(0.01)
        self.assertEqual(self.a.daemon.mice()[-1], ipc.mouse(0, 18, 0))
        self.a.handle_key(app.KEY_LEFTSHIFT, DOWN)
        self.a.tick(0.01)
        self.assertEqual(self.a.daemon.mice()[-1], ipc.mouse(0, 6, 0))

    def test_space_and_enter_share_left_button(self):
        self.a.handle_key(app.KEY_SPACE, DOWN)       # drag starts
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.a.handle_key(app.KEY_ENTER, UP)         # Space still held: no release
        self.assertEqual(self.a.daemon.mice(), [ipc.mouse(1)])
        self.a.handle_key(app.KEY_SPACE, UP)
        self.assertEqual(self.a.daemon.mice(), [ipc.mouse(1), ipc.mouse(0)])

    def test_other_buttons_combine(self):
        self.a.handle_key(app.KEY_SPACE, DOWN)
        self.a.handle_key(app.KEY_V, DOWN)
        self.a.handle_key(app.KEY_SPACE, UP)
        self.assertEqual(self.a.daemon.mice(), [ipc.mouse(1), ipc.mouse(3), ipc.mouse(2)])

    def test_imu_failures_back_off_and_reopen(self):
        self.a.pointer = FakePointer(error=OSError(16, "busy"))
        self.a.imu = None
        with mock.patch.object(app, "log") as log:
            for _ in range(app.IMU_MAX_FAILS + 5):
                self.a.tick(0.01)
        self.assertIsNone(self.a.pointer)            # screen shows "no IMU"
        self.assertEqual(log.call_count, 2)          # first failure + giving up
        self.assertIsNotNone(self.a.imu_retry)
        fake_imu = mock.Mock()
        with mock.patch.object(app, "find_bmi270", return_value="/iio"), \
                mock.patch.object(app, "Imu", return_value=fake_imu), \
                mock.patch.object(app, "Pointer", return_value=FakePointer()):
            self.a.tick(0.01)                        # too early
            self.assertIsNone(self.a.pointer)
            self.a.imu_retry = 0
            self.a.tick(0.01)
        self.assertIsNotNone(self.a.pointer)
        self.assertIs(self.a.imu, fake_imu)

    def test_motion_counts_as_activity(self):
        self.a.pointer = FakePointer(move=(3, 0))
        self.a.backlight.last_input = 0
        self.a.tick(0.01)
        self.assertGreater(self.a.backlight.last_input, 0)


class TypedLineTest(unittest.TestCase):
    def test_keys_that_send_nothing_are_not_shown(self):
        a = make_app()
        a.handle_key(464, DOWN)                      # KEY_FN
        a.handle_key(464, UP)
        a.handle_key(30, DOWN)                       # a
        self.assertEqual(a.typed, "a")


class DaemonBusyTest(unittest.TestCase):
    def test_eagain_keeps_connection_and_queues(self):
        a = make_app()
        sock = a.daemon
        sock.send = mock.Mock(side_effect=BlockingIOError())
        a.handle_key(30, DOWN)
        self.assertIs(a.daemon, sock)                # not treated as a dead daemon
        self.assertEqual(len(a.outbox), 1)
        sock.send = mock.Mock()
        a.flush_daemon()
        sock.send.assert_called_once_with(ipc.keyboard(bytes([0, 0, 4, 0, 0, 0, 0, 0])))

    def test_real_error_drops_connection(self):
        a = make_app()
        a.daemon.send = mock.Mock(side_effect=BrokenPipeError())
        with mock.patch.object(app, "log"):
            a.handle_key(30, DOWN)
        self.assertIsNone(a.daemon)
        self.assertEqual(a.status, {})


class BluetoothSetupTest(unittest.TestCase):
    def setUp(self):
        self.a = make_app()
        self.a.bt_probe = lambda: self.bt
        self.bt = "needed"
        self.a.refresh_bt()

    def helper(self, *results):
        self.a.bt_helper = mock.Mock(side_effect=list(results))
        return self.a.bt_helper

    def type(self, *codes):
        for code in codes:
            self.a.handle_key(code, DOWN)
            self.a.handle_key(code, UP)

    def test_status_line_and_menu_say_it_is_needed(self):
        self.assertEqual(self.a.conn_line()[0], self.a.t("bt_needed"))
        items = {k: v for k, _, v in self.a.menu_items()}
        self.assertEqual(items["bt"], self.a.t("bt_needed_v"))
        self.assertEqual([k for k, _, _ in self.a.menu_items()][-2:], ["bt", "exit"])

    def test_pair_opens_setup_instead(self):
        self.a.open_menu(0)
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(self.a.screen, "setup")
        self.assertEqual(self.a.setup_action, "enable")
        self.assertNotIn({"cmd": "pair", "on": True}, self.a.daemon.commands())

    def test_not_now(self):
        self.a.open_setup("enable")
        self.a.handle_key(app.KEY_ESC, DOWN)
        self.assertEqual(self.a.screen, "main")

    def test_passwordless_sudo(self):
        helper = self.helper("ok")
        self.a.open_setup("enable")
        self.bt = "ready"
        self.a.handle_key(app.KEY_ENTER, DOWN)
        helper.assert_called_once_with("enable", None)
        self.assertEqual(self.a.bt_state, "ready")
        self.assertEqual(self.a.screen, "menu")          # no PC yet: pair next
        self.assertEqual(self.a.menu_items()[self.a.menu_index][0], "pair")

    def test_password_flow(self):
        helper = self.helper("password", "badpass", "ok")
        self.a.status = {"last_host": "AA:BB"}
        self.a.open_setup("enable")
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(self.a.setup_step, "password")
        # F/Z/X/C are letters here, not arrows; Shift makes capitals; Sym keys
        # are their symbols; Backspace deletes.
        self.type(33, 44)
        self.a.handle_key(app.KEY_LEFTSHIFT, DOWN)
        self.type(45)
        self.a.handle_key(app.KEY_LEFTSHIFT, UP)
        self.type(26, 46, app.KEY_BACKSPACE)
        self.assertEqual(self.a.password, "fzX!")
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(helper.call_args, mock.call("enable", "fzX!"))
        self.assertEqual(self.a.password, "")           # not kept
        self.assertEqual(self.a.setup_msg, "e_badpass")
        self.type(30)
        self.bt = "ready"
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(helper.call_args, mock.call("enable", "a"))
        self.assertEqual(self.a.screen, "main")
        self.assertEqual(self.a.toast, self.a.t("bt_done"))
        self.assertEqual(self.a.password, "")

    def test_empty_password_is_not_sent(self):
        helper = self.helper("password")
        self.a.open_setup("enable")
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(helper.call_count, 1)

    def test_password_keys_never_reach_the_pc(self):
        self.helper("password")
        self.a.open_setup("enable")
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.a.daemon.sent.clear()
        self.type(30, 31, 32)
        self.assertEqual(self.a.daemon.sent, [])

    def test_error_shows_manual_command_then_goes_back(self):
        self.helper("denied")
        self.a.open_menu(0)
        self.a.open_setup("enable", back="menu")
        with mock.patch.object(app, "log"):
            self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual((self.a.setup_step, self.a.setup_msg), ("error", "e_denied"))
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(self.a.screen, "menu")

    def test_undo_from_menu(self):
        self.bt = "ready"
        helper = self.helper("ok")
        keys = [k for k, _, _ in self.a.menu_items()]
        self.a.open_menu(keys.index("bt"))
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual((self.a.screen, self.a.setup_action), ("setup", "disable"))
        self.bt = "needed"
        self.a.handle_key(app.KEY_ENTER, DOWN)
        helper.assert_called_once_with("disable", None)
        self.assertEqual(self.a.screen, "main")
        self.assertEqual(self.a.toast, self.a.t("bt_restored"))

    def test_result_is_checked_against_bluetoothd(self):
        # sudo and the helper said ok, but bluetoothd still loads the plugin
        # (e.g. another drop-in overrides ours): say so, don't claim success.
        self.helper("ok")
        self.a.open_setup("enable")
        with mock.patch.object(app, "log"):
            self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual((self.a.setup_step, self.a.setup_msg), ("error", "e_notapplied"))

    def test_timeout_that_finished_anyway_counts_as_done(self):
        self.helper("timeout")
        self.a.status = {"last_host": "AA:BB"}
        self.a.open_setup("enable")
        self.bt = "ready"
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(self.a.screen, "main")

    def test_timeout_mid_restart_is_not_success(self):
        # "stopped" right after a timeout may be the helper's own restart gap.
        self.helper("timeout")
        self.a.open_setup("enable")
        self.bt = "stopped"
        with mock.patch.object(app, "log"):
            self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual((self.a.setup_step, self.a.setup_msg), ("error", "e_timeout"))

    def test_state_is_reread_after_a_failure(self):
        self.helper("error")
        self.a.open_setup("enable")
        self.bt = "stopped"             # the failed restart left Bluetooth down
        with mock.patch.object(app, "log"):
            self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(self.a.bt_state, "stopped")

    def test_timeout_still_pending(self):
        self.helper("timeout")
        self.a.open_setup("enable")
        with mock.patch.object(app, "log"):
            self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual((self.a.setup_step, self.a.setup_msg), ("error", "e_timeout"))

    def test_expired_password(self):
        self.helper("password", "expired")
        self.a.open_setup("enable")
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.type(30)
        with mock.patch.object(app, "log"):
            self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual((self.a.setup_step, self.a.setup_msg), ("error", "e_expired"))
        self.assertNotEqual(self.a.t("e_expired"), "e_expired")      # has a text

    def test_ctrl_and_alt_do_not_type(self):
        self.helper("password")
        self.a.open_setup("enable")
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.a.handle_key(app.KEY_LEFTCTRL, DOWN)
        self.type(30)
        self.a.handle_key(app.KEY_LEFTCTRL, UP)
        self.type(31)
        self.assertEqual(self.a.password, "s")

    def test_menu_refreshes_the_bluetooth_state(self):
        self.bt = "ready"
        self.a.open_menu(0)
        self.assertEqual(self.a.bt_state, "ready")

    def test_undo_while_bluetooth_is_stopped(self):
        self.bt = "stopped"
        self.a.bt_saved = lambda: True
        keys = [k for k, _, _ in self.a.menu_items()]
        self.a.open_menu(keys.index("bt"))
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual((self.a.screen, self.a.setup_action), ("setup", "disable"))

    def test_enable_while_stopped_says_saved(self):
        self.helper("ok")
        self.a.status = {"last_host": "AA:BB"}
        self.a.open_setup("enable")
        self.bt = "stopped"
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(self.a.toast, self.a.t("bt_saved"))

    def test_overridden(self):
        self.helper("overridden")
        self.a.open_setup("enable")
        with mock.patch.object(app, "log"):
            self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual((self.a.setup_step, self.a.setup_msg), ("error", "e_overridden"))

    def test_host_names_on_one_line(self):
        self.a.status = {"state": "connected", "host": "  Mi\tPC \n"}
        self.assertEqual(self.a.conn_line()[0], self.a.t("connected", "Mi PC"))
        self.a.status = {"state": "connected", "host": "   "}
        self.assertEqual(self.a.conn_line()[0], self.a.t("connected", "PC"))

    def test_daemon_error_codes_are_translated(self):
        self.bt = "ready"
        self.a.refresh_bt()
        self.a.status = {"state": "idle", "error": "hid_busy"}
        self.assertEqual(self.a.conn_line()[0], self.a.t("err_hid_busy"))
        self.a.status = {"state": "idle", "error": "something new"}
        self.assertEqual(self.a.conn_line()[0], "something new")

    def test_undo_while_stopped_says_saved(self):
        self.helper("ok")
        self.a.open_setup("disable")
        self.bt = "stopped"
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(self.a.toast, self.a.t("bt_restored_saved"))

    def test_bluetooth_stopped(self):
        self.bt = "stopped"
        keys = [k for k, _, _ in self.a.menu_items()]
        self.a.open_menu(keys.index("bt"))
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(self.a.screen, "menu")
        self.assertEqual(self.a.toast, self.a.t("no_service"))


if __name__ == "__main__":
    unittest.main()
