"""App logic without the device: no framebuffer, keyboard, IMU or daemon."""

import io
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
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

from airkeys import (__version__, app, desktop, dictation, i18n, ipc, keymap, store,  # noqa: E402
                     updater, voice, voicemodels)

for _name in _stubs:
    del sys.modules[_name]

DOWN, UP, REPEAT = 1, 0, 2
# airkeysd's status "error" while bluetoothd's input plugin keeps the HID
# profile (0.2.0 waits for the Bluetooth setup instead of exiting; daemon.py's
# SETUP_NEEDED, the code 0.1.x apps already translate).
SETUP_ERROR = "hid_busy"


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


class ImmediateTask:
    """updater.Task that runs the job at once (its result is picked up by
    the next tick, as on the device)."""

    def __init__(self, fn):
        self.result, self.done = fn(), True


class NoUpdates:
    """The update backend in tests that are not about updates: any use fails."""

    disabled, first_delay, needs_route = False, 20, True

    def check(self):
        raise AssertionError("unexpected update check")

    def install(self, *args):
        raise AssertionError("unexpected update install")


def make_app(settings=None, hints_file=None, update_state=None, update_file=None, schedule=False,
             chip_file=None, confined=False):
    tmp = tempfile.mkdtemp()
    _TMP_DIRS.append(tmp)
    path = os.path.join(tmp, "settings.json")
    if settings is not None:
        with open(path, "w") as f:
            json.dump(settings, f)
    update_file = update_file or os.path.join(tmp, "update.json")
    if update_state is not None:
        updater.save_state(update_file, update_state)
    env = {k: v for k, v in os.environ.items() if k not in (updater.TEST_ENV, updater.UPDATED_ENV)}
    with mock.patch.object(app, "SETTINGS_FILE", path), \
            mock.patch.object(app, "HINTS_FILE", hints_file or os.path.join(tmp, "hints.json")), \
            mock.patch.object(app, "UPDATE_FILE", update_file), \
            mock.patch.object(app, "CHIP_FILE", chip_file or os.path.join(tmp, "chip.json")), \
            mock.patch.object(app, "VOICE_TUNING_FILE", os.path.join(tmp, "voice-tuning.json")), \
            mock.patch.dict(os.environ, env, clear=True), \
            mock.patch.object(app, "find_bmi270", return_value=None), \
            mock.patch.object(app, "dark_time", return_value=0), \
            mock.patch.object(app.btsetup, "confined", return_value=confined), \
            mock.patch.object(app.App, "load_fonts"):
        a = app.App()
    a.daemon = FakeSock()
    a.bt_probe = lambda: "ready"         # never the real /proc or sudo
    a.bt_saved = lambda: False
    a.bt_helper = mock.Mock(side_effect=AssertionError("unexpected sudo"))
    a.upd = NoUpdates()                  # never the network or sudo
    a.upd_spawn = ImmediateTask
    a.upd_route = lambda: True
    a.chip_spawn = ImmediateTask         # (its helper is bt_helper: any use fails, see above)
    # WiFi/BT coexistence: no chip (no menu row, no info screen); never the
    # real sysfs, /run or systemctl.
    a.coex_view_fn = lambda unit=None: "absent"
    a.coex_unit_fn = mock.Mock(side_effect=AssertionError("unexpected systemctl"))
    a.coex_marked = lambda: False
    a.coex_describe = lambda: "n/a"
    # Voice dictation: pretend models (none installed), no desktop pause,
    # no worker, no /proc (see VoiceBase for the tests about it).
    a.models = voicemodels.FakeModels(sleep=lambda s: None)
    a.desk = desktop.DesktopPause(test="missing")
    a.desk_view = lambda: "missing"
    a.worker_spawn = mock.Mock(side_effect=AssertionError("unexpected voice worker"))
    a.guard = lambda: None
    if not schedule:
        a.upd_next_check = float("inf")     # no automatic check unless a test wants one
    return a


def feed_status(a, **st):
    """The daemon sends a status (read the way the main loop reads it)."""
    with mock.patch.object(a.daemon, "recv", create=True,
                           side_effect=[ipc.status(**st), BlockingIOError()]):
        a.read_daemon()


def device(n, name, state=None):
    """An entry of airkeysd's "devices" (n: its address)."""
    return {"addr": "AA:00:00:00:00:%02X" % n, "name": name, "state": state}


def devices_status(*devices, **kw):
    """What airkeysd 0.3.1 sends with these remembered devices, in this order
    (the connected, or else last, one first)."""
    first = devices[0] if devices else {"addr": None, "name": None, "state": None}
    on = first["state"] == "connected"
    st = {"state": first["state"] or "idle", "host": first["name"] if on else None,
          "addr": first["addr"] if on else None, "last_host": first["name"],
          "system": "linux" if devices else None, "pcs": len(devices), "error": None,
          "adapter": "cardputerzero", "features": [ipc.FEATURE_TYPE, ipc.FEATURE_DEVICES],
          "devices": list(devices), "pair_info": None, "connect_failed": None}
    st.update(kw)
    return st


class SettingsTest(unittest.TestCase):
    def test_valid_values_are_kept(self):
        # Exactly these keys: the PC's system is the daemon's (per PC), never a
        # setting, even if a settings file has one.
        s = app.clean_settings({"layout": "us", "lang": "en", "motion": "tilt",
                                "invert": "xy", "sensitivity": 9, "other": 1, "updates": "off",
                                "system": "linux", "pcs": {"AA:AA:AA:AA:AA:AA": {"system": "linux"}},
                                "offered": {"version": "9.9.9"}, "last_ok": 5})
        self.assertEqual(s, {"layout": "us", "lang": "en", "motion": "tilt",
                             "invert": "xy", "sensitivity": 9, "updates": "off",
                             "voice": "off", "voice_engine": "moonshine", "voice_cmds": "on",
                             "voice_mem": "auto", "voice_extra": "on"})

    def test_bad_values_fall_back_to_defaults(self):
        s = app.clean_settings({"layout": "fr", "lang": "fr", "motion": ["air"],
                                "invert": None, "sensitivity": "5", "updates": "never"})
        self.assertEqual(s, app.DEFAULTS)
        self.assertEqual(app.DEFAULTS["updates"], "auto")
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
        self.a = make_app({"lang": "en"})            # (a settings file: no keyboard question)
        self.a.status = {"state": "connected", "host": "A"}
        self.a.open_menu()
        self.a.handle_key(app.KEY_ENTER, DOWN)       # "Pair a new PC": which system?
        self.assertEqual(self.a.screen, "pair_os")
        self.assertEqual(self.a.daemon.commands(), [])
        self.a.handle_key(app.KEY_ENTER, DOWN)       # Windows (preselected)
        self.assertEqual(self.a.screen, "pair")
        self.assertEqual(self.a.daemon.commands()[-1],
                         {"cmd": "pair", "on": True, "system": "windows"})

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
        self.assertEqual(self.a.toast, "Connected to B")
        self.assertNotIn({"cmd": "pair", "on": False}, self.a.daemon.commands())

    def test_esc_cancels(self):
        self.a.handle_key(app.KEY_ESC, DOWN)
        self.assertEqual((self.a.screen, self.a.toast), ("menu", ""))    # they know why
        self.assertEqual(self.a.daemon.commands()[-1], {"cmd": "pair", "on": False})

    def test_grace_without_pairing_state_cancels(self):
        self.status(state="connected", host="A")
        self.a.pair_started -= app.PAIR_GRACE + 0.1
        self.a.tick(0.01)
        self.assertEqual((self.a.screen, self.a.toast), ("menu", self.a.t("pair_stopped")))
        self.assertEqual(self.a.daemon.commands()[-1], {"cmd": "pair", "on": False})

    def test_timeout_cancels(self):
        self.status(state="pairing")
        self.a.daemon.sent.clear()
        self.a.pair_started -= app.PAIR_SECONDS
        self.a.tick(0.01)
        self.assertEqual((self.a.screen, self.a.toast), ("menu", self.a.t("pair_time")))
        self.assertEqual(self.a.daemon.commands(), [{"cmd": "pair", "on": False}])

    def test_pairing_ended_by_daemon_returns_to_menu(self):
        self.status(state="pairing")
        self.status(state="idle")
        self.a.pair_started -= app.PAIR_GRACE + 0.1
        self.a.tick(0.01)
        self.assertEqual((self.a.screen, self.a.toast), ("menu", self.a.t("pair_stopped")))

    def test_a_window_that_ends_says_why(self):
        # It used to close in silence, whatever had happened.
        a = self.a
        for ago, change, text in (
                # airkeysd's own timer came a moment before the app's
                (app.PAIR_SECONDS - 1, {}, "pair_time"),
                (60, {"error": app.BT_STUCK}, "err_bt_stuck"),
                (60, {"error": "hid_listen"}, "err_hid_listen"),
                (60, {"adapter": None}, "no_service"),      # bluetoothd went away
                (60, None, "no_daemon")):                   # airkeysd itself
            a.daemon = a.daemon or FakeSock()
            a.bt_probe = lambda: "ready"
            a.refresh_bt()
            a.start_pair()
            self.status(state="pairing", adapter="cardputerzero")
            if change is None:
                a.drop_daemon()
            else:
                a.bt_probe = lambda: "stopped" if "adapter" in change else "ready"
                self.status(**dict({"state": "idle", "adapter": "cardputerzero"}, **change))
            a.pair_started -= ago
            a.tick(0.01)
            self.assertEqual((a.screen, a.toast), ("menu", a.t(text)), (ago, change))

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
        a.open_menu("motion")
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

    def test_enter_on_the_connected_device_sends_disconnect(self):
        a = make_app()
        a.status = {"state": "connected", "host": "PC", "last_host": "PC"}
        a.open_menu("devices")                       # (the Devices page, on its first row)
        a.daemon.sent.clear()
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(a.daemon.commands(), [{"cmd": "disconnect"}])
        self.assertEqual(a.screen, "main")


class EscHoldOnMenuTest(unittest.TestCase):
    """On the menu, a tap of Esc closes it (on release); holding Esc shows a
    toast after ESC_HINT_DELAY s and exits AirKeys at ESC_HOLD_EXIT s, like the
    launcher's Esc hold for other apps."""

    def setUp(self):
        self.a = make_app()
        self.clock = self.a.clock = FakeClock()
        self.a.open_menu(0)

    def hold(self, seconds, repeat=True):
        """Time passes with Esc down, as in the main loop: ticks of 10 ms, and
        the keyboard's autorepeat (if any) every 50 ms."""
        for i in range(int(round(seconds / app.TICK))):
            self.clock.now += app.TICK
            if repeat and i % 5 == 4:
                self.a.handle_key(app.KEY_ESC, REPEAT)
            self.a.tick(app.TICK)

    def test_tap_closes_the_menu_on_release(self):
        a = self.a
        a.handle_key(app.KEY_ESC, DOWN)
        self.assertEqual(a.screen, "menu")           # not yet: it may be a hold
        self.hold(0.2)
        a.handle_key(app.KEY_ESC, UP)
        self.assertEqual((a.screen, a.toast, a.running), ("main", "", True))

    def test_hold_shows_the_toast_then_exits(self):
        a = self.a
        a.handle_key(app.KEY_ESC, DOWN)
        self.hold(app.ESC_HINT_DELAY - 0.1)
        self.assertEqual(a.toast, "")
        self.hold(0.2)
        self.assertEqual(a.toast, a.t("esc_hold"))
        self.hold(app.ESC_HOLD_EXIT - app.ESC_HINT_DELAY - 0.2)
        self.assertTrue(a.running)
        self.hold(0.1)
        self.assertFalse(a.running)

    def test_exit_on_time_whatever_the_clock_reads(self):
        # 300 ticks of 10 ms add up to a hair under 3 s for most start
        # values of the monotonic clock (the device's uptime): the exit must
        # still come at the 300th tick, not one later or never.
        for base in (0.0, 50.0, 200.0, 1500.0, 108000.0, 12345.678, 1e6):
            self.a = make_app()
            self.clock = self.a.clock = FakeClock()
            self.clock.now = base
            with mock.patch.object(app.time, "monotonic", self.clock), \
                    mock.patch.object(app, "log"):
                self.a.open_menu(0)
                self.a.handle_key(app.KEY_ESC, DOWN)
                self.hold(app.ESC_HINT_DELAY)
                self.assertEqual(self.a.toast, self.a.t("esc_hold"), base)
                self.hold(app.ESC_HOLD_EXIT - app.ESC_HINT_DELAY - app.TICK)
                self.assertTrue(self.a.running, base)
                self.hold(app.TICK)
                self.assertFalse(self.a.running, base)

    def test_hold_works_without_autorepeat(self):
        a = self.a
        a.handle_key(app.KEY_ESC, DOWN)
        self.hold(app.ESC_HOLD_EXIT + 0.05, repeat=False)
        self.assertFalse(a.running)

    def test_letting_go_after_the_toast_stays_on_the_menu(self):
        a = self.a
        a.handle_key(app.KEY_ESC, DOWN)
        self.hold(1.5)
        self.assertEqual(a.toast, a.t("esc_hold"))
        a.handle_key(app.KEY_ESC, UP)
        self.assertEqual((a.screen, a.toast, a.running), ("menu", "", True))
        self.hold(5, repeat=False)                   # Esc is up: nothing more happens
        self.assertTrue(a.running)

    def test_the_esc_that_opened_the_menu_does_not_count(self):
        a = make_app()
        a.clock = clock = FakeClock()
        for code in (app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_ESC):
            a.handle_key(code, DOWN)
        self.assertEqual(a.screen, "menu")
        for _ in range(500):                         # 5 s, Ctrl+Alt+Esc still down
            clock.now += app.TICK
            a.handle_key(app.KEY_ESC, REPEAT)
            a.tick(app.TICK)
        for code in (app.KEY_ESC, app.KEY_LEFTALT, app.KEY_LEFTCTRL):
            a.handle_key(code, UP)
        self.assertEqual((a.screen, a.toast, a.running), ("menu", "", True))

    def test_the_esc_that_lit_the_screen_does_not_count(self):
        a = self.a
        fd, path = tempfile.mkstemp()
        os.write(fd, b"50")
        os.close(fd)
        self.addCleanup(os.unlink, path)
        a.backlight = app.Backlight(1, path, now=0)
        a.backlight.check(5)
        self.assertTrue(a.backlight.dark)
        a.handle_key(app.KEY_ESC, DOWN)              # only wakes the screen
        self.assertFalse(a.backlight.dark)
        self.hold(app.ESC_HOLD_EXIT + 1)
        a.handle_key(app.KEY_ESC, UP)
        self.assertEqual((a.screen, a.toast, a.running), ("menu", "", True))

    def test_leaving_the_menu_while_held_cancels(self):
        a = self.a
        a.handle_key(app.KEY_ESC, DOWN)
        self.hold(1)
        self.assertEqual(a.toast, a.t("esc_hold"))
        a.screen = "update"                          # e.g. something took over the screen
        self.hold(3)
        self.assertEqual((a.toast, a.running), ("", True))
        a.screen = "menu"
        a.handle_key(app.KEY_ESC, UP)                # its release no longer counts
        self.assertEqual((a.screen, a.running), ("menu", True))

    def test_the_loop_runs_at_tick_rate_while_held(self):
        a = self.a
        self.assertNotEqual(a.loop_timeout(), app.TICK)
        a.handle_key(app.KEY_ESC, DOWN)
        self.assertEqual(a.loop_timeout(), app.TICK)
        a.handle_key(app.KEY_ESC, UP)
        self.assertNotEqual(a.loop_timeout(), app.TICK)

    def test_backspace_still_closes_on_press(self):
        a = self.a
        a.handle_key(app.KEY_BACKSPACE, DOWN)
        self.assertEqual(a.screen, "main")

    # Typing rollover: a key that goes down before a tapped Esc comes up never
    # goes to a row. On the main menu it goes to the PC, as when the menu
    # closed on Esc's press (before 0.2.1); on a page, Esc goes back to the
    # main menu and the key is dropped.
    def rollover(self, row, code):
        a = self.a
        a.open_menu(row)
        a.daemon.sent.clear()
        a.handle_key(app.KEY_ESC, DOWN)
        self.hold(0.03, repeat=False)
        a.handle_key(code, DOWN)
        a.handle_key(app.KEY_ESC, UP)
        a.handle_key(code, UP)
        return a

    def test_rollover_enter_on_the_main_menu_goes_to_the_pc(self):
        a = self.rollover("exit", app.KEY_ENTER)
        self.assertEqual((a.screen, a.running), ("main", True))
        self.assertEqual(a.daemon.commands(), [])
        self.assertIn(0x28, [r[2] for r in a.daemon.keyboards()])      # Enter reached the PC

    def test_rollover_enter_on_forget_is_dropped(self):
        feed_status(self.a, **devices_status(device(1, "PC")))
        a = self.rollover("forget:" + device(1, "PC")["addr"], app.KEY_ENTER)
        self.assertEqual(a.daemon.commands(), [])
        self.assertEqual((a.screen, a.menu_key), ("menu", "dev:" + device(1, "PC")["addr"]))
        self.assertEqual(a.daemon.keyboards(), [])

    def test_rollover_letter_does_not_change_the_layout(self):
        before = dict(self.a.settings)
        a = self.rollover("layout", 46)              # C: Right on the menu
        self.assertEqual((a.screen, a.menu_key, a.settings), ("menu", "keyboard", before))
        self.assertEqual(a.daemon.keyboards(), [])

    def test_rollover_shift_reaches_the_pc(self):
        a = self.a
        a.handle_key(app.KEY_ESC, DOWN)
        a.handle_key(app.KEY_LEFTSHIFT, DOWN)        # before Esc comes up, and kept down
        a.handle_key(app.KEY_ESC, UP)
        a.handle_key(35, DOWN)                       # h: 'H' on the PC
        self.assertEqual(a.daemon.keyboards()[-1][:3], bytes([0x02, 0, 0x0b]))

    def test_another_key_after_the_toast_cancels_the_exit(self):
        a = self.a
        a.handle_key(app.KEY_ESC, DOWN)
        self.hold(1)
        a.handle_key(app.KEY_DOWN, DOWN)             # working the menu: no exit
        self.assertEqual((a.screen, a.toast, a.menu_index), ("menu", "", 1))
        self.hold(3)
        self.assertTrue(a.running)

    # Every page of the menu, the voice dictation page too: the same Esc.
    PAGES = (("bt", "connection"), ("motion", "mouse"), ("layout", "keyboard"),
             ("updates", "general"), ("engine", "voice"))

    def open_page(self, row):
        a = self.a = make_app()
        self.clock = a.clock = FakeClock()
        if row == "engine":
            a.open_voice_menu(row)
        else:
            a.open_menu(row)
        return a

    def test_on_a_page_a_tap_goes_back_on_release(self):
        for row, group in self.PAGES:
            a = self.open_page(row)
            screen = a.screen
            a.handle_key(app.KEY_ESC, DOWN)
            self.assertEqual(a.screen, screen, row)  # not yet: it may be a hold
            self.hold(0.2)
            a.handle_key(app.KEY_ESC, UP)
            self.assertEqual((a.screen, a.menu_key, a.toast, a.running),
                             ("menu", group, "", True), row)

    def test_on_a_page_a_hold_exits(self):
        for row, group in self.PAGES:
            a = self.open_page(row)
            a.handle_key(app.KEY_ESC, DOWN)
            self.hold(app.ESC_HINT_DELAY + 0.1)
            self.assertEqual(a.toast, a.t("esc_hold"), row)
            self.hold(app.ESC_HOLD_EXIT - app.ESC_HINT_DELAY - 0.2)
            self.assertTrue(a.running, row)
            with mock.patch.object(app, "log"):
                self.hold(0.2)
            self.assertFalse(a.running, row)
            # Let go after the toast: still on the page, on the same row.
            a = self.open_page(row)
            screen = a.screen
            a.handle_key(app.KEY_ESC, DOWN)
            self.hold(1)
            a.handle_key(app.KEY_ESC, UP)
            self.assertEqual((a.screen, a.toast, a.running), (screen, "", True), row)
            key = a.vmenu_key if screen == "voice_menu" else a.menu_key
            self.assertEqual(key, row)

    def test_on_a_page_the_rollover_key_is_dropped(self):
        for row, group in self.PAGES:
            for code in (app.KEY_ENTER, app.KEY_RIGHT, 46, 35):         # 46: C (→), 35: h
                a = self.open_page(row)
                before = dict(a.settings)
                a.daemon.sent.clear()
                with mock.patch.object(app, "save_settings") as save:
                    a.handle_key(app.KEY_ESC, DOWN)
                    self.hold(0.03, repeat=False)
                    a.handle_key(code, DOWN)
                    a.handle_key(app.KEY_ESC, UP)
                    a.handle_key(code, UP)
                save.assert_not_called()
                self.assertEqual((a.screen, a.menu_key, a.running), ("menu", group, True),
                                 (row, code))
                self.assertEqual((a.daemon.commands(), a.daemon.keyboards()), ([], []),
                                 (row, code))
                self.assertEqual(a.settings, before, (row, code))

    def test_the_esc_back_from_a_voice_screen_does_not_count(self):
        a = self.open_page("engine")
        a.vmenu_key = "help"
        a.handle_key(app.KEY_ENTER, DOWN)
        a.handle_key(app.KEY_ENTER, UP)
        self.assertEqual(a.screen, "voice_help")
        a.handle_key(app.KEY_ESC, DOWN)              # back to the voice page at once
        self.assertEqual((a.screen, a.vmenu_key), ("voice_menu", "help"))
        self.hold(app.ESC_HOLD_EXIT + 0.5)           # still held there: no exit
        a.handle_key(app.KEY_ESC, UP)                # nor a tap
        self.assertEqual((a.screen, a.toast, a.running), ("voice_menu", "", True))

    def test_a_menu_opened_again_starts_with_no_esc_pending(self):
        a = self.a
        a.handle_key(app.KEY_ESC, DOWN)              # one read burst: no tick in between
        a.handle_key(app.KEY_BACKSPACE, DOWN)        # main
        a.handle_key(app.KEY_ESC, UP)
        a.handle_key(app.KEY_BACKSPACE, UP)
        for code in (app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_ESC):
            a.handle_key(code, DOWN)                 # the menu again, Esc held
        self.hold(app.ESC_HOLD_EXIT + 0.5)
        self.assertEqual((a.screen, a.running), ("menu", True))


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


class FakeClock:
    """App.clock for tests where time passes. It starts at the real time, so
    times the app takes elsewhere with time.monotonic() still compare."""

    def __init__(self):
        self.now = time.monotonic()

    def __call__(self):
        return self.now


class MouseButtonReleaseTest(unittest.TestCase):
    """On the device (0.1.1), while a button key was held for a drag the
    keyboard sometimes reported it up for 60-300 ms, and the PC dropped what
    was being dragged. After a hold, the release now waits RELEASE_DELAY and a
    new press meanwhile cancels it; a click is released at once."""

    AFTER = app.RELEASE_DELAY + 0.05                # the delayed release is out

    def setUp(self):
        self.a = make_app()
        self.clock = self.a.clock = FakeClock()
        self.a.set_mode("mouse")
        self.a.daemon.sent.clear()

    def key(self, code, value):
        self.a.handle_key(code, value)

    def wait(self, seconds):
        """Time passes as in the main loop in mouse mode: a tick every 10 ms."""
        for _ in range(int(round(seconds / app.TICK))):
            self.clock.now += app.TICK
            self.a.tick(app.TICK)

    def end_drag(self, code=app.KEY_SPACE):
        """A button held long enough to be a drag, then let go: its release waits."""
        self.key(code, DOWN)
        self.wait(0.5)
        self.key(code, UP)
        self.assertEqual(list(self.a.release_due), [app.MOUSE_BUTTONS[code]])
        self.a.daemon.sent.clear()

    def test_bounce_while_dragging_is_not_sent(self):
        for code in (app.KEY_SPACE, app.KEY_ENTER, app.KEY_V, app.KEY_B):
            with self.subTest(code=code):
                self.setUp()
                bit = app.MOUSE_BUTTONS[code]
                self.key(code, DOWN)
                self.wait(1.0)                      # dragging
                self.key(code, UP)                  # the keyboard's short gap
                self.wait(0.1)
                self.key(code, DOWN)
                self.wait(1.0)
                self.assertEqual(self.a.daemon.mice(), [ipc.mouse(bit)])   # no release at all
                self.key(code, UP)                  # the drag really ends
                self.wait(self.AFTER)
                self.assertEqual(self.a.daemon.mice(), [ipc.mouse(bit), ipc.mouse(0)])

    def test_gaps_seen_on_the_device_are_not_sent(self):
        # (hold before the gap, gap) from the Bluetooth captures of drags on
        # the device; the 197 ms one came with the pointer moving fast all
        # along, so it was the keyboard, not the user letting go.
        for hold, gap in ((3.4, 0.10), (1.5, 0.06), (4.8, 0.197), (1.1, 0.274), (4.9, 0.289)):
            with self.subTest(gap=gap):
                self.setUp()
                self.key(app.KEY_SPACE, DOWN)
                self.wait(hold)
                self.key(app.KEY_SPACE, UP)
                self.wait(gap)
                self.key(app.KEY_SPACE, DOWN)
                self.wait(1.0)
                self.assertEqual(self.a.daemon.mice(), [ipc.mouse(1)])

    def test_motion_during_the_gap_keeps_dragging(self):
        self.a.pointer = FakePointer(move=(2, 0))
        self.key(app.KEY_SPACE, DOWN)
        self.wait(1.0)
        self.key(app.KEY_SPACE, UP)
        self.wait(0.1)
        self.key(app.KEY_SPACE, DOWN)
        self.wait(0.1)
        mice = self.a.daemon.mice()
        self.assertGreater(len(mice), 100)
        self.assertEqual({m[1] for m in mice}, {1})  # every report: button still down

    def test_drag_end_is_sent_once_after_the_delay(self):
        self.key(app.KEY_SPACE, DOWN)
        self.wait(0.5)
        self.key(app.KEY_SPACE, UP)
        self.wait(app.RELEASE_DELAY - 0.01)
        self.assertEqual(self.a.daemon.mice(), [ipc.mouse(1)])
        self.wait(0.02)
        self.assertEqual(self.a.daemon.mice(), [ipc.mouse(1), ipc.mouse(0)])
        self.wait(0.5)
        self.assertEqual(self.a.daemon.mice(), [ipc.mouse(1), ipc.mouse(0)])   # once
        self.assertEqual(self.a.release_due, {})

    def test_click_is_released_at_once(self):
        self.key(app.KEY_SPACE, DOWN)
        self.wait(0.1)
        self.key(app.KEY_SPACE, UP)
        self.assertEqual(self.a.daemon.mice(), [ipc.mouse(1), ipc.mouse(0)])
        self.wait(0.3)
        self.assertEqual(self.a.daemon.mice(), [ipc.mouse(1), ipc.mouse(0)])

    def test_double_click_is_two_clicks(self):
        for _ in range(2):
            self.key(app.KEY_SPACE, DOWN)
            self.wait(0.08)
            self.key(app.KEY_SPACE, UP)
            self.wait(0.08)                         # well inside RELEASE_DELAY
        self.wait(0.3)
        self.assertEqual(self.a.daemon.mice(), [ipc.mouse(1), ipc.mouse(0)] * 2)

    def test_space_and_enter_share_the_left_button(self):
        self.key(app.KEY_SPACE, DOWN)
        self.wait(0.5)
        self.key(app.KEY_ENTER, DOWN)
        self.key(app.KEY_SPACE, UP)                 # Enter still holds it
        self.wait(0.5)
        self.assertEqual(self.a.daemon.mice(), [ipc.mouse(1)])
        self.key(app.KEY_ENTER, UP)
        self.wait(0.1)
        self.key(app.KEY_SPACE, DOWN)               # the other key, inside the delay
        self.wait(0.5)
        self.assertEqual(self.a.daemon.mice(), [ipc.mouse(1)])
        self.key(app.KEY_SPACE, UP)
        self.wait(self.AFTER)
        self.assertEqual(self.a.daemon.mice(), [ipc.mouse(1), ipc.mouse(0)])

    def test_each_button_has_its_own_release(self):
        self.key(app.KEY_SPACE, DOWN)               # left: a drag
        self.wait(0.5)
        self.key(app.KEY_V, DOWN)                   # right: a click meanwhile
        self.wait(0.05)
        self.key(app.KEY_V, UP)                     # released at once
        self.key(app.KEY_SPACE, UP)                 # left waits
        self.assertEqual(self.a.daemon.mice(), [ipc.mouse(1), ipc.mouse(3), ipc.mouse(1)])
        self.key(app.KEY_B, DOWN)                   # middle while left's release waits
        self.assertEqual(self.a.daemon.mice()[-1], ipc.mouse(5))
        self.wait(self.AFTER)
        self.assertEqual(self.a.daemon.mice()[-1], ipc.mouse(4))   # left up, middle held
        self.key(app.KEY_B, UP)                     # held long enough: a drag too
        self.assertEqual(self.a.daemon.mice()[-1], ipc.mouse(4))
        self.wait(self.AFTER)
        self.assertEqual(self.a.daemon.mice()[-1], ipc.mouse(0))
        self.wait(self.AFTER)
        self.assertEqual(self.a.daemon.mice(), [ipc.mouse(b) for b in (1, 3, 1, 5, 4, 0)])

    def test_wheel_keeps_the_waiting_button(self):
        self.end_drag()
        self.key(app.KEY_E, DOWN)
        self.assertEqual(self.a.daemon.mice(), [ipc.mouse(1, wheel=1)])

    def test_leaving_mouse_mode_or_main_releases_at_once(self):
        ways = {
            "esc": [app.KEY_ESC],
            "ctrl+alt+m": [app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_M],
            "menu": [app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_ESC],
            "exit": [app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_Q],
        }
        for name, keys in ways.items():
            with self.subTest(name):
                self.setUp()
                self.end_drag()
                for code in keys:
                    self.key(code, DOWN)
                if name == "exit":
                    self.assertFalse(self.a.running)
                    self.a.release_to_pc()          # what run() does on its way out
                self.assertEqual(self.a.daemon.mice(), [ipc.mouse(0)])
                self.assertEqual(self.a.release_due, {})
                self.wait(self.AFTER)
                self.assertEqual(self.a.daemon.mice(), [ipc.mouse(0)])   # not twice

    def test_local_screens_release_at_once(self):
        for screen in ("setup", "pair_os", "update"):
            with self.subTest(screen):
                self.setUp()
                self.end_drag()
                if screen == "setup":
                    self.a.open_setup("enable")
                elif screen == "pair_os":
                    self.a.open_pair_os()
                else:
                    self.a.upd_offer = {"version": "9.9.9", "url": "x"}
                    self.a.open_update()
                self.assertEqual(self.a.daemon.mice(), [ipc.mouse(0)])
                self.wait(self.AFTER)
                self.assertEqual(self.a.daemon.mice(), [ipc.mouse(0)])

    def test_lost_daemon_drops_the_waiting_release(self):
        # airkeysd releases everything itself when the app's connection goes:
        # the waiting release must not reach the next connection.
        self.end_drag()
        self.a.drop_daemon()
        self.assertEqual((self.a.release_due, self.a.buttons), ({}, 0))
        self.a.daemon = sock = FakeSock()           # connected again
        self.wait(self.AFTER)
        self.assertEqual(sock.mice(), [])

    def test_main_loop_ticks_while_a_release_waits(self):
        # The release goes out from tick(): the main loop must not sleep its
        # idle 0.25 s while one waits, whatever the mode.
        self.end_drag()
        self.a.mode = "keyboard"                    # as if left without release_to_pc
        self.assertEqual(self.a.loop_timeout(), app.TICK)
        self.wait(self.AFTER)
        self.assertEqual(self.a.daemon.mice(), [ipc.mouse(0)])
        self.assertGreater(self.a.loop_timeout(), app.TICK)     # idle again

    def test_held_button_across_a_reconnect_is_unchanged(self):
        self.key(app.KEY_SPACE, DOWN)
        with mock.patch.object(app, "log"):
            self.a.daemon.send = mock.Mock(side_effect=BrokenPipeError())
            self.key(app.KEY_V, DOWN)               # the daemon went away
        self.assertIsNone(self.a.daemon)
        self.assertEqual(self.a.buttons, 1 | 2)     # still held: as before 0.2.0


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
        self.a.status["error"] = SETUP_ERROR

    def helper(self, *results):
        self.a.bt_helper = mock.Mock(side_effect=list(results))
        return self.a.bt_helper

    def type(self, *codes):
        for code in codes:
            self.a.handle_key(code, DOWN)
            self.a.handle_key(code, UP)

    def test_status_line_and_menu_say_it_is_needed(self):
        self.assertEqual(self.a.conn_line()[0], self.a.t("bt_needed"))
        items = {k: v for k, _, v in self.a.page_items("connection")}
        self.assertEqual(items["bt"], self.a.t("bt_needed_v"))
        # Last on the Devices page here (no built-in WiFi chip: no
        # coexistence row); "exit" stays last on the main menu.
        self.assertEqual([k for k, _, _ in self.a.page_items("connection")][-1], "bt")
        self.assertEqual([k for k, _, _ in self.a.page_items(None)][-1], "exit")
        # The main menu says it too (its bottom line), without opening the page.
        self.assertEqual(self.a.menu_footer(FakeDraw(), "connection"),
                         (self.a.t("bt_needed"), app.YELLOW))

    def test_setup_needed_without_the_service(self):
        # airkeysd 0.1.x exits (and systemd restarts it) while bluetoothd
        # keeps its input plugin: the status line names the cause.
        self.a.drop_daemon()
        self.assertEqual(self.a.conn_line(), (self.a.t("bt_needed"), app.RED))
        self.bt = "ready"
        self.a.refresh_bt()
        self.assertEqual(self.a.conn_line(), (self.a.t("no_daemon"), app.RED))

    def test_daemon_waiting_for_the_setup(self):
        # airkeysd 0.2.0 stays up until the setup is done and says so in its
        # status: the app probes bluetoothd again whenever that changes.
        self.bt = "ready"
        self.a.refresh_bt()
        self.a.status = {}
        probes = []
        self.a.bt_probe = lambda: probes.append(self.bt) or self.bt
        self.bt = "needed"                          # e.g. bluetoothd restarted with the plugin
        feed_status(self.a, state="idle", error=SETUP_ERROR)
        self.assertEqual(probes, ["needed"])
        self.assertEqual(self.a.conn_line(), (self.a.t("bt_needed"), app.RED))
        items = {k: v for k, _, v in self.a.page_items("connection")}
        self.assertEqual(items["bt"], self.a.t("bt_needed_v"))
        feed_status(self.a, state="idle", error=SETUP_ERROR)
        self.assertEqual(len(probes), 1)            # no change: no new probe
        self.bt = "ready"                           # set up: airkeysd registered again
        feed_status(self.a, state="idle", error=None)
        self.assertEqual(probes, ["needed", "ready"])
        self.assertEqual(self.a.conn_line()[0], self.a.t("idle_new"))

    def test_bluetoothd_gone_while_the_daemon_waits(self):
        # airkeysd keeps running when bluetoothd crashes or is stopped, and
        # reports no adapter (and no error code) until it is back: the app
        # probes bluetoothd again and says Bluetooth is stopped, not "press
        # any key" (a key press could not reach the PC).
        self.bt = "ready"
        self.a.refresh_bt()
        probes = []
        self.a.bt_probe = lambda: probes.append(self.bt) or self.bt
        feed_status(self.a, state="idle", last_host="PC", adapter="AirKeys Zero")
        feed_status(self.a, state="idle", last_host="PC", adapter="Cardputer")   # pairing's alias
        self.assertEqual(probes, ["ready"])         # found an adapter; a new name is no news
        self.assertEqual(self.a.conn_line()[0], self.a.t("idle_known"))
        self.bt = "stopped"
        feed_status(self.a, state="idle", last_host="PC", adapter=None)
        self.assertEqual(probes, ["ready", "stopped"])
        self.assertEqual(self.a.conn_line(), (self.a.t("no_service"), app.RED))
        feed_status(self.a, state="connected", host="PC", adapter=None)   # its link outlives it
        self.assertEqual(self.a.conn_line()[0], self.a.t("connected", "PC"))
        self.bt = "ready"                           # back, and airkeysd set up again
        feed_status(self.a, state="idle", last_host="PC", adapter="AirKeys Zero")
        self.assertEqual(probes, ["ready", "stopped", "ready"])
        self.assertEqual(self.a.conn_line()[0], self.a.t("idle_known"))

    def test_pairing_while_bluetoothd_is_gone(self):
        self.bt = "stopped"
        feed_status(self.a, state="idle", adapter=None)
        self.a.open_menu(0)
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual((self.a.screen, self.a.toast), ("menu", self.a.t("no_service")))
        self.assertNotIn({"cmd": "pair", "on": True}, self.a.daemon.commands())

    def test_a_hidden_bluetoothd_never_blocks(self):
        # A /proc that hides other users' processes makes the probe say
        # "stopped": airkeysd's adapter says otherwise, and AirKeys works.
        self.bt = "stopped"
        feed_status(self.a, state="idle", last_host="PC", adapter="AirKeys Zero")
        self.assertEqual(self.a.conn_line()[0], self.a.t("idle_known"))
        self.a.open_menu(0)
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(self.a.screen, "pair_os")

    def test_a_hidden_bluetoothd_and_the_connection_row(self):
        # The bottom line of the main menu's Devices row says what the main
        # screen says: Bluetooth is stopped only when airkeysd has no adapter
        # either (bt_down). It said so from the probe alone, under a green
        # "Connected to MI-PC".
        a, d = self.a, FakeDraw()
        a.f_small = None                             # (no fonts: FakeDraw measures)
        self.bt = "stopped"
        a.refresh_bt()

        def row():
            return a.menu_footer(d, "connection")

        feed_status(a, state="connected", host="MI-PC", adapter="AirKeys Zero")
        self.assertEqual(a.conn_line(), (a.t("connected", "MI-PC"), app.GREEN))
        self.assertEqual(row(), a.conn_line())
        feed_status(a, state="connecting", last_host="MI-PC", adapter="AirKeys Zero")
        self.assertEqual(row(), (a.t("connecting", "MI-PC"), app.YELLOW))
        feed_status(a, state="idle", last_host="MI-PC", adapter="AirKeys Zero")
        self.assertEqual(row(), (a.t("g_conn_hint"), app.MUTED))
        # Both say so: stopped, as the main screen says too.
        feed_status(a, state="idle", last_host="MI-PC", adapter=None)
        self.assertEqual(a.conn_line(), (a.t("no_service"), app.RED))
        self.assertEqual(row(), (a.t("no_service"), app.YELLOW))
        # And with airkeysd gone (no status at all).
        a.drop_daemon()
        self.assertEqual(row(), (a.t("no_service"), app.YELLOW))
        # airkeysd alone gone (bluetoothd runs): the main screen says so too.
        self.bt = "ready"
        a.refresh_bt()
        self.assertEqual(a.conn_line(), (a.t("no_daemon"), app.RED))
        self.assertEqual(row(), (a.t("no_daemon"), app.YELLOW))

    def test_same_code_as_the_daemon(self):
        # daemon.py needs dbus and GLib, so its constant is read from the source.
        path = os.path.join(os.path.dirname(app.__file__), "daemon.py")
        with open(path, encoding="utf-8") as f:
            source = f.read()
        self.assertIn('\nSETUP_NEEDED = "%s"' % app.HID_BUSY, source)
        self.assertEqual(SETUP_ERROR, app.HID_BUSY)
        self.assertIn('\nCONTROLLER_STUCK = "%s"' % app.BT_STUCK, source)
        self.assertIn('\nRADIO_OFF = "%s"' % app.BT_OFF, source)
        # Every code it can report has a text in both languages.
        codes = re.findall(
            r'\n(?:SETUP_NEEDED|CHANNELS_FAILED|CONTROLLER_STUCK|RADIO_OFF) = "(\w+)"', source)
        self.assertEqual(len(codes), 4)
        for code in codes:
            for lang in i18n.TEXTS:
                self.assertIn("err_" + code, i18n.TEXTS[lang], (lang, code))

    def test_no_setup_needed_with_airkeysd_first(self):
        # The normal case: bluetoothd has its input plugin, but airkeysd's
        # channels are older. Nothing about a setup, at start or in the menu.
        a = self.a
        a.bt_saved = lambda: False
        a.status = {}                               # airkeysd is there, its status not yet
        a.start_screen()
        self.assertEqual(a.screen, "main")
        self.assertNotEqual(a.conn_line()[0], a.t("bt_needed"))
        feed_status(a, state="idle", error=None, adapter="cardputer")
        a.first_status()
        self.assertEqual((a.screen, a.menu_key), ("menu", "pair"))
        self.assertNotIn("bt", [k for k, _, _ in a.page_items("connection")])
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(a.screen, "pair_os")
        a.bt_saved = lambda: True                   # done once, or another setting: can be undone
        self.assertIn("bt", [k for k, _, _ in a.page_items("connection")])

    def test_the_first_status_opens_it_where_it_is_needed(self):
        self.a.status = {}
        self.a.start_screen()
        self.assertEqual(self.a.screen, "main")
        feed_status(self.a, state="idle", error=SETUP_ERROR, adapter="cardputer")
        self.a.first_status()
        self.assertEqual((self.a.screen, self.a.setup_action), ("setup", "enable"))

    def test_nobody_there_at_start(self):
        # airkeysd does not run: the setup starts it too.
        self.a.drop_daemon()
        self.a.start_screen()
        self.assertEqual((self.a.screen, self.a.setup_action), ("setup", "enable"))

    def test_waiting_daemon_and_ready_bluetooth(self):
        # Right after the setup bluetoothd is ready a moment before airkeysd
        # has registered again: its own text, never a raw code.
        self.bt = "ready"
        self.a.refresh_bt()
        feed_status(self.a, state="idle", error=SETUP_ERROR)
        text, colour = self.a.conn_line()
        self.assertEqual(text, self.a.t("err_" + SETUP_ERROR))
        self.assertNotEqual(text, SETUP_ERROR)
        self.assertEqual(colour, app.RED)

    def test_no_red_error_while_bluetooth_restarts_after_the_setup(self):
        # Restarting bluetoothd restarts airkeysd too (PartOf=): for a moment
        # the service is gone, then it reports hid_busy until it has set
        # itself up again. Only an error that outlasts BT_SETTLE is shown.
        clock = self.a.clock = FakeClock()
        self.helper("ok")
        self.a.status = {"last_host": "AA:BB"}
        self.a.open_setup("enable")
        self.bt = "ready"
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual((self.a.screen, self.a.toast), ("main", self.a.t("bt_done")))
        self.a.drop_daemon()                        # airkeysd restarting
        self.assertEqual(self.a.conn_line(), (self.a.t("bt_starting"), app.YELLOW))
        self.assertEqual(self.a.menu_footer(FakeDraw(), "connection"),      # (the menu too)
                         (self.a.t("bt_starting"), app.YELLOW))
        self.a.daemon = FakeSock()
        feed_status(self.a, state="idle", last_host="PC", error=SETUP_ERROR)
        self.assertEqual(self.a.conn_line(), (self.a.t("bt_starting"), app.YELLOW))
        feed_status(self.a, state="idle", last_host="PC", error=None)     # no adapter yet
        self.assertEqual(self.a.conn_line(), (self.a.t("bt_starting"), app.YELLOW))
        feed_status(self.a, state="idle", last_host="PC", error=None, adapter="cardputer")
        self.assertEqual(self.a.conn_line()[0], self.a.t("idle_known"))     # set up again
        feed_status(self.a, state="idle", last_host="PC", error=SETUP_ERROR)
        clock.now += app.BT_SETTLE
        self.a.dirty = False
        self.a.tick(0.01)
        self.assertTrue(self.a.dirty)               # redrawn when the window ends
        self.assertEqual(self.a.conn_line(), (self.a.t("err_hid_busy"), app.RED))
        self.a.drop_daemon()
        self.assertEqual(self.a.conn_line(), (self.a.t("no_daemon"), app.RED))

    def test_no_settling_when_nothing_restarts(self):
        # Saved while Bluetooth is stopped, or normal Bluetooth restored.
        for action, after in (("enable", "stopped"), ("disable", "needed")):
            with self.subTest(action):
                self.helper("ok")
                self.a.status = {"last_host": "AA:BB"}
                self.a.open_setup(action)
                self.bt = after
                self.a.handle_key(app.KEY_ENTER, DOWN)
                self.assertFalse(self.a.bt_settling())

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
        self.a.open_menu("bt")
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
        self.a.open_menu("bt")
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

    def test_the_service_does_not_start(self):
        # Never "Bluetooth ready for AirKeys" then: the helper knows better.
        self.helper("service")
        self.a.open_setup("enable")
        self.bt = "ready"
        with mock.patch.object(app, "log"):
            self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual((self.a.screen, self.a.setup_step, self.a.setup_msg, self.a.toast),
                         ("setup", "error", "e_service", ""))

    def test_undo_while_stopped_says_saved(self):
        self.helper("ok")
        self.a.open_setup("disable")
        self.bt = "stopped"
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(self.a.toast, self.a.t("bt_restored_saved"))

    def test_bluetooth_stopped(self):
        self.bt = "stopped"
        self.a.open_menu("bt")
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(self.a.screen, "menu")
        self.assertEqual(self.a.toast, self.a.t("no_service"))


class SandboxTest(unittest.TestCase):
    """AirKeys in a sandbox (Gh0st OS): /proc shows no bluetoothd, so the
    probe says "stopped", and sudo can never work (btsetup.confined). airkeysd
    says what is true, and the app shows the one command to type in a
    terminal. Nothing here may run sudo: make_app's bt_helper fails."""

    BUSY = {"state": "idle", "error": SETUP_ERROR, "adapter": "cardputer"}
    READY = {"state": "idle", "error": None, "adapter": "cardputer"}

    def setUp(self):
        self.a = a = make_app({"lang": "en"}, confined=True)
        a.clock = self.clock = FakeClock()
        a.bt_probe = lambda: "stopped"
        self.saved = False
        a.bt_saved = lambda: self.saved
        a.f_title = a.f_big = a.f_text = a.f_bold = a.f_small = a.f_mono = None   # RecordingDraw
        a.hints_shown.add("pc_system")

    def press(self, *codes):
        for code in codes:
            self.a.handle_key(code, DOWN)
            self.a.handle_key(code, UP)

    def drawn(self):
        d = RecordingDraw()
        self.a.render_setup(d)
        return d.texts

    def row(self, key="bt"):
        return {k: v for k, _, v in self.a.page_items("connection")}[key]

    def test_airkeysd_decides_where_proc_shows_nothing(self):
        a = self.a
        a.refresh_bt()
        for status, state in (({}, "stopped"),
                              ({"state": "idle", "error": None, "adapter": None}, "stopped"),
                              # (bluetoothd stopped before the setup: its last error stays)
                              ({"state": "idle", "error": SETUP_ERROR, "adapter": None}, "stopped"),
                              (self.BUSY, "needed"), (self.READY, "ready"),
                              (dict(self.READY, error="hid_listen"), "ready"),
                              (dict(self.READY, error=app.BT_OFF), "ready"),
                              (dict(self.READY, error=app.BT_STUCK), "ready")):
            a.status = status
            self.assertEqual(a.bt_state, state, status)
        # The plugin is off: /proc is never overruled. It is there: normally
        # it is not in the way of airkeysd, which says when it is.
        for probe, states in (("ready", ("ready", "ready", "ready", "ready")),
                              ("needed", ("ready", "needed", "ready", "ready"))):
            a.bt_probe = lambda probe=probe: probe
            a.refresh_bt()
            for status, state in zip(({}, self.BUSY, self.READY, dict(self.READY, adapter=None)), states):
                a.status = status
                self.assertEqual(a.bt_state, state, status)
        a.drop_daemon()                                 # nobody there to say so
        self.assertEqual(a.bt_state, "needed")

    def test_the_menu_row_says_the_truth(self):
        a = self.a
        feed_status(a, **self.READY)                # nothing to set up, nothing to undo
        self.assertNotIn("bt", [k for k, _, _ in a.page_items("connection")])
        self.saved = True
        a.open_menu("bt")
        self.assertEqual(self.row(), a.t("bt_ready_v"))         # it said "BT stopped"
        feed_status(a, **dict(self.READY, error=app.BT_OFF))
        self.assertEqual(self.row(), a.t("bt_ready_v"))         # off, but set up
        feed_status(a, **self.BUSY)
        self.assertEqual(self.row(), a.t("bt_needed_v"))
        self.assertEqual(a.conn_line(), (a.t("bt_needed"), app.RED))
        a.drop_daemon()
        self.assertEqual(self.row(), a.t("bt_needed_v"))
        self.assertEqual(a.conn_line(), (a.t("no_daemon"), app.RED))

    def test_the_first_status_opens_the_setup(self):
        # start_screen runs before airkeysd has said anything.
        a = self.a
        for coex in ("absent", "on"):
            a.coex_view_fn = lambda unit=None: coex
            a.screen = "main"
            a.status = {}
            a.start_screen()
            self.assertEqual(a.screen, "main" if coex == "absent" else "coex_info")
            feed_status(a, **self.BUSY)
            a.first_status()
            self.assertEqual((a.screen, a.setup_action, a.setup_step), ("setup", "enable", "manual"))
            self.assertEqual(self.drawn(), [
                "Bluetooth setup", "To work as your PC's keyboard, AirKeys",
                "reserves the classic Bluetooth keyboard", "channels. Only once: open Terminal and type",
                "sudo airkeys-zero-bluetooth enable", "Then come back: AirKeys goes on by itself.",
                "Terminal asks for your password · Esc not now"])
        self.assertNotIn("coex_info", a.hints_shown)            # (that one is still to be read)

    def test_the_first_status_with_the_setup_done(self):
        a = self.a
        a.start_screen()
        feed_status(a, **self.READY)
        a.first_status()
        self.assertEqual((a.screen, a.menu_key), ("menu", "pair"))      # as on the stock image

    def test_it_goes_on_by_itself_when_airkeysd_is_ready(self):
        a = self.a
        feed_status(a, **self.BUSY)
        a.open_setup("enable")
        self.press(app.KEY_ENTER, app.KEY_SPACE)        # nothing to press: no sudo, no password
        a.tick(0.01)
        self.assertEqual((a.screen, a.setup_step), ("setup", "manual"))
        # The command writes its file, then Bluetooth and airkeysd restart.
        self.saved = True
        a.tick(0.01)
        self.assertEqual(a.screen, "setup")
        a.drop_daemon()
        a.tick(0.01)
        self.assertEqual((a.screen, self.drawn()[0]), ("setup", a.t("no_daemon")))
        a.daemon = FakeSock()
        feed_status(a, state="idle", error=None, adapter=None)          # started, not ready yet
        a.tick(0.01)
        self.assertEqual(a.screen, "setup")
        feed_status(a, **self.READY)
        a.tick(0.01)
        self.assertEqual((a.screen, a.menu_key, a.toast), ("menu", "pair", a.t("bt_done")))
        self.press(app.KEY_ENTER)
        self.assertEqual(a.screen, "pair_os")

    def test_it_goes_on_to_the_main_screen_with_a_pc(self):
        a = self.a
        a.open_setup("enable")
        feed_status(a, **dict(self.READY, last_host="PC"))
        a.tick(0.01)
        self.assertEqual((a.screen, a.toast), ("main", a.t("bt_done")))

    def test_never_ready_with_another_error(self):
        # Set up, but something else is wrong: its own text, not "ready". On
        # a new Gh0st OS Bluetooth is off.
        for error, key in (("hid_listen", "err_hid_listen"), (app.BT_OFF, "err_bt_off")):
            a = self.a
            a.open_setup("enable")
            feed_status(a, **dict(self.READY, error=error, last_host="PC"))
            a.tick(0.01)
            self.assertEqual((a.screen, a.toast, a.conn_line()[0]), ("main", "", a.t(key)))
        a.open_setup("enable")
        feed_status(a, **dict(self.READY, error=app.BT_OFF))
        a.tick(0.01)                                    # no PC yet: the menu says it
        self.assertEqual((a.screen, a.menu_key, a.toast), ("menu", "pair", ""))
        self.assertEqual(a.menu_footer(FakeDraw(), "pair"), (a.t("err_bt_off"), app.YELLOW))

    def test_the_coexistence_info_comes_in_between(self):
        a = self.a
        a.coex_view_fn = lambda unit=None: "on"
        a.open_setup("enable")
        feed_status(a, **self.READY)
        a.tick(0.01)
        self.assertEqual(a.screen, "coex_info")
        self.press(app.KEY_ESC)
        a.tick(0.01)
        self.assertEqual((a.screen, a.menu_key, a.toast), ("menu", "pair", a.t("bt_done")))

    def test_esc_is_not_now(self):
        a = self.a
        a.open_setup("enable")
        self.press(app.KEY_ESC)
        a.tick(0.01)
        self.assertEqual(a.screen, "main")

    def test_without_the_service(self):
        # "Pair" opened the pairing screen, which closed after 3 s.
        a = self.a
        a.drop_daemon()
        for row in ("pair", "connection", "bt"):
            for saved, title in ((False, "setup_title"), (True, "no_daemon")):
                self.saved = saved
                a.open_menu(row)
                self.press(app.KEY_ENTER)
                if row == "connection":
                    self.assertEqual(a.menu_items()[0], ("devices", a.t("no_daemon"), ""))
                    self.press(app.KEY_ENTER)
                self.assertEqual((a.screen, a.setup_action, a.setup_step),
                                 ("setup", "enable", "manual"), row)
                texts = self.drawn()
                self.assertEqual(texts[0], a.t(title))
                self.assertIn("sudo airkeys-zero-bluetooth enable", texts)
                self.press(app.KEY_ESC)
                self.assertEqual(a.screen, "menu")

    def test_undo(self):
        a = self.a
        self.saved = True
        feed_status(a, **self.READY)
        a.open_menu("bt")
        self.press(app.KEY_ENTER)
        self.assertEqual((a.setup_action, a.setup_step), ("disable", "manual"))
        self.assertIn("sudo airkeys-zero-bluetooth disable", self.drawn())
        a.tick(0.01)
        self.assertEqual(a.screen, "setup")
        self.saved = False                              # the file is gone
        a.tick(0.01)
        self.assertEqual((a.screen, a.toast), ("main", a.t("bt_restored")))

    def test_coexistence(self):
        # The command, and Esc is back to its row. "Pending" too, with its
        # service not running: there is no off marker whose end could be seen.
        a = self.a
        feed_status(a, **self.READY)
        a.coex_unit_fn = lambda: "inactive"
        for view, action in (("on", "coex-off"), ("off", "coex-on"), ("pending", "coex-on")):
            a.coex_view_fn = lambda unit=None: view
            a.open_menu("coex")
            self.press(app.KEY_ENTER)
            self.assertEqual((a.setup_action, a.setup_step), (action, "manual"), view)
            texts = self.drawn()
            self.assertIn("sudo airkeys-zero-bluetooth " + action, texts)
            self.assertNotIn(a.t("man_back"), texts)    # (nothing goes on by itself here)
            a.tick(0.01)
            self.assertEqual(a.screen, "setup", view)
            self.press(app.KEY_ESC)
            self.assertEqual((a.screen, a.menu_key), ("menu", "coex"), view)
        self.assertNotIn("coex_info", a.hints_shown)

    def test_a_stuck_chip(self):
        # No silent sudo tries, no offer that cannot work: what always helps.
        a = self.a
        a.chip_spawn = mock.Mock(side_effect=AssertionError("unexpected restart"))
        feed_status(a, **STUCK)
        a.tick(0.01)
        self.assertEqual(a.conn_line(), (a.t("err_bt_stuck"), app.RED))
        self.assertEqual(a.chip_hint(), a.t("e_not_uart"))
        self.assertFalse(a.chip_offer())
        self.assertIsNone(a.menu_rows()["chip"])

    def test_updates_come_from_the_store(self):
        a = self.a
        a.upd = ScriptedUpdates(checks=[{"result": "available", "offer": OFFER}])
        a.open_menu("version")
        self.press(app.KEY_ENTER)
        a.tick(0.01)
        self.assertIsNone(a.upd_offer)                  # no Update now, no badge
        self.assertEqual(a.upd_store, OFFER["version"])
        self.assertEqual(a.toast, a.t("upd_store_only", OFFER["version"]))
        self.assertIsNone(a.menu_rows()["update"])
        self.assertIsNotNone(a.menu_rows()["store"])
        # An offer kept from before it ran in a sandbox is not shown either.
        b = make_app({"lang": "en"}, update_state=dict(updater.load_state(""), offered=OFFER),
                     confined=True)
        self.assertIsNone(b.upd_offer)

    def test_no_desktop_pause(self):
        keys = [k for k, _, _ in self.a.voice_menu_items()]
        self.assertFalse({"mem", "extra"} & set(keys), keys)
        self.assertIn("mem", [k for k, _, _ in make_app().voice_menu_items()])
        with mock.patch.object(app.btsetup, "confined", return_value=True), \
                mock.patch.object(app, "find_bmi270", return_value=None), \
                mock.patch.object(app.App, "load_fonts"), \
                mock.patch.object(app.desktop, "view", side_effect=AssertionError("status ran")):
            self.assertEqual(app.App().desk_view(), "unsupported")


class ServiceGoneTest(unittest.TestCase):
    """airkeysd cannot be reached on the stock image: AirKeys says which
    service it is, and opens nothing that cannot work."""

    def setUp(self):
        self.a = a = make_app({"lang": "en"})
        a.clock = self.clock = FakeClock()
        a.hints_shown.add("pc_system")
        a.drop_daemon()

    def pair(self):
        self.a.open_menu("pair")
        self.a.handle_key(app.KEY_ENTER, DOWN)
        return self.a.screen, self.a.toast

    def test_pair_says_it(self):
        # It opened the pairing screen, which closed 3 s later.
        self.assertEqual(self.pair(), ("menu", "AirKeys' service is not running"))
        self.assertEqual(self.a.conn_line(), ("AirKeys' service is not running", app.RED))

    def test_bluetooth_itself_stopped(self):
        # airkeysd stops with it: the same words as before.
        self.a.bt_probe = lambda: "stopped"
        self.assertEqual(self.pair(), ("menu", "Bluetooth service stopped"))
        self.assertEqual(self.a.conn_line()[0], "Bluetooth service stopped")

    def test_just_after_the_setup_it_only_restarts(self):
        self.a.bt_settle_until = self.clock() + app.BT_SETTLE
        self.assertEqual(self.pair(), ("pair_os", ""))


class RadioOffTest(unittest.TestCase):
    """Bluetooth turned off in the system's Settings (or never turned on, as on
    a new Gh0st OS): airkeysd reports "bt_off", also into a sandbox whose /proc
    shows no bluetoothd (the app's own probe says "stopped" there)."""

    OFF = {"state": "idle", "host": None, "last_host": None, "system": None, "pcs": 0,
           "error": "bt_off", "adapter": "cardputer"}

    def setUp(self):
        self.a = make_app({"lang": "en"})
        self.a.hints_shown.add("pc_system")

    def off(self, **kw):
        feed_status(self.a, **dict(self.OFF, **kw))

    def test_texts(self):
        self.assertEqual(self.a.t("err_bt_off"), "Bluetooth is off: turn it on in Settings")
        self.assertEqual(i18n.tr("es", "err_bt_off"), "Bluetooth apagado: ve a Settings")

    def test_every_screen_says_it(self):
        a = self.a
        for probe in ("ready", "stopped"):              # outside and inside the sandbox
            a.bt_probe = lambda: probe
            a.refresh_bt()
            self.off()
            said = a.t("err_bt_off")
            self.assertEqual(a.conn_line(), (said, app.RED))
            for key in ("pair", "connection"):
                self.assertEqual(a.menu_footer(FakeDraw(), key), (said, app.YELLOW))
            self.assertEqual(a.device_rows(), [("devices", said, "")])
            self.off(last_host="PC", let_go=True)       # not "press any key", nor what Enter does
            self.assertEqual(a.conn_line(), (said, app.RED))
            self.assertFalse(a.let_go())

    def test_turning_it_on_clears_it(self):
        self.off()
        self.off(error=None)
        self.assertEqual(self.a.conn_line(), (self.a.t("idle_new"), app.MUTED))
        self.assertNotEqual(self.a.menu_footer(FakeDraw(), "pair")[0], self.a.t("err_bt_off"))
        self.a.open_menu("pair")
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(self.a.screen, "pair_os")

    def test_pair_does_not_open(self):
        self.off()
        self.a.open_menu("pair")
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual((self.a.screen, self.a.toast), ("menu", self.a.t("err_bt_off")))
        self.assertNotIn("pair", [c["cmd"] for c in self.a.daemon.commands()])

    def test_turned_off_while_pairing_closes_it_with_the_reason(self):
        self.off(error=None)
        self.a.start_pair()
        self.off(state="pairing", error=None)
        self.a.tick(0.01)
        self.assertEqual(self.a.screen, "pair")
        self.off()
        self.a.tick(0.01)                               # at once, not after PAIR_GRACE
        self.assertEqual((self.a.screen, self.a.toast), ("menu", self.a.t("err_bt_off")))

    def test_the_setup_comes_first(self):
        self.a.bt_probe = lambda: "needed"
        self.off(error=SETUP_ERROR)     # (which of the two, airkeysd decides)
        for key, text in (("connection", "bt_needed"), ("pair", "menu_hint_root")):
            self.assertEqual(self.a.menu_footer(FakeDraw(), key)[0], self.a.t(text))
        self.assertEqual(self.a.conn_line()[0], self.a.t("bt_needed"))
        self.a.open_menu("pair")
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual((self.a.screen, self.a.setup_action), ("setup", "enable"))

    def test_the_chip_is_left_alone(self):
        # (make_app's helper fails the test if anything runs sudo.)
        self.off(last_host="PC")
        for _ in range(3):
            self.a.tick(0.01)
        self.assertFalse(self.a.chip_stuck() or self.a.chip_offer() or self.a.chip_menu_row())
        self.assertIsNone(self.a.chip_hint())


class StoppedTest(unittest.TestCase):
    """Gh0st OS stops an app while another one is in front (SIGSTOP)."""

    def lit(self, gap, environ):
        """Is the screen lit after the main loop stood still `gap` s?"""
        fd, path = tempfile.mkstemp()
        os.write(fd, b"80")
        os.close(fd)
        self.addCleanup(os.unlink, path)
        a = make_app()
        a.backlight = app.Backlight(30, path, now=0)
        with mock.patch.dict(os.environ):
            os.environ.pop(app.SHELL_FD_ENV, None)
            os.environ.update(environ)
            a.loop_gap(gap, 60)
        a.backlight.check(60)
        return not a.backlight.dark

    def test_the_screen_stays_lit_when_it_comes_back(self):
        shell = {app.SHELL_FD_ENV: "9"}
        self.assertTrue(self.lit(60, shell))            # a minute in the Terminal
        self.assertFalse(self.lit(0.25, shell))         # an ordinary turn of the loop
        # Nothing stops an app elsewhere: a slow turn (sudo, the SD card) does
        # not keep a screen lit that is due to go dark.
        self.assertFalse(self.lit(60, {}))


@unittest.skipUnless(sys.platform.startswith("linux"), "needs SOCK_SEQPACKET")
class ShellAwakeTest(unittest.TestCase):
    """Gh0st OS's shell link: one message, and only where that shell is."""

    def test_sent_once_and_the_link_stays_open(self):
        shell, mine = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(shell.close)
        self.addCleanup(mine.close)
        self.assertTrue(app.shell_awake({app.SHELL_FD_ENV: str(mine.fileno())}))
        self.assertEqual(shell.recv(512), b"awake\t1")
        shell.setblocking(False)
        with self.assertRaises(BlockingIOError):        # neither more, nor closed (b"")
            shell.recv(512)

    def test_not_there(self):
        self.assertFalse(app.shell_awake({}))
        for bad in ("", "x", "-1", "99999"):
            self.assertFalse(app.shell_awake({app.SHELL_FD_ENV: bad}), bad)
        with open(os.devnull) as f:                     # not a socket
            self.assertFalse(app.shell_awake({app.SHELL_FD_ENV: str(f.fileno())}))


# ----------------------------------------- Bluetooth chip not responding (0.2.1)
STUCK = {"state": "idle", "host": None, "last_host": "PC", "system": "windows", "pcs": 1,
         "error": "bt_stuck", "adapter": "cardputer"}


class FakeWall:
    """App.wall_clock for the hourly limit of automatic chip restarts."""

    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


class PendingTask:
    """A background job that has not finished yet."""

    done, result = False, None


class ChipAutoTest(unittest.TestCase):
    """airkeysd says the Bluetooth chip stopped answering (its probe missed
    twice). The app first restarts it by itself, in the background, through
    "sudo -n" only, at most twice per rolling hour; it asks the user only
    when that cannot be done."""

    def setUp(self):
        self.a = make_app({"lang": "en"})
        # (No "Linux PC?" notice: a toast hides the chip offer, which then
        # does not count as shown.)
        self.a.hints_shown.add("pc_system")
        self.a.clock = self.clock = FakeClock()
        self.a.wall_clock = self.wall = FakeWall()
        self.bt = "ready"
        self.a.bt_probe = lambda: self.bt
        self.a.refresh_bt()
        self.logs = []
        patcher = mock.patch.object(app, "log", lambda *a: self.logs.append(" ".join(map(str, a))))
        patcher.start()
        self.addCleanup(patcher.stop)

    def helper(self, *results):
        self.a.bt_helper = mock.Mock(side_effect=list(results))
        return self.a.bt_helper

    def press(self, code):
        self.a.handle_key(code, DOWN)
        self.a.handle_key(code, UP)

    def stuck(self, **kw):
        feed_status(self.a, **dict(STUCK, **kw))

    def auto(self, result):
        """The chip is stuck; the next tick starts the automatic restart
        (which ImmediateTask runs at once), the one after picks up `result`."""
        helper = self.helper(result)
        self.stuck()
        self.a.tick(0.01)
        helper.assert_called_once_with("reset-controller", None)    # sudo -n: never a password
        self.assertIsNotNone(self.a.chip_job)
        self.a.tick(0.01)
        self.assertIsNone(self.a.chip_job)
        return helper

    def saved(self):
        with open(self.a.chip_file) as f:
            return json.load(f)

    def test_restarts_it_by_itself(self):
        self.helper("ok")
        self.stuck()
        self.a.chip_spawn = lambda fn: PendingTask()        # still running
        self.a.tick(0.01)
        # While it runs: a yellow status line (also the menu's footer), no
        # Enter offer, and typing goes on as usual (no PC gets it anyway).
        self.assertEqual(self.a.conn_line(), (self.a.t("chip_working"), app.YELLOW))
        self.assertEqual(self.a.t("chip_working"), "Restarting the Bluetooth chip…")
        self.assertIsNone(self.a.chip_hint())
        self.assertNotIn("chip", [k for k, _, _ in self.a.menu_items()])
        self.assertEqual(self.a.menu_footer(None, "pair"), (self.a.t("chip_working"), app.YELLOW))
        self.a.daemon.sent.clear()
        self.press(app.KEY_ENTER)
        self.press(30)
        self.assertEqual(len(self.a.daemon.keyboards()), 4)
        self.assertEqual(self.a.screen, "main")
        for _ in range(3):
            self.a.tick(0.01)                               # one at a time
        self.assertEqual(self.saved(), {"auto_restarts": [self.wall.now]})
        # It ends: "Bluetooth chip restarted", and no red error while the
        # chip and airkeysd come back.
        self.a.chip_job = ImmediateTask(lambda: "ok")
        self.a.tick(0.01)
        self.assertIsNone(self.a.chip_job)
        self.assertEqual(self.a.toast, self.a.t("chip_done"))
        self.assertEqual(self.a.t("chip_done"), "Bluetooth chip restarted")
        self.stuck(error=None, adapter=None)                # its adapter away and back
        self.assertEqual(self.a.conn_line(), (self.a.t("bt_starting"), app.YELLOW))
        self.stuck(error=None)
        self.assertEqual(self.a.conn_line()[0], self.a.t("idle_known"))
        started = [line for line in self.logs if "trying to restart it automatically" in line]
        self.assertEqual(len(started), 1)
        self.assertIn("(attempt 1 of 2 this hour)", started[0])
        self.assertTrue(any("automatic restart started at" in line and ": ok (" in line
                            for line in self.logs))

    def test_spanish(self):
        self.a.settings["lang"] = "es"
        self.assertEqual(self.a.t("chip_working"), "Reiniciando el chip Bluetooth…")
        self.assertEqual(self.a.t("chip_done"), "Chip Bluetooth reiniciado")

    def test_at_most_twice_an_hour(self):
        self.auto("ok")
        self.clock.now += app.BT_SETTLE
        self.wall.now += 600
        self.auto("ok")
        self.clock.now += app.BT_SETTLE
        self.wall.now += 600
        # A third freeze within the hour: the user is asked instead.
        self.helper()
        self.stuck()
        self.a.tick(0.01)
        self.a.bt_helper.assert_not_called()
        self.assertTrue(self.a.chip_offer())
        self.assertEqual(self.a.conn_line(), (self.a.t("err_bt_stuck"), app.RED))
        self.assertEqual(self.a.chip_hint(), self.a.t("chip_hint"))
        self.assertEqual(len(self.saved()["auto_restarts"]), 2)
        # An hour after the first one, one is allowed again.
        self.wall.now += app.CHIP_AUTO_WINDOW - 1200
        self.auto("ok")
        self.assertEqual(len(self.saved()["auto_restarts"]), 2)     # the old one dropped

    def test_the_limit_holds_across_app_restarts(self):
        self.auto("ok")
        self.clock.now += app.BT_SETTLE
        self.wall.now += 60
        self.auto("ok")
        b = make_app({"lang": "en"}, chip_file=self.a.chip_file)
        b.clock, b.wall_clock = self.clock, self.wall
        b.bt_probe = lambda: "ready"
        b.refresh_bt()
        feed_status(b, **STUCK)
        b.tick(0.01)                                        # make_app's helper fails if run
        self.assertTrue(b.chip_offer())

    def test_restart_times_file(self):
        path = self.a.chip_file
        for content in ("", "[]", "{}", '{"auto_restarts": 5}', "nonsense",
                        '{"auto_restarts": [true, "1", null]}'):
            with open(path, "w") as f:
                f.write(content)
            self.assertEqual(app.load_chip_restarts(path), [], content)
        with open(path, "w") as f:
            f.write('{"auto_restarts": [1, 2.5, "x", %s]}' % ", ".join(["3"] * 20))
        self.assertEqual(app.load_chip_restarts(path), [3.0] * 10)
        now = 10_000.0
        # Further off than an hour either way (another clock): dropped. A
        # little ahead (the clock went back a bit): counted.
        times = [now - 3700, now - 3500, now - 10, now + 100, now + 4000, float("nan")]
        self.assertEqual(app.recent_restarts(times, now), [now - 3500, now - 10, now + 100])

    def test_password_needed_asks_without_the_password_screen(self):
        self.auto("password")
        self.assertEqual((self.a.screen, self.a.setup_step), ("main", "ask"))
        self.assertTrue(self.a.chip_need_pw)
        self.assertEqual(self.a.conn_line(), (self.a.t("err_bt_stuck"), app.RED))
        self.assertEqual(self.a.chip_hint(), self.a.t("chip_hint"))
        self.assertIn("chip", [k for k, _, _ in self.a.menu_items()])
        # No second automatic try (sudo would want it again); Enter asks.
        self.a.tick(0.01)
        self.clock.now += app.CHIP_OFFER_PAUSE              # (see ChipOfferPauseTest)
        helper = self.helper("password", "ok")
        self.press(app.KEY_ENTER)
        self.assertEqual((self.a.screen, self.a.setup_step), ("setup", "password"))
        self.press(30)
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(helper.call_args_list, [mock.call("reset-controller", None),
                                                 mock.call("reset-controller", "a")])
        self.assertEqual((self.a.screen, self.a.toast), ("main", self.a.t("chip_done")))

    def test_a_failure_asks_and_a_second_says_restart_the_cardputer(self):
        self.auto("error")
        self.assertEqual(self.a.chip_fails, 1)
        self.assertTrue(self.a.chip_offer())
        self.assertTrue(any(": error (" in line for line in self.logs))
        self.a.tick(0.01)                                   # no automatic retry
        self.clock.now += app.CHIP_OFFER_PAUSE
        self.helper("timeout")
        self.press(app.KEY_ENTER)
        self.assertEqual((self.a.screen, self.a.setup_step, self.a.setup_msg),
                         ("setup", "error", "e_chip_timeout"))
        self.assertEqual(self.a.chip_fails, 2)
        self.press(app.KEY_ESC)
        # Back on the main screen: only "Restart the CardputerZero." Enter
        # goes to the PC path again; the menu row stays for a retry.
        self.assertEqual(self.a.conn_line(), (self.a.t("err_bt_stuck"), app.RED))
        self.assertEqual(self.a.chip_hint(), self.a.t("e_not_uart"))
        self.assertFalse(self.a.chip_offer())
        self.a.daemon.sent.clear()
        self.press(app.KEY_ENTER)
        self.assertEqual(len(self.a.daemon.keyboards()), 2)
        self.assertIn("chip", [k for k, _, _ in self.a.menu_items()])

    def test_not_a_uart_chip(self):
        self.auto("not_uart")
        self.assertEqual(self.a.chip_hint(), "Restart the CardputerZero.")
        self.assertFalse(self.a.chip_offer())
        self.assertNotIn("chip", [k for k, _, _ in self.a.menu_items()])
        self.a.tick(0.01)                                   # nothing more to try

    def test_a_failed_restart_that_left_no_adapter(self):
        # The driver came off but did not come back: airkeysd no longer says
        # stuck (no adapter at all), but no PC can connect either.
        self.auto("error")
        self.stuck(error=None, adapter=None)
        self.assertEqual(self.a.conn_line(), (self.a.t("err_bt_stuck"), app.RED))
        self.assertEqual(self.a.chip_hint(), self.a.t("e_not_uart"))
        self.assertFalse(self.a.chip_offer())
        self.assertNotIn("chip", [k for k, _, _ in self.a.menu_items()])
        self.stuck(error=None)                              # it came back after all
        self.assertEqual(self.a.conn_line()[0], self.a.t("idle_known"))
        self.assertIsNone(self.a.chip_hint())
        # Without a failed restart, no adapter is not the chip's doing.
        self.a.chip_fails = 0
        self.stuck(error=None, adapter=None)
        self.assertEqual(self.a.conn_line()[0], self.a.t("idle_known"))

    def test_a_pc_connecting_forgives_failures(self):
        self.auto("error")
        self.stuck(state="connected", host="PC", error=None)
        self.assertEqual(self.a.chip_fails, 0)
        self.clock.now += 1
        self.auto("ok")                                     # automatic again

    def test_a_link_dropped_because_the_chip_froze(self):
        # 0.2.1: the chip freezes while a PC is connected. airkeysd notices
        # (its watchdog, or the user's input), drops that PC's link and says
        # "bt_stuck": the app restarts the chip by itself, also in mouse mode
        # with the user still pointing, and says what is going on meanwhile.
        for mode in ("keyboard", "mouse"):
            a = make_app({"lang": "en"})
            a.clock, a.wall_clock = FakeClock(), FakeWall()
            a.bt_probe = lambda: "ready"
            a.refresh_bt()
            a.set_mode(mode)
            a.chip_spawn = lambda fn: PendingTask()
            a.bt_helper = mock.Mock(return_value="ok")
            feed_status(a, **dict(STUCK, state="connected", host="PC", error=None))
            a.tick(0.01)
            self.assertIsNone(a.chip_job, mode)
            self.assertEqual(a.conn_line()[1], app.GREEN, mode)
            feed_status(a, **STUCK)                         # the link dropped, chip stuck
            if mode == "mouse":
                a.handle_key(app.KEY_RIGHT, DOWN)           # still pointing
            a.tick(0.01)
            self.assertIsNotNone(a.chip_job, mode)
            self.assertEqual(a.screen, "main", mode)
            self.assertEqual(a.conn_line(), (a.t("chip_working"), app.YELLOW), mode)
            self.assertIsNone(a.chip_hint(), mode)          # nothing for the user to do

    def test_never_over_other_screens_or_during_an_update_job(self):
        self.helper()
        self.stuck()
        for screen in ("setup", "pair", "pair_os", "pair_kb", "update"):
            self.a.screen = screen
            self.a.tick(0.01)
        self.a.screen = "menu"
        self.a.upd_task = PendingTask()
        self.a.tick(0.01)
        self.a.bt_helper.assert_not_called()
        self.assertFalse(self.a.chip_offer())               # not ruled out: it is waiting
        self.a.upd_task = None
        self.a.bt_helper = mock.Mock(return_value="ok")
        self.a.tick(0.01)
        self.a.bt_helper.assert_called_once_with("reset-controller", None)

    def test_an_update_check_does_not_hold_it_back(self):
        # A check only reads the catalog (on a network that drops traffic,
        # for up to a minute); an install restarts airkeysd: that one waits.
        self.helper()
        self.stuck()
        self.a.upd_task, self.a.upd_task_kind = PendingTask(), "install"
        self.a.tick(0.01)
        self.a.bt_helper.assert_not_called()
        self.a.upd_task_kind = "check"
        self.a.bt_helper = mock.Mock(return_value="ok")
        self.a.chip_spawn = lambda fn: PendingTask()
        self.a.tick(0.01)
        self.assertIsNotNone(self.a.chip_job)
        self.assertIsNotNone(self.a.upd_task)               # the check goes on
        # Its answer meanwhile offers no install: Update now waits for the chip.
        self.a.upd_offer = dict(OFFER)
        self.a.open_update()
        self.assertEqual((self.a.screen, self.a.toast), ("main", self.a.t("chip_working")))

    def test_never_while_connected_pairing_or_waiting_for_the_setup(self):
        self.helper()
        for state in ("connected", "pairing", "connecting"):
            self.stuck(state=state, host="PC")
            self.a.tick(0.01)
        self.stuck(adapter=None)
        self.bt = "stopped"
        self.a.refresh_bt()
        self.a.tick(0.01)
        self.bt = "needed"
        self.a.refresh_bt()
        self.stuck(error=SETUP_ERROR)
        self.a.tick(0.01)
        self.a.drop_daemon()
        self.a.tick(0.01)
        self.a.bt_helper.assert_not_called()

    def test_not_right_after_a_restart(self):
        self.auto("ok")
        self.helper()
        self.stuck()                                        # an old status, or not set up yet
        self.a.tick(0.01)
        self.a.bt_helper.assert_not_called()
        self.assertEqual(self.a.conn_line(), (self.a.t("bt_starting"), app.YELLOW))

    def test_no_update_while_it_runs(self):
        self.a.upd_offer = dict(OFFER)
        self.a.chip_job = PendingTask()
        self.a.open_update()
        self.assertEqual((self.a.screen, self.a.toast), ("main", self.a.t("chip_working")))
        self.a.chip_job = None
        self.a.open_update()
        self.assertEqual(self.a.screen, "update")

    def test_the_job_failing_counts_as_a_failure(self):
        # updater.Task leaves result None when the job raised.
        self.helper()
        self.stuck()
        self.a.chip_spawn = lambda fn: types.SimpleNamespace(done=True, result=None)
        self.a.tick(0.01)
        self.a.tick(0.01)
        self.assertEqual(self.a.chip_fails, 1)
        self.assertTrue(self.a.chip_offer())


class ChipAskTest(unittest.TestCase):
    """When the automatic restart cannot run (here: this user's sudo wants a
    password), the status line says "Bluetooth chip not responding" with
    "Enter: restart the chip" under it, and Enter (or the menu row)
    restarts it through the helper; nothing else runs it as root."""

    def setUp(self):
        self.a = make_app({"lang": "en"})
        # (No "Linux PC?" notice: a toast hides the chip offer, which then
        # does not count as shown.)
        self.a.hints_shown.add("pc_system")
        self.a.clock = self.clock = FakeClock()
        self.bt = "ready"
        self.a.bt_probe = lambda: self.bt
        self.a.refresh_bt()
        self.helper("password")
        feed_status(self.a, **STUCK)
        with mock.patch.object(app, "log"):
            self.a.tick(0.01)
            self.a.tick(0.01)
        self.assertTrue(self.a.chip_need_pw)
        self.clock.now += app.CHIP_OFFER_PAUSE              # the user reads the offer

    def helper(self, *results):
        self.a.bt_helper = mock.Mock(side_effect=list(results))
        return self.a.bt_helper

    def press(self, code):
        self.a.handle_key(code, DOWN)
        self.a.handle_key(code, UP)

    def test_status_line_and_hint(self):
        self.assertTrue(self.a.chip_stuck())
        self.assertEqual(self.a.conn_line(), (self.a.t("err_bt_stuck"), app.RED))
        self.assertEqual(self.a.chip_hint(), self.a.t("chip_hint"))
        self.assertEqual(self.a.t("err_bt_stuck"), "Bluetooth chip not responding")
        self.assertEqual(self.a.t("chip_hint"), "Enter: restart the chip")
        self.a.settings["lang"] = "es"
        self.assertEqual(self.a.conn_line()[0], "El chip Bluetooth no responde")
        self.assertEqual(self.a.chip_hint(), "Enter: reiniciar el chip")

    def test_never_without_the_key_press(self):
        self.helper()
        for _ in range(3):
            feed_status(self.a, **STUCK)
            self.a.tick(0.01)
        self.a.open_menu()
        self.a.screen = "main"
        self.press(30)                                     # "a": typed as usual
        self.assertEqual(self.a.daemon.keyboards()[-1], bytes(8))
        self.a.bt_helper.assert_not_called()

    def test_enter_restarts_the_chip(self):
        helper = self.helper("ok")
        self.a.daemon.sent.clear()
        self.press(app.KEY_ENTER)
        helper.assert_called_once_with("reset-controller", None)
        self.assertEqual(self.a.daemon.keyboards(), [])   # the Enter never reached the daemon
        self.assertEqual((self.a.screen, self.a.toast), ("main", self.a.t("chip_done")))
        # While the chip and airkeysd come back: no red error, even if a
        # status still says stuck.
        feed_status(self.a, **STUCK)
        self.assertEqual(self.a.conn_line(), (self.a.t("bt_starting"), app.YELLOW))
        self.assertFalse(self.a.chip_stuck())
        feed_status(self.a, **dict(STUCK, error=None, adapter=None))     # adapter away
        self.assertEqual(self.a.conn_line(), (self.a.t("bt_starting"), app.YELLOW))
        feed_status(self.a, **dict(STUCK, error=None))                   # and back
        self.assertEqual(self.a.conn_line()[0], self.a.t("idle_known"))
        # Stuck again after the window: shown again.
        feed_status(self.a, **STUCK)
        self.clock.now += app.BT_SETTLE
        self.assertEqual(self.a.conn_line(), (self.a.t("err_bt_stuck"), app.RED))

    def test_enter_in_mouse_mode(self):
        self.a.set_mode("mouse")
        helper = self.helper("ok")
        self.a.daemon.sent.clear()
        self.press(app.KEY_ENTER)
        helper.assert_called_once_with("reset-controller", None)
        self.assertEqual(self.a.daemon.mice(), [])        # no click

    def test_only_a_plain_enter(self):
        self.a.handle_key(app.KEY_LEFTCTRL, DOWN)
        self.press(app.KEY_ENTER)                          # Ctrl+Enter goes to the PC
        self.a.handle_key(app.KEY_LEFTCTRL, UP)
        self.clock.now += app.CHIP_OFFER_PAUSE              # (Ctrl counts as typing)
        helper = self.helper("ok")
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.a.handle_key(app.KEY_ENTER, REPEAT)           # a held Enter restarts it once
        helper.assert_called_once_with("reset-controller", None)

    def test_not_while_connected_or_pairing(self):
        for state in ("connected", "pairing", "connecting"):
            feed_status(self.a, **dict(STUCK, state=state, host="PC"))
            self.assertFalse(self.a.chip_stuck(), state)
            self.assertNotEqual(self.a.conn_line()[0], self.a.t("err_bt_stuck"))
        feed_status(self.a, **dict(STUCK, state="connected", host="PC"))
        self.a.daemon.sent.clear()
        self.press(app.KEY_ENTER)                          # typed on the PC
        self.assertEqual(len(self.a.daemon.keyboards()), 2)

    def test_setup_needed_and_bluetooth_stopped_come_first(self):
        self.bt = "needed"
        self.a.refresh_bt()
        feed_status(self.a, **dict(STUCK, error=SETUP_ERROR))
        self.assertEqual(self.a.conn_line()[0], self.a.t("bt_needed"))
        self.assertFalse(self.a.chip_stuck())
        self.bt = "stopped"
        self.a.refresh_bt()
        feed_status(self.a, **dict(STUCK, adapter=None))
        self.assertEqual(self.a.conn_line()[0], self.a.t("no_service"))
        self.assertFalse(self.a.chip_stuck())
        self.a.drop_daemon()
        self.assertFalse(self.a.chip_stuck())

    def test_password(self):
        helper = self.helper("password", "badpass", "ok")
        self.press(app.KEY_ENTER)
        self.assertEqual((self.a.screen, self.a.setup_step), ("setup", "password"))
        self.press(30)
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(helper.call_args, mock.call("reset-controller", "a"))
        self.assertEqual((self.a.setup_step, self.a.setup_msg), ("password", "e_badpass"))
        self.assertEqual(self.a.password, "")
        self.press(31)
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(helper.call_args, mock.call("reset-controller", "s"))
        self.assertEqual((self.a.screen, self.a.toast), ("main", self.a.t("chip_done")))

    def test_password_cancelled(self):
        self.helper("password")
        self.press(app.KEY_ENTER)
        self.a.handle_key(app.KEY_ESC, DOWN)
        self.assertEqual(self.a.screen, "main")
        self.assertTrue(self.a.chip_offer())               # still offered

    def test_not_a_uart_chip(self):
        self.helper("not_uart")
        with mock.patch.object(app, "log"):
            self.press(app.KEY_ENTER)
        self.assertEqual((self.a.screen, self.a.setup_step, self.a.setup_msg),
                         ("setup", "error", "e_not_uart"))
        self.assertEqual(self.a.t("e_not_uart"), "Restart the CardputerZero.")
        self.assertEqual(i18n.TEXTS["es"]["e_not_uart"], "Reinicia el CardputerZero.")
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(self.a.screen, "main")
        self.assertEqual(self.a.chip_hint(), self.a.t("e_not_uart"))

    def test_ready_on_time_whatever_the_clock_reads(self):
        # CHIP_OFFER_PAUSE added to a large clock value can come out a hair
        # short ((65535.4835... + 2.0) - 65535.4835... < 2.0): the offer must
        # still be ready. This made test_failures fail on the GitHub runner.
        a = self.a
        for start in (65535.483568760545, 0.1, 12345.678, 1e6):
            a.chip_offer_since = a.input_at = start
            self.assertTrue(a.chip_offer_ready(start + app.CHIP_OFFER_PAUSE), start)

    def test_failures(self):
        for result in ("denied", "timeout", "error", "missing", "expired"):
            self.a.screen = "main"
            self.a.chip_fails = 0
            self.clock.now += app.CHIP_OFFER_PAUSE          # (Esc counted as typing)
            self.helper(result)
            with mock.patch.object(app, "log"):
                self.press(app.KEY_ENTER)
            msg = app.CHIP_ERRORS.get(result, "e_" + result)
            self.assertEqual((self.a.setup_step, self.a.setup_msg), ("error", msg))
            self.assertEqual(self.a.chip_fails, 1)
            for lang in i18n.TEXTS:
                self.assertIn(msg, i18n.TEXTS[lang])
            self.a.handle_key(app.KEY_ESC, DOWN)
            self.assertEqual(self.a.screen, "main")
            self.assertTrue(self.a.chip_offer())           # one failure: still offered

    def test_failure_wording(self):
        # The chip's own words, not the Bluetooth setup's "change applied".
        self.assertEqual(self.a.t("e_chip_error"), "The chip did not restart.")
        self.assertEqual(self.a.t("e_chip_timeout"), "It took too long; it may still be restarting.")
        self.assertEqual(i18n.TEXTS["es"]["e_chip_error"], "El chip no se reinició.")
        self.assertEqual(i18n.TEXTS["es"]["e_chip_timeout"],
                         "Tardó demasiado; quizá siga reiniciándose.")
        self.assertEqual(set(app.CHIP_ERRORS), {"error", "timeout"})

    def test_a_waking_enter_only_wakes(self):
        # The screen was dark: the user never saw the offer. That Enter goes
        # the usual way (to a PC that cannot get it), the next one restarts.
        self.helper()
        self.a.backlight.activity = lambda now: True       # this press lights the screen
        self.a.daemon.sent.clear()
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.a.handle_key(app.KEY_ENTER, UP)
        self.a.bt_helper.assert_not_called()
        self.assertEqual(self.a.screen, "main")
        self.assertEqual(len(self.a.daemon.keyboards()), 2)
        self.a.backlight.activity = lambda now: False
        helper = self.helper()
        self.clock.now += app.CHIP_OFFER_PAUSE - 0.1        # seen only since the screen lit
        self.press(app.KEY_ENTER)
        helper.assert_not_called()
        self.clock.now += 0.1
        helper = self.helper("ok")
        self.press(app.KEY_ENTER)
        helper.assert_called_once_with("reset-controller", None)

    def test_menu_row(self):
        keys = [k for k, _, _ in self.a.menu_items()]
        self.assertEqual(keys[keys.index("chip") + 1], "pair")
        self.a.open_menu()
        self.assertEqual(self.a.menu_items()[self.a.menu_index][0], "pair")   # still on Pair
        text, colour = self.a.menu_footer(None, "chip")
        self.assertEqual(text, self.a.t("chip_row_hint"))
        helper = self.helper("ok")
        self.a.handle_key(app.KEY_UP, DOWN)
        self.a.handle_key(app.KEY_ENTER, DOWN)
        helper.assert_called_once_with("reset-controller", None)
        self.assertEqual((self.a.screen, self.a.toast), ("menu", self.a.t("chip_done")))

    def test_no_row_when_fine(self):
        feed_status(self.a, **dict(STUCK, error=None))
        self.assertNotIn("chip", [k for k, _, _ in self.a.menu_items()])

    def test_pair_while_stuck(self):
        self.a.open_menu()
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual((self.a.screen, self.a.toast), ("menu", self.a.t("err_bt_stuck")))
        self.assertNotIn({"cmd": "pair", "on": True, "system": "windows"}, self.a.daemon.commands())


class ChipOfferPauseTest(unittest.TestCase):
    """0.2.1: airkeysd drops a PC's link and says the chip is stuck seconds
    into a freeze, while the user is most likely still typing on the PC.
    "Enter: restart the chip" acts only on an Enter after a pause in typing,
    with the offer on screen: an Enter typed for the PC must not start a
    restart, nor open the password screen, where the next line would go."""

    def setUp(self):
        self.a = make_app({"lang": "en"})
        # (No "Linux PC?" notice: a toast hides the chip offer, which then
        # does not count as shown.)
        self.a.hints_shown.add("pc_system")
        self.a.clock = self.clock = FakeClock()
        self.a.bt_probe = lambda: "ready"
        self.a.refresh_bt()
        self.a.chip_need_pw = True                          # this user's sudo wants one
        self.a.bt_helper = mock.Mock(return_value="password")
        feed_status(self.a, **dict(STUCK, state="connected", host="PC", error=None))
        self.a.tick(0.01)

    def type(self, *codes, gap=0.15):
        for code in codes:
            self.clock.now += gap
            self.a.handle_key(code, DOWN)
            self.a.handle_key(code, UP)

    def freeze(self):
        """airkeysd drops the link: the chip is stuck."""
        feed_status(self.a, **STUCK)
        self.a.tick(0.01)
        self.assertTrue(self.a.chip_offer())
        self.assertEqual(self.a.chip_hint(), self.a.t("chip_hint"))

    def test_enter_typed_for_the_pc_does_not_restart_the_chip(self):
        self.type(30, 31, app.KEY_ENTER)
        self.freeze()
        self.a.daemon.sent.clear()
        for _ in range(5):                                  # the user goes on typing lines
            self.type(30, 31, 32, app.KEY_ENTER)
            self.a.tick(0.01)
        self.a.bt_helper.assert_not_called()
        self.assertEqual(self.a.screen, "main")
        self.assertEqual(len(self.a.daemon.keyboards()), 5 * 4 * 2)    # all went the usual way
        # Then stops, reads the screen, and presses Enter.
        self.clock.now += app.CHIP_OFFER_PAUSE
        self.type(app.KEY_ENTER, gap=0)
        self.a.bt_helper.assert_called_once_with("reset-controller", None)
        self.assertEqual((self.a.screen, self.a.setup_step), ("setup", "password"))

    def test_not_before_the_offer_has_been_on_screen_a_moment(self):
        self.freeze()
        self.clock.now += app.CHIP_OFFER_PAUSE - 0.5
        self.type(app.KEY_ENTER, gap=0)
        self.a.bt_helper.assert_not_called()
        # Enter itself is not typing: pressing it again a moment later works.
        self.type(app.KEY_ENTER, gap=0.5)
        self.a.bt_helper.assert_called_once_with("reset-controller", None)

    def test_in_mouse_mode_buttons_and_arrows_count_as_typing(self):
        self.a.set_mode("mouse")
        self.freeze()
        self.clock.now += app.CHIP_OFFER_PAUSE
        self.type(app.KEY_SPACE, app.KEY_RIGHT, app.KEY_ENTER)     # clicking away
        self.a.bt_helper.assert_not_called()
        self.clock.now += app.CHIP_OFFER_PAUSE
        self.type(app.KEY_ENTER, gap=0)
        self.a.bt_helper.assert_called_once_with("reset-controller", None)

    def test_in_mouse_mode_enter_clicks_in_a_row_do_not_restart_it(self):
        # Enter is the left button there: someone clicking with Enter alone,
        # because the PC no longer reacts, has not read the offer either.
        self.a.set_mode("mouse")
        self.freeze()
        for _ in range(12):                                 # 6 s of clicks, 0.5 s apart
            self.type(app.KEY_ENTER, gap=0.5)
            self.a.tick(0.01)
        self.a.bt_helper.assert_not_called()
        self.assertEqual(self.a.screen, "main")
        # A lone Enter after a pause acts.
        self.clock.now += app.CHIP_OFFER_PAUSE
        self.type(app.KEY_ENTER, gap=0)
        self.a.bt_helper.assert_called_once_with("reset-controller", None)
        self.assertEqual((self.a.screen, self.a.setup_step), ("setup", "password"))

    def test_in_mouse_mode_pointing_counts_as_typing(self):
        self.a.set_mode("mouse")
        self.a.pointer = FakePointer(move=(3, 0))
        self.freeze()
        for _ in range(30):                                 # 3 s of pointing...
            self.clock.now += 0.1
            self.a.tick(0.1)
        self.type(app.KEY_ENTER, gap=0.1)                   # ...then a click
        self.a.bt_helper.assert_not_called()
        self.a.pointer.move = (0, 0)                        # held still
        self.clock.now += app.CHIP_OFFER_PAUSE - 0.25
        self.a.tick(0.01)
        self.type(app.KEY_ENTER, gap=0.5)
        self.a.bt_helper.assert_called_once_with("reset-controller", None)

    def test_pointing_that_lights_the_screen_shows_the_offer_from_then(self):
        self.a.set_mode("mouse")
        self.a.pointer = FakePointer()
        self.freeze()
        self.clock.now += 60                                # the screen went dark meanwhile
        self.a.pointer.move = (3, 0)
        self.a.backlight.activity = lambda now: True        # this motion lights it
        self.a.tick(0.01)
        self.a.backlight.activity = lambda now: False
        self.a.pointer.move = (0, 0)
        self.clock.now += app.CHIP_OFFER_PAUSE - 0.1
        self.a.tick(0.01)
        self.type(app.KEY_ENTER, gap=0)                     # the first click: not yet
        self.a.bt_helper.assert_not_called()
        self.type(app.KEY_ENTER, gap=app.CHIP_OFFER_PAUSE + 0.05)
        self.a.bt_helper.assert_called_once_with("reset-controller", None)

    def test_not_counted_under_the_coexistence_info(self):
        # The chip is stuck while the one-time info screen is up (it does
        # not draw the offer). The Enter that closes it, and a second one
        # right after (a natural double press), must not restart the chip
        # and open the password screen: the offer has not been seen yet.
        self.a.open_coex_info()
        feed_status(self.a, **STUCK)
        self.a.tick(0.01)
        self.assertTrue(self.a.chip_offer())
        for _ in range(30):                                 # 3 s reading the info
            self.clock.now += 0.1
            self.a.tick(0.1)
        self.assertIsNone(self.a.chip_offer_since)
        self.type(app.KEY_ENTER, gap=0)
        self.assertEqual(self.a.screen, "main")
        self.a.tick(0.01)
        self.type(app.KEY_ENTER, gap=0.2)
        self.a.bt_helper.assert_not_called()
        self.assertEqual(self.a.screen, "main")
        # Once it has been on the main screen a moment, Enter acts.
        self.clock.now += app.CHIP_OFFER_PAUSE
        self.a.tick(0.01)
        self.type(app.KEY_ENTER, gap=0)
        self.a.bt_helper.assert_called_once_with("reset-controller", None)

    def test_not_counted_under_a_toast(self):
        # The main screen draws a toast instead of the offer.
        self.freeze()
        self.a.say("something else", 5)
        self.a.tick(0.01)
        self.assertIsNone(self.a.chip_offer_since)
        self.clock.now += app.CHIP_OFFER_PAUSE
        self.assertFalse(self.a.chip_offer_ready(self.clock()))
        self.a.toast = ""
        self.a.tick(0.01)
        self.assertFalse(self.a.chip_offer_ready(self.clock()))
        self.clock.now += app.CHIP_OFFER_PAUSE
        self.assertTrue(self.a.chip_offer_ready(self.clock()))

    def test_the_offer_coming_back_starts_the_pause_again(self):
        self.freeze()
        self.clock.now += app.CHIP_OFFER_PAUSE
        self.assertTrue(self.a.chip_offer_ready(self.clock()))
        feed_status(self.a, **dict(STUCK, state="connected", host="PC", error=None))
        self.a.tick(0.01)
        self.assertIsNone(self.a.chip_offer_since)
        feed_status(self.a, **STUCK)
        self.assertFalse(self.a.chip_offer_ready(self.clock()))    # not on screen yet
        self.a.tick(0.01)
        self.assertFalse(self.a.chip_offer_ready(self.clock()))
        self.clock.now += app.CHIP_OFFER_PAUSE
        self.assertTrue(self.a.chip_offer_ready(self.clock()))


# ------------------------------------------------------------ PC system (0.2.0)
OLD_PC = {"state": "idle", "host": None, "last_host": "PC", "system": "windows", "pcs": 1}


class FakeDraw:
    """Enough of ImageDraw for fit_text without Pillow: 6 px per character."""

    def textlength(self, text, font=None):
        return 6 * len(text)


class RecordingDraw(FakeDraw):
    """Records the texts a render_* method draws (and its plain rectangles)."""

    def __init__(self):
        self.texts = []
        self.fills = {}             # text -> its colour
        self.rects = []

    def text(self, xy, text, font=None, fill=None):
        self.texts.append(text)
        self.fills[text] = fill

    def rounded_rectangle(self, *args, **kw):
        pass

    def rectangle(self, xy, fill=None, **kw):
        self.rects.append((tuple(xy), fill))


class PairSystemTest(unittest.TestCase):
    def setUp(self):
        self.a = make_app({"lang": "en"})
        feed_status(self.a, state="connected", host="A", last_host="A", system="windows", pcs=1)
        self.a.open_menu()
        self.a.daemon.sent.clear()

    def test_linux(self):
        a = self.a
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual((a.screen, a.pair_os_index), ("pair_os", 0))
        a.handle_key(app.KEY_DOWN, DOWN)
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(a.screen, "pair")
        self.assertEqual(a.pair_system, "linux")
        self.assertEqual(a.daemon.commands(), [{"cmd": "pair", "on": True, "system": "linux"}])
        texts = [a.t("pair_linux_%d" % i) for i in (1, 2, 3)]
        self.assertTrue(all(not t.startswith("pair_") for t in texts))
        self.assertEqual(a.t("pair_title", a.t("sys_linux")), "Pair with Linux")

    def test_android(self):
        a = self.a
        a.handle_key(app.KEY_ENTER, DOWN)
        a.handle_key(app.KEY_UP, DOWN)               # the last one
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual((a.screen, a.pair_system), ("pair", "android"))
        self.assertEqual(a.daemon.commands(), [{"cmd": "pair", "on": True, "system": "android"}])
        a.f_bold = a.f_text = a.f_small = None
        d = RecordingDraw()
        a.render_pair(d)
        self.assertEqual(d.texts[:5], ["Pair with Android", "1. Android: Settings > Connected devices",
                                       "2. Pair new device", "3. Choose “AirKeys Zero” > Pair",
                                       "Already on the phone's list? Remove it there first."])
        # An airkeysd older than 0.3.1 does not know it: it stores Windows.
        feed_status(a, state="connected", host="B", last_host="B", system="windows", pcs=2)
        self.assertEqual(a.kb.system, "windows")

    def test_esc_goes_back_without_a_command(self):
        a = self.a
        a.handle_key(app.KEY_ENTER, DOWN)
        a.handle_key(app.KEY_ESC, DOWN)
        self.assertEqual(a.screen, "menu")
        self.assertEqual(a.menu_key, "pair")
        a.handle_key(app.KEY_ENTER, DOWN)
        a.handle_key(app.KEY_BACKSPACE, DOWN)
        self.assertEqual(a.screen, "menu")
        self.assertEqual(a.daemon.commands(), [])

    def test_preselects_the_current_pcs_system(self):
        feed_status(self.a, state="connected", host="A", last_host="A", system="linux", pcs=1)
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(self.a.pair_os_index, 1)
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(self.a.daemon.commands()[-1]["system"], "linux")

    def test_no_pc_or_old_daemon_preselects_windows(self):
        for st in ({}, {"state": "idle", "last_host": "PC"}, {"state": "idle", "system": "beos"}):
            self.a.status = dict(st)
            self.a.open_pair_os()
            self.assertEqual(self.a.pair_os_index, 0, st)

    def test_letters_act_as_arrows_and_wrap(self):
        a = self.a
        a.handle_key(app.KEY_ENTER, DOWN)
        for code, index in ((45, 1), (45, 2), (45, 0), (33, 2), (33, 1), (46, 2), (44, 1),
                            (app.KEY_UP, 0), (app.KEY_LEFT, 2), (app.KEY_RIGHT, 0)):
            a.handle_key(code, DOWN)                 # X down, F up, C right, Z left
            a.handle_key(code, UP)
            self.assertEqual(a.pair_os_index, index, code)
        self.assertEqual(a.daemon.sent, [])

    def test_held_enter_does_not_pick_a_system(self):
        a = self.a
        a.handle_key(app.KEY_ENTER, DOWN)
        for _ in range(5):
            a.handle_key(app.KEY_ENTER, REPEAT)
        self.assertEqual(a.screen, "pair_os")
        self.assertEqual(a.daemon.commands(), [])

    def test_space_also_pairs(self):
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.a.handle_key(app.KEY_SPACE, DOWN)
        self.assertEqual(self.a.screen, "pair")

    def test_first_run_reaches_the_chooser(self):
        a = make_app()
        a.bt_probe = lambda: state[0]
        state = ["needed"]
        a.refresh_bt()
        a.bt_helper = mock.Mock(return_value="ok")
        a.open_setup("enable")
        state[0] = "ready"
        a.handle_key(app.KEY_ENTER, DOWN)            # apply the Bluetooth setup
        self.assertEqual((a.screen, a.menu_key), ("menu", "pair"))
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(a.screen, "pair_os")

    def test_bluetooth_setup_still_comes_first(self):
        self.a.bt_probe = lambda: "needed"
        self.a.status["error"] = SETUP_ERROR
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(self.a.screen, "setup")


class PcSystemTest(unittest.TestCase):
    def setUp(self):
        self.a = make_app({"layout": "es", "lang": "en"})

    def value(self):
        return {k: v for k, _, v in self.a.page_items("general")}["system"]

    def press(self, code):
        with mock.patch.object(app, "save_settings") as save:
            self.a.handle_key(code, DOWN)
            self.a.handle_key(code, UP)
        save.assert_not_called()                     # never a setting

    def test_menu_order(self):
        # "PC system" on the General page, after the language.
        self.assertEqual([k for k, _, _ in self.a.page_items("general")],
                         ["lang", "system", "updates", "version"])
        self.assertEqual([k for k, _, _ in self.a.page_items("keyboard")], ["layout"])
        # Every row but "update" (only while a new version is on offer),
        # "store" (only while a newer one is only in the Store app), "chip"
        # (only while the Bluetooth chip is not responding) and "coex" (only
        # with the CardputerZero's own WiFi chip). On Devices a row per
        # remembered device takes the place of "devices".
        self.assertEqual([k for k, _, _ in self.a.page_items(None)],
                         ["pair", "connection", "mouse", "keyboard", "voice", "general", "exit"])
        self.assertEqual([k for k, _, _ in self.a.page_items("connection")],
                         ["devices", "bt"])
        self.assertEqual([k for k, _, _ in self.a.page_items("mouse")],
                         ["motion", "sensitivity", "invert"])
        self.a.coex_view_fn = lambda unit=None: "on"
        self.a.status = devices_status(device(1, "PC", "connected"), device(2, "B"))
        self.a.open_menu()
        self.assertEqual([k for k, _, _ in self.a.page_items("connection")],
                         ["dev:AA:00:00:00:00:01", "dev:AA:00:00:00:00:02", "bt", "coex"])
        # Each row is on one page, and each group row opens one.
        keys = [k for page in app.MENU_PAGES.values() for k in page]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(set(app.PAGE_OF), set(keys))
        for group in app.GROUPS:
            self.assertIsNone(app.PAGE_OF[group])
            self.assertTrue(group in app.MENU_PAGES or group == "voice", group)

    def test_status_system_sets_the_keymap(self):
        a = self.a
        feed_status(a, state="connected", host="PC", last_host="PC", system="linux", pcs=1)
        self.assertEqual(a.kb.system, "linux")
        a.daemon.sent.clear()
        a.handle_key(55, DOWN)                       # Sym '~' on Linux es: AltGr+Ñ, Space
        self.assertEqual(a.daemon.keyboards()[0], bytes([0x40, 0, 0x33, 0, 0, 0, 0, 0]))
        for st in ({"system": "beos"}, {"system": None}, {"system": 3}, {}):
            feed_status(a, state="connected", host="PC", **st)
            self.assertEqual(a.kb.system, "windows", st)

    def test_no_pc(self):
        a = self.a
        feed_status(a, state="idle", host=None, last_host=None, system=None, pcs=0)
        self.assertEqual(self.value(), "—")
        a.open_menu("system")
        a.daemon.sent.clear()
        self.press(app.KEY_RIGHT)
        self.assertEqual(a.toast, a.t("no_pc"))
        self.press(app.KEY_ENTER)
        self.assertEqual(a.daemon.commands(), [])

    def test_daemon_down(self):
        a = self.a
        feed_status(a, state="idle", last_host="PC", system="linux", pcs=1)
        a.drop_daemon()
        self.assertEqual(self.value(), "—")
        a.open_menu("system")
        self.press(app.KEY_LEFT)
        self.assertEqual(a.toast, a.t("no_daemon"))

    def test_daemon_older_than_0_2_0(self):
        a = self.a
        feed_status(a, state="idle", last_host="PC")             # no "system"
        self.assertEqual(self.value(), "Windows")
        self.assertEqual(a.kb.system, "windows")
        self.assertFalse(a.has_notice("pc_system"))  # it could not change it anyway

    def test_change_it(self):
        a = self.a
        feed_status(a, **OLD_PC)
        self.assertEqual(self.value(), "Windows")
        a.open_menu("system")
        a.daemon.sent.clear()
        self.press(app.KEY_RIGHT)
        self.assertEqual(a.daemon.commands(), [{"cmd": "system", "value": "linux"}])
        self.assertEqual((self.value(), a.kb.system), ("Linux", "linux"))
        self.assertIn("pc_system", a.hints_shown)
        self.assertEqual(a.screen, "menu")
        # The daemon refused (e.g. the PC was forgotten meanwhile): back.
        feed_status(a, **OLD_PC)
        self.assertEqual((self.value(), a.kb.system), ("Windows", "windows"))
        self.press(app.KEY_LEFT)                     # wraps
        self.press(app.KEY_ENTER)                    # Enter changes it too
        self.assertEqual(a.daemon.commands()[-2:], [{"cmd": "system", "value": "android"},
                                                    {"cmd": "system", "value": "windows"}])

    def test_footer_names_the_pc_when_there_are_several(self):
        a = self.a
        a.f_small = None
        d = FakeDraw()
        feed_status(a, state="idle", host=None, last_host="B", system="windows", pcs=2)
        self.assertEqual(a.menu_footer(d, "system")[0], a.t("sys_for", "B"))
        self.assertEqual(a.menu_footer(d, "layout")[0], a.t("menu_hint"))
        feed_status(a, state="connected", host="A", last_host="A", system="windows", pcs=3)
        self.assertEqual(a.menu_footer(d, "system")[0], a.t("sys_for", "A"))
        long = "LAPTOP-" * 20
        feed_status(a, state="connected", host=long, last_host=long, system="windows", pcs=3)
        self.assertLessEqual(d.textlength(a.menu_footer(d, "system")[0]), app.W - 20)
        for st in (dict(OLD_PC), dict(OLD_PC, pcs=None), dict(OLD_PC, pcs="2")):
            feed_status(a, **st)
            self.assertEqual(a.menu_footer(d, "system")[0], a.t("menu_hint"), st)
        # No PC to name, nor to change ("—"): no "←→ change" either.
        feed_status(a, **dict(OLD_PC, last_host=None, pcs=2))
        self.assertEqual(a.menu_footer(d, "system")[0], a.t("menu_hint_root"))


class MenuSelectionTest(unittest.TestCase):
    """The selection follows the row, not its position, so rows that come and
    go (e.g. an update offer) never make Enter act on another row."""

    def setUp(self):
        self.a = make_app()
        self.extra = False
        base = self.a.menu_items
        self.a.menu_items = lambda: ([("extra", "Extra row", "")] if self.extra else []) + base()

    def test_selected_row_going_away_never_selects_exit(self):
        a = self.a
        self.extra = True
        a.open_menu("extra")
        self.assertEqual(a.menu_index, 0)
        self.extra = False
        self.assertEqual(a.menu_key, "extra")
        self.assertEqual(a.menu_index, 0)            # "pair", not -1 ("exit")
        self.assertEqual(a.menu_key, "pair")
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertTrue(a.running)
        self.assertEqual(a.screen, "pair_os")
        self.extra = True                            # back again: stays on "pair"
        self.assertEqual(a.menu_key, "pair")

    def test_rows_appearing_keep_the_selection(self):
        a = self.a
        a.open_menu("motion")
        self.assertEqual(a.menu_index, 0)
        self.extra = True
        self.assertEqual(a.menu_index, 1)
        with mock.patch.object(app, "save_settings"):
            a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(a.settings["motion"], "tilt")
        self.extra = False
        self.assertEqual(a.menu_items()[a.menu_index][0], "motion")

    def test_row_appearing_while_on_another_screen(self):
        a = self.a
        a.open_menu("layout")
        a.open_setup("enable", back="menu")
        self.extra = True
        a.handle_key(app.KEY_ESC, DOWN)
        self.assertEqual(a.screen, "menu")
        self.assertEqual(a.menu_items()[a.menu_index][0], "layout")

    def test_ctrl_alt_esc_opens_on_pair(self):
        a = self.a
        self.extra = True
        a.open_menu("motion")
        for _ in range(2):
            a.handle_key(app.KEY_ESC, DOWN)
            a.handle_key(app.KEY_ESC, UP)            # a tap goes back, then closes (on release)
        self.assertEqual(a.screen, "main")
        for code in (app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_ESC):
            a.handle_key(code, DOWN)
        for code in (app.KEY_ESC, app.KEY_LEFTALT, app.KEY_LEFTCTRL):
            a.handle_key(code, UP)
        self.assertEqual((a.screen, a.menu_index), ("menu", 1))
        a.handle_key(app.KEY_ENTER, DOWN)            # Ctrl+Alt+Esc, Enter: pairing
        self.assertEqual(a.screen, "pair_os")

    def test_index_is_clamped(self):
        a = self.a
        a.open_menu(99)
        self.assertEqual(a.menu_key, "exit")
        a.open_menu(-3)
        self.assertEqual(a.menu_key, "pair")
        self.assertIsNone(a.item_index("nothing"))

    def test_up_down_wrap(self):
        a = self.a
        a.open_menu()
        a.handle_key(app.KEY_UP, DOWN)
        self.assertEqual(a.menu_key, "exit")
        a.handle_key(app.KEY_DOWN, DOWN)
        self.assertEqual(a.menu_key, "pair")


class GroupedMenuTest(unittest.TestCase):
    """The main menu: pairing, a row per group and Exit (alerts on top). A
    group row (›) opens its page with Enter or →, always on the same row, and
    Esc goes back to it; nothing on the main menu changes with ←→."""

    PAGES = {"connection": "devices", "mouse": "motion", "keyboard": "layout",
             "general": "lang"}      # each page and the row it opens on

    def setUp(self):
        self.a = make_app({"lang": "es", "layout": "es"})
        self.a.clock = self.clock = FakeClock()

    def press(self, *codes):
        for code in codes:
            self.a.handle_key(code, DOWN)
            self.a.handle_key(code, UP)

    def values(self):
        return {k: v for k, _, v in self.a.page_items(None)}

    def test_main_menu_rows(self):
        a = self.a
        a.open_menu()
        self.assertEqual([k for k, _, _ in a.menu_items()],
                         ["pair", "connection", "mouse", "keyboard", "voice", "general", "exit"])
        self.assertEqual([label for _, label, _ in a.menu_items()],
                         ["Emparejar un PC nuevo", "Dispositivos", "Ratón", "Teclado del PC",
                          "Dictado por voz", "General", "Salir de AirKeys"])
        self.assertEqual(a.menu_key, "pair")

    def test_group_rows_show_no_value(self):
        # Only "›": with a setting's value next to it ("Teclado del PC
        # Español (España)") a group read as a row that changes just that
        # setting. What is inside, and what is wrong, is in the bottom line.
        a = self.a
        for st in ({"state": "connected", "host": "MI-PC", "last_host": "MI-PC"},
                   {"state": "connecting", "host": None, "last_host": "MI-PC"},
                   {"state": "idle", "host": None, "last_host": "MI-PC"}):
            feed_status(a, **st)
            for probe in ("ready", "needed", "stopped"):
                a.bt_probe = lambda probe=probe: probe
                a.refresh_bt()
                for voice_lang in ("off", "es"):
                    a.settings["voice"] = voice_lang
                    self.assertEqual(set(self.values().values()), {""}, (st, probe, voice_lang))

    def test_the_devices_rows_bottom_line(self):
        # Which device is connected, without opening the page.
        a, d = self.a, FakeDraw()
        a.f_small = None                             # (no fonts: FakeDraw measures)
        self.assertEqual(a.menu_footer(d, "connection"), (a.t("g_conn_hint"), app.MUTED))
        feed_status(a, state="connected", host="MI-PC", last_host="MI-PC")
        self.assertEqual(a.menu_footer(d, "connection"), ("Conectado a MI-PC", app.GREEN))
        feed_status(a, state="connecting", host=None, last_host="MI-PC")
        self.assertEqual(a.menu_footer(d, "connection"), ("Conectando con MI-PC…", app.YELLOW))
        feed_status(a, state="idle", host=None, last_host="MI-PC")
        self.assertEqual(a.menu_footer(d, "connection"), (a.t("g_conn_hint"), app.MUTED))
        long = "LAPTOP-" * 20                        # shortened to the line
        feed_status(a, state="connected", host=long, last_host=long)
        self.assertLessEqual(d.textlength(a.menu_footer(d, "connection")[0]), app.W - 20)
        # What is wrong with Bluetooth comes first.
        a.status["error"] = SETUP_ERROR
        for probe, text in (("needed", "bt_needed"), ("stopped", "no_service")):
            a.bt_probe = lambda probe=probe: probe
            a.refresh_bt()
            self.assertEqual(a.menu_footer(d, "connection"), (a.t(text), app.YELLOW))

    def test_the_version_row(self):
        # The installed version, last on General. ←→ change nothing there
        # (no ‹ ›); Enter looks for a newer one, as "Check for updates" does.
        a = self.a
        a.f_text = a.f_bold = a.f_small = None       # (no fonts: RecordingDraw measures)
        self.assertEqual(a.page_items("general")[-1], ("version", "Versión", __version__))
        a.open_menu("version")
        d = RecordingDraw()
        a.render_menu(d)
        self.assertIn(__version__, d.texts)
        self.assertIn(a.t("version_hint"), d.texts)
        self.assertFalse([t for t in d.texts if t.startswith("‹")])
        with mock.patch.object(app, "save_settings") as save, \
                mock.patch.object(a, "check_now") as check:
            before = dict(a.settings)
            self.press(app.KEY_LEFT, app.KEY_RIGHT)
            self.assertEqual((a.menu_key, a.settings), ("version", before))
            check.assert_not_called()
            self.press(app.KEY_ENTER)
            check.assert_called_once_with()
        save.assert_not_called()

    def test_footers(self):
        a = self.a
        a.f_small = None                             # (no fonts: FakeDraw measures)
        d = FakeDraw()
        for key, text in (("pair", "menu_hint_root"), ("mouse", "g_mouse_hint"),
                          ("keyboard", "g_keyboard_hint"), ("general", "g_general_hint"),
                          ("exit", "exit_hint"), ("motion", "menu_hint"), ("lang", "menu_hint")):
            self.assertEqual(a.menu_footer(d, key)[0], a.t(text), key)
        # ←→ change nothing on the Devices page's rows: no "←→ change" there.
        self.assertEqual(a.menu_footer(d, "bt")[0], a.t("menu_hint_root"))
        self.assertEqual(a.menu_footer(d, "devices")[0], a.t("dev_none_hint"))
        # Nor on PC system with no PC to change: it shows "—" with no ‹ ›,
        # and ←→ only say "Pair a PC first". It offered "←→ change".
        self.assertEqual(a.menu_footer(d, "system")[0], a.t("menu_hint_root"))
        feed_status(a, state="connected", host="MI-PC", last_host="MI-PC")
        self.assertEqual(a.menu_footer(d, "system")[0], a.t("menu_hint"))      # (one PC)
        daemon, a.daemon = a.daemon, None           # airkeysd stopped: no PC to change either
        self.assertEqual(a.menu_footer(d, "system")[0], a.t("menu_hint_root"))
        a.daemon = daemon

    def test_the_bottom_line_offers_arrows_only_where_they_change(self):
        # As the rows show it (render_menu: ‹ value › on the selected row):
        # "←→ change" only on a row whose value they change. Never on a
        # group row, an action, PC system with no PC to change, nor the
        # voice dictation page's "How to dictate".
        a = self.a
        a.f_small = None
        d = FakeDraw()
        hint = a.t("menu_hint")
        a.coex_view_fn = lambda unit=None: "on"     # (its row shows too)
        a.refresh_coex()
        offered = set()
        for last_host, service in ((None, True), ("MI-PC", True), ("MI-PC", False)):
            feed_status(a, state="idle", host=None, last_host=last_host)
            daemon = a.daemon
            if not service:
                a.daemon = None                     # airkeysd stopped
            for page in app.MENU_PAGES:
                for key, _, _ in a.page_items(page):
                    if a.menu_footer(d, key)[0] != hint:
                        continue
                    offered.add(key)
                    where = (key, last_host, service)
                    self.assertTrue(key in app.CHOICES or key in app.CYCLABLE, where)
                    self.assertNotIn(key, app.GROUPS, where)
                    self.assertTrue(key != "system" or a.pc_known(), where)
            a.daemon = daemon
        self.assertEqual(offered, {"motion", "sensitivity", "invert", "layout", "system", "lang"})
        for lang in ("off", "es"):
            a.settings["voice"] = lang
            for key, _, _ in a.voice_menu_items():
                self.assertTrue(a.voice_menu_footer(d, key)[0] != hint
                                or key in app.VOICE_CYCLABLE, (lang, key))
        self.assertEqual(a.voice_menu_footer(d, "help"), (a.t("menu_hint_root"), app.FAINT))

    def test_devices_opens_with_fresh_values(self):
        # Its Bluetooth setup value and coexistence row are read again as
        # the page opens: the main menu may have been up for a while.
        a = self.a
        a.open_menu("connection")
        self.assertEqual(a.menu_rows()["bt"][1], a.t("bt_ready_v"))
        self.assertNotIn("coex", [k for k, _, _ in a.page_items("connection")])
        a.bt_probe = lambda: "stopped"
        a.coex_view_fn = lambda unit=None: "on"
        self.press(app.KEY_ENTER)
        self.assertEqual(a.menu_page(), "connection")
        self.assertEqual(a.menu_rows()["bt"][1], a.t("bt_stopped_v"))
        self.assertIn("coex", [k for k, _, _ in a.menu_items()])

    def test_each_page_opens_on_its_first_row_and_esc_goes_back(self):
        a = self.a
        for group, first in self.PAGES.items():
            for key in (app.KEY_ENTER, app.KEY_RIGHT, app.KEY_SPACE, 46):     # 46: C, → on the menu
                a.open_menu(group)
                self.press(key)
                self.assertEqual((a.screen, a.menu_key, a.menu_page()), ("menu", first, group),
                                 (group, key))
                self.press(app.KEY_DOWN)             # another row, then back and in again
                # (PC keyboard has a single row)
                self.assertEqual(a.menu_key != first, group != "keyboard")
                self.press(app.KEY_ESC)              # a tap: back, on the group's row
                self.assertEqual((a.screen, a.menu_key), ("menu", group), (group, key))
                self.press(app.KEY_ENTER)
                self.assertEqual(a.menu_key, first, group)
                self.press(app.KEY_BACKSPACE)        # Backspace too
                self.assertEqual((a.screen, a.menu_key), ("menu", group))
        self.press(app.KEY_ESC)                      # on the main menu: closes it
        self.assertEqual(a.screen, "main")

    def test_ctrl_alt_q_exits_from_every_menu_screen(self):
        # As the Exit row's bottom line says ("Also: hold Esc 3 s, or
        # Ctrl+Alt+Q"): from the main menu, a page and the voice dictation
        # page. Q alone acts on the menu, as before (it does nothing there).
        for where in ("exit", "motion", "voice_menu"):
            with self.subTest(where=where):
                a = make_app({"lang": "es", "layout": "es"})
                a.clock = FakeClock()
                if where == "voice_menu":
                    a.open_voice_menu("lang")
                else:
                    a.open_menu(where)
                screen, key = a.screen, a.menu_key
                a.handle_key(app.KEY_Q, DOWN)
                a.handle_key(app.KEY_Q, UP)
                self.assertEqual((a.running, a.screen, a.menu_key), (True, screen, key))
                for code in (app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_Q):
                    a.handle_key(code, DOWN)
                self.assertFalse(a.running)
                self.assertEqual(a.daemon.keyboards(), [])      # nothing of it on the PC

    def test_left_does_nothing_on_group_rows(self):
        a = self.a
        with mock.patch.object(app, "save_settings") as save:
            for group in app.GROUPS:
                a.open_menu(group)
                before = dict(a.settings)
                self.press(app.KEY_LEFT)
                self.press(44)                       # Z: ← on the menu
                self.assertEqual((a.screen, a.menu_key, a.settings), ("menu", group, before))
        save.assert_not_called()

    def test_a_device_row_says_there_is_more(self):
        # "›" at the right edge, after its state, as on the group rows; the
        # rows below and a device's own page have none.
        a = self.a
        a.f_text = a.f_bold = a.f_small = None
        at = {}

        class Draw(RecordingDraw):
            def text(self, xy, text, font=None, fill=None):
                super().text(xy, text, font, fill)
                at.setdefault(text, []).append(xy)

        a.status = devices_status(device(1, "PC", "connected"), device(2, "N" * 60))
        a.open_menu("connection")
        a.open_group("connection")
        d = Draw()
        a.render_menu(d)
        self.assertEqual(d.texts.count("›"), 2)
        edge = app.W - 14
        self.assertEqual([x + d.textlength("›") for x, _ in at["›"]], [edge, edge])
        state = a.t("dev_connected")
        self.assertLess(at[state][0][0] + d.textlength(state), at["›"][0][0])
        name = next(t for t in d.texts if t.startswith("NNN"))
        self.assertLess(at[name][0][0] + d.textlength(name), at["›"][1][0])     # never under it
        a.local_key(app.KEY_RIGHT)                  # its page
        d = Draw()
        a.render_menu(d)
        self.assertNotIn("›", d.texts)

    def test_group_rows_never_show_arrows(self):
        a = self.a
        a.f_text = a.f_bold = a.f_small = None       # (no fonts: RecordingDraw measures)
        feed_status(a, state="connected", host="MI-PC", last_host="MI-PC")
        a.settings["voice"] = "es"
        for group in app.GROUPS:
            a.open_menu(group)
            d = RecordingDraw()
            a.render_menu(d)
            # One "›" per group row shown, alone: no value next to it.
            shown = [k for k, label, _ in a.menu_items() if k in app.GROUPS and label in d.texts]
            self.assertIn(group, shown)
            self.assertEqual([t for t in d.texts if "›" in t or "‹" in t], ["›"] * len(shown), group)
        a.open_menu("motion")                        # a value row on a page: ‹ › as before
        d = RecordingDraw()
        a.render_menu(d)
        self.assertIn("‹ Aire ›", d.texts)

    def test_ctrl_alt_esc_enter_pairs_after_leaving_from_a_page(self):
        a = self.a
        feed_status(a, state="connected", host="MI-PC", last_host="MI-PC", system="windows")
        for leave in ("disconnect", "device page", "other"):
            a.open_menu("connection")
            self.press(app.KEY_ENTER)
            if leave == "other":
                a.menu_key = "bt"
                a.screen = "main"                    # e.g. a PC connected meanwhile
            else:
                if leave == "device page":
                    self.press(app.KEY_RIGHT)
                self.press(app.KEY_ENTER)
            self.assertEqual(a.screen, "main", leave)
            for code in (app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_ESC):
                a.handle_key(code, DOWN)
            for code in (app.KEY_ESC, app.KEY_LEFTALT, app.KEY_LEFTCTRL):
                a.handle_key(code, UP)
            self.assertEqual((a.screen, a.menu_key, a.menu_page()), ("menu", "pair", None), leave)
            self.press(app.KEY_ENTER)
            self.assertEqual(a.screen, "pair_os", leave)
            a.screen = "main"
            feed_status(a, state="connected", host="MI-PC", last_host="MI-PC", system="windows")

    def test_alerts_stay_on_top(self):
        a = self.a
        a.set_offer(dict(OFFER))
        a.chip_menu_row = lambda: True
        for code in (app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_ESC):
            a.handle_key(code, DOWN)
        for code in (app.KEY_ESC, app.KEY_LEFTALT, app.KEY_LEFTCTRL):
            a.handle_key(code, UP)
        self.assertEqual([k for k, _, _ in a.menu_items()][:4], ["update", "chip", "pair",
                                                                 "connection"])
        self.assertEqual((a.menu_key, a.menu_index), ("pair", 2))
        self.press(app.KEY_UP, app.KEY_UP)
        self.assertEqual(a.menu_key, "update")
        self.press(app.KEY_UP)                       # wraps to the last row
        self.assertEqual(a.menu_key, "exit")
        # None of them on a page.
        for page in self.PAGES:
            self.assertFalse({"update", "store", "chip"} & set(app.MENU_PAGES[page]))

    def test_open_menu_on_a_row_shows_its_page(self):
        a = self.a
        for key, page in (("coex", "connection"), ("updates", "general"), ("system", "general"),
                          ("layout", "keyboard"), ("invert", "mouse"), ("voice", None), ("pair", None)):
            a.open_menu(key)
            self.assertEqual(a.menu_page(), page, key)
        a.open_menu("invert")                        # (from a page)
        a.open_menu(0)                               # an index: the main menu's
        self.assertEqual((a.menu_key, a.menu_page()), ("pair", None))

    def test_a_vanished_row_falls_back_to_its_pages_first_row(self):
        a = self.a
        a.coex_view_fn = lambda unit=None: "on"
        a.open_menu("coex")
        a.coex_view_fn = lambda unit=None: "absent"
        a.refresh_coex()
        self.assertEqual((a.menu_index, a.menu_key, a.menu_page()), (0, "devices", "connection"))
        a.set_offer(dict(OFFER))
        a.open_menu("update")
        a.set_offer(None)
        self.assertEqual(a.menu_items()[a.menu_index][0], "pair")     # never "exit"
        self.assertEqual((a.menu_key, a.menu_page()), ("pair", None))

    def test_notices_come_up_on_a_page(self):
        a = self.a
        a.open_menu("layout")
        a.add_notice("test", "sys_hint")
        a.tick(0.01)
        self.assertEqual((a.screen, a.toast), ("menu", a.t("sys_hint")))
        self.assertIn("menu", app.CHIP_AUTO_SCREENS)     # (every page is the "menu" screen)

    def test_the_header_says_where_it_is(self):
        a = self.a
        a.open_menu()
        self.assertEqual(a.menu_title(), ("", app.APP_NAME))
        for key, name in (("bt", "Dispositivos"), ("sensitivity", "Ratón"),
                          ("layout", "Teclado del PC"), ("system", "General"),
                          ("updates", "General")):
            a.open_menu(key)
            self.assertEqual(a.menu_title(), ("Menú › ", name), key)
        a.open_voice_menu("lang")
        self.assertEqual(a.menu_title(), ("Menú › ", "Dictado por voz"))
        for screen in ("main", "pair_os", "pair_kb", "setup", "voice_help"):
            a.screen = screen
            self.assertEqual(a.menu_title(), ("", app.APP_NAME), screen)


class DevicesPageTest(unittest.TestCase):
    """Menu > Devices: a row per remembered device. Enter connects it (or lets
    go of the one connected), → opens its page, to forget it too."""

    PC, TEL, TAB = (device(n, name) for n, name in ((1, "DESKTOP-PC"), (2, "Phone"), (3, "Tablet")))

    def setUp(self):
        self.a = make_app({"lang": "en", "layout": "us"})
        self.a.clock = FakeClock()
        self.a.f_text = self.a.f_bold = self.a.f_small = None   # (RecordingDraw measures)

    def press(self, *codes):
        for code in codes:
            self.a.handle_key(code, DOWN)
            self.a.handle_key(code, UP)

    def menu(self):
        """Ctrl+Alt+Esc."""
        for code in (app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_ESC):
            self.a.handle_key(code, DOWN)
        for code in (app.KEY_ESC, app.KEY_LEFTALT, app.KEY_LEFTCTRL):
            self.a.handle_key(code, UP)

    def open(self, *devices, **kw):
        """The Devices page, with these devices."""
        feed_status(self.a, **devices_status(*devices, **kw))
        self.menu()
        self.press(app.KEY_DOWN, app.KEY_ENTER)
        self.a.daemon.sent.clear()
        self.assertEqual((self.a.screen, self.a.menu_page()), ("menu", "connection"))

    def footer(self):
        return self.a.menu_footer(FakeDraw(), self.a.menu_key)[0]

    def test_a_row_per_device(self):
        a = self.a
        self.open(dict(self.PC, state="connected"), self.TEL, self.TAB)
        self.assertEqual([(label, value) for _, label, value in a.menu_items()],
                         [("DESKTOP-PC", "Connected"), ("Phone", ""), ("Tablet", ""),
                          ("Bluetooth setup", "Done")])
        self.assertEqual(self.footer(), a.t("dev_on_hint"))
        self.press(app.KEY_DOWN)
        self.assertEqual(self.footer(), a.t("dev_off_hint"))
        feed_status(a, **devices_status(dict(self.TEL, state="connecting"), self.PC))
        self.assertEqual([(label, value) for _, label, value in a.menu_items()][:2],
                         [("Phone", "Connecting…"), ("DESKTOP-PC", "")])

    def test_enter_connects_another_device(self):
        # The owner's phone was connected and nothing in AirKeys could change it.
        a = self.a
        self.open(dict(self.TEL, state="connected"), self.PC)
        self.press(app.KEY_DOWN, app.KEY_ENTER)
        self.assertEqual(a.daemon.commands(), [{"cmd": "connect", "addr": self.PC["addr"]}])
        # At once: not "Connected to Phone" until airkeysd answers.
        self.assertEqual(a.screen, "main")
        self.assertEqual(a.conn_line(), ("Connecting to DESKTOP-PC…", app.YELLOW))
        self.assertEqual([dev["state"] for dev in a.devices()], [None, "connecting"])
        feed_status(a, **devices_status(dict(self.PC, state="connecting"), self.TEL))
        self.assertEqual(a.conn_line(), ("Connecting to DESKTOP-PC…", app.YELLOW))
        feed_status(a, **devices_status(dict(self.PC, state="connected"), self.TEL))
        self.assertEqual(a.conn_line(), ("Connected to DESKTOP-PC", app.GREEN))
        self.assertEqual(a.toast, "")

    def test_a_device_that_connects_by_itself(self):
        # Its first channel is open: it is named, not the last one.
        feed_status(self.a, **devices_status(self.PC, dict(self.TEL, state="connecting"),
                                             state="connecting"))
        self.assertEqual(self.a.conn_line(), ("Connecting to Phone…", app.YELLOW))

    def test_the_first_rows_keys_stay_the_same(self):
        # Ctrl+Alt+Esc, ↓, Enter, Enter: lets go of the one connected (or
        # being called), else calls the last one.
        for state, cmd in (("connected", {"cmd": "disconnect"}),
                           ("connecting", {"cmd": "disconnect"}),
                           (None, {"cmd": "connect", "addr": self.PC["addr"]})):
            a = self.a
            self.open(dict(self.PC, state=state), self.TEL)
            self.press(app.KEY_ENTER)
            self.assertEqual((a.daemon.commands(), a.screen), ([cmd], "main"), state)
            self.assertEqual(a.toast, "", state)     # (the main screen says it: LetGoTest)

    def test_a_devices_own_page(self):
        a = self.a
        self.open(dict(self.PC, state="connected"), self.TEL)
        self.press(app.KEY_DOWN, app.KEY_RIGHT)
        self.assertEqual(a.menu_title(), ("Devices › ", "Phone"))
        self.assertEqual([label for _, label, _ in a.menu_items()],
                         ["Connect", "Forget this device"])
        self.assertEqual(self.footer(), a.t("link_off_hint"))
        self.press(app.KEY_RIGHT)                    # → again does nothing there
        self.assertEqual(a.menu_title()[1], "Phone")
        self.press(app.KEY_DOWN)
        self.assertEqual(self.footer(), a.t("forget_hint"))
        # Back to the list, on the same device: Esc, ← (Z too) or Backspace.
        for code in (app.KEY_ESC, app.KEY_LEFT, 44, app.KEY_BACKSPACE):
            self.assertEqual(a.menu_title()[1], "Phone", code)
            self.press(code)
            self.assertEqual((a.menu_page(), a.menu_items()[a.menu_index][1]),
                             ("connection", "Phone"), code)
            self.press(46, app.KEY_DOWN)             # C: → on the menu
        self.press(app.KEY_UP, app.KEY_ENTER)
        self.assertEqual((a.daemon.commands(), a.screen),
                         ([{"cmd": "connect", "addr": self.TEL["addr"]}], "main"))
        self.open(dict(self.PC, state="connected"), self.TEL)
        self.press(app.KEY_RIGHT)
        self.assertEqual([label for _, label, _ in a.menu_items()],
                         ["Disconnect", "Forget this device"])
        self.assertEqual(self.footer(), a.t("link_on_hint"))
        self.press(app.KEY_ENTER)
        self.assertEqual((a.daemon.commands(), a.screen), ([{"cmd": "disconnect"}], "main"))

    def test_left_and_right_on_the_list(self):
        a = self.a
        self.open(self.PC, self.TEL)
        self.press(app.KEY_LEFT)
        self.assertEqual((a.menu_page(), a.menu_index, a.daemon.sent), ("connection", 0, []))
        a.menu_key = "bt"
        with mock.patch.object(app, "save_settings") as save:
            self.press(app.KEY_LEFT, app.KEY_RIGHT)
        self.assertEqual((a.menu_key, a.daemon.sent), ("bt", []))
        save.assert_not_called()

    def test_forget(self):
        a = self.a
        self.open(dict(self.PC, state="connected"), self.TEL, self.TAB)
        self.press(app.KEY_DOWN, app.KEY_RIGHT, app.KEY_DOWN, app.KEY_ENTER)
        self.assertEqual(a.daemon.commands(), [{"cmd": "forget", "addr": self.TEL["addr"]}])
        # In the list, where it goes away. It did not hear of it: its own
        # entry, which no longer works, has to be removed by hand.
        self.assertEqual((a.screen, a.menu_page()), ("menu", "connection"))
        self.assertEqual(a.toast, "Forgotten. Remove AirKeys Zero on Phone too")
        feed_status(a, **devices_status(dict(self.PC, state="connected"), self.TAB))
        self.assertEqual(a.menu_items()[a.menu_index][1], "DESKTOP-PC")
        a.daemon.sent.clear()
        self.press(app.KEY_RIGHT, app.KEY_DOWN, app.KEY_ENTER)      # the connected one hears it
        self.assertEqual(a.daemon.commands(), [{"cmd": "forget", "addr": self.PC["addr"]}])
        self.assertEqual(a.toast, "Forgotten: DESKTOP-PC")
        # The last one: the list leads to pairing.
        feed_status(a, **devices_status())
        self.assertEqual(a.menu_items()[a.menu_index], ("devices", a.t("dev_none"), ""))

    def test_the_selection_follows_the_device(self):
        a = self.a
        self.open(dict(self.PC, state="connected"), self.TEL, self.TAB)
        self.press(app.KEY_DOWN, app.KEY_DOWN)
        self.assertEqual((a.menu_index, a.menu_items()[a.menu_index][1]), (2, "Tablet"))
        # It connects by itself and goes first: still the one selected.
        feed_status(a, **devices_status(dict(self.TAB, state="connected"), self.PC, self.TEL))
        self.assertEqual((a.menu_index, a.menu_items()[a.menu_index][1]), (0, "Tablet"))
        self.press(app.KEY_DOWN, app.KEY_DOWN)
        self.assertEqual((a.menu_index, a.menu_items()[a.menu_index][1]), (2, "Phone"))
        # It goes away: the first one, never an index past the end.
        feed_status(a, **devices_status(dict(self.TAB, state="connected"), self.PC))
        self.assertEqual((a.menu_index, a.menu_items()[a.menu_index][1]), (0, "Tablet"))

    def test_a_device_that_goes_away_takes_its_page_with_it(self):
        # Never another device's page: Enter there would forget that one.
        for row in (0, 1):
            a = self.a
            self.open(dict(self.PC, state="connected"), self.TEL)
            self.press(app.KEY_DOWN, app.KEY_RIGHT)
            a.menu_index = row
            feed_status(a, **devices_status(dict(self.PC, state="connected")))
            d = RecordingDraw()
            a.render_menu(d)                         # (as the next frame does)
            self.assertEqual((a.menu_page(), a.menu_index), ("connection", 0), row)
            self.assertIn("DESKTOP-PC", d.texts)
            self.assertNotIn(a.t("m_forget"), d.texts)
            a.menu_index = 1
            # The same when the key comes before any frame.
            feed_status(a, **devices_status(dict(self.PC, state="connected"), self.TEL))
            a.menu_key = "forget:" + self.TEL["addr"]
            feed_status(a, **devices_status(dict(self.PC, state="connected")))
            a.daemon.sent.clear()
            self.press(app.KEY_DOWN)
            self.assertEqual((a.menu_key, a.daemon.commands()), ("bt", []), row)
            a.screen = "main"

    def test_airkeysd_gone_with_the_page_open(self):
        a = self.a
        self.open(dict(self.PC, state="connected"), self.TEL)
        self.press(app.KEY_RIGHT, app.KEY_DOWN)
        a.drop_daemon()
        self.assertEqual(a.menu_items()[a.menu_index], ("devices", a.t("no_daemon"), ""))
        self.press(app.KEY_ENTER)                    # nothing to pair with either
        self.assertEqual((a.screen, a.toast), ("menu", a.t("no_daemon")))

    def test_without_devices_the_row_pairs(self):
        a = self.a
        self.open()
        self.assertEqual([k for k, _, _ in a.menu_items()], ["devices", "bt"])
        self.assertEqual(self.footer(), a.t("dev_none_hint"))
        self.press(app.KEY_ENTER)
        self.assertEqual(a.screen, "pair_os")
        self.press(app.KEY_ESC)                      # back to the page it came from
        self.assertEqual((a.screen, a.menu_page()), ("menu", "connection"))
        a.bt_probe = lambda: "needed"
        a.refresh_bt()
        a.status["error"] = SETUP_ERROR
        self.assertEqual(a.menu_items()[0][1], a.t("bt_needed"))
        self.press(app.KEY_ENTER)
        self.assertEqual((a.screen, a.setup_action), ("setup", "enable"))

    def test_bluetooth_in_the_way_of_a_connection(self):
        a = self.a
        for probe, change, screen, toast in (
                ("needed", {"error": SETUP_ERROR}, "setup", ""),
                ("stopped", {"adapter": None}, "menu", "no_service"),
                ("ready", {"error": app.BT_OFF}, "menu", "err_bt_off"),
                ("ready", {"error": app.BT_STUCK}, "menu", "err_bt_stuck")):
            a.bt_probe = lambda: probe
            self.open(self.PC, **change)
            self.press(app.KEY_ENTER)
            self.assertEqual((a.screen, a.toast, a.daemon.commands()),
                             (screen, toast and a.t(toast), []), probe)
            a.toast, a.screen = "", "main"

    def test_why_a_connection_did_not_work(self):
        a = self.a
        for why, text in (("away", "Phone does not answer: is it on and near?"),
                          ("refused", "Phone refused: open its Bluetooth settings"),
                          ("unpaired", "Phone is no longer paired: forget it and pair it again"),
                          ("something newer", "Could not connect to Phone"),
                          (["odd"], "Could not connect to Phone")):
            self.open(dict(self.PC, state="connected"), self.TEL)
            self.press(app.KEY_DOWN, app.KEY_ENTER)
            feed_status(a, **devices_status(dict(self.TEL, state="connecting"), self.PC))
            self.assertEqual(a.toast, "", why)
            failed = devices_status(self.TEL, self.PC, connect_failed={
                "addr": self.TEL["addr"], "name": "Phone", "why": why})
            feed_status(a, **failed)
            self.assertEqual(a.toast, text, why)
            a.toast = ""
            feed_status(a, **failed)                 # said once
            self.assertEqual(a.toast, "", why)
            # Asked for again, it fails again, at once: said again.
            self.open(**{"connect_failed": failed["connect_failed"], "devices": failed["devices"]})
            self.press(app.KEY_ENTER)
            feed_status(a, **failed)
            self.assertEqual(a.toast, text, why)
            a.toast = ""

    def test_only_the_device_asked_for(self):
        # A failure from before AirKeys was opened, of another device, or of
        # a connection given up since: nothing to say.
        a = self.a
        failed = {"addr": self.TEL["addr"], "name": "Phone", "why": "away"}
        feed_status(a, **devices_status(self.TEL, self.PC, connect_failed=failed))
        self.assertEqual(a.toast, "")
        self.open(self.TEL, self.PC)
        self.press(app.KEY_DOWN, app.KEY_ENTER)      # DESKTOP-PC
        feed_status(a, **devices_status(self.PC, self.TEL, connect_failed=failed))
        self.assertEqual(a.toast, "")
        self.assertEqual(a.wanted, self.PC["addr"])
        for cmd, kw in (("disconnect", {}), ("pair", {"on": True}), ("connect", {}),
                        ("forget", {"addr": self.PC["addr"]})):
            a.command("connect", addr=self.PC["addr"])
            a.command(cmd, **kw)
            self.assertIsNone(a.wanted, cmd)
        for cmd in ("status", "system", "type_stop"):
            a.command("connect", addr=self.PC["addr"])
            a.command(cmd)
            self.assertEqual(a.wanted, self.PC["addr"], cmd)
        feed_status(a, **devices_status(dict(self.PC, state="connected")))
        self.assertIsNone(a.wanted)                  # it connected

    def test_an_older_airkeysd(self):
        # No "devices" in its features: the connected or else last one, with
        # the commands it knows.
        a = self.a

        def open_page(**st):
            feed_status(a, **st)
            a.open_menu("connection")
            self.press(app.KEY_ENTER)
            a.daemon.sent.clear()

        open_page(state="connected", host="DESKTOP-PC", last_host="DESKTOP-PC", features=["type"])
        self.assertEqual(a.menu_items()[0][1:], ("DESKTOP-PC", "Connected"))
        self.press(app.KEY_ENTER)
        self.assertEqual((a.daemon.commands(), a.screen), ([{"cmd": "disconnect"}], "main"))
        open_page(state="idle", host=None, last_host="DESKTOP-PC")
        self.assertEqual(a.menu_items()[0][1:], ("DESKTOP-PC", ""))
        self.press(app.KEY_ENTER)
        self.assertEqual((a.daemon.commands(), a.screen), ([{"cmd": "connect"}], "main"))
        self.assertEqual(a.conn_line()[0], a.t("idle_known"))   # (it may not answer: no guess)
        open_page(state="idle", host=None, last_host="DESKTOP-PC")
        self.press(app.KEY_RIGHT)
        self.assertEqual(a.menu_title()[1], "DESKTOP-PC")
        self.press(app.KEY_DOWN, app.KEY_ENTER)
        self.assertEqual(a.daemon.commands(), [{"cmd": "forget"}])
        open_page(state="idle", host=None, last_host="DESKTOP-PC")
        self.press(app.KEY_RIGHT, app.KEY_DOWN)
        feed_status(a, state="connected", host="Phone", last_host="Phone")  # another one meanwhile
        self.assertEqual((a.menu_page(), a.menu_items()[a.menu_index][1]), ("connection", "Phone"))
        open_page(state="idle", host=None, last_host=None)
        self.assertEqual([k for k, _, _ in a.menu_items()], ["devices", "bt"])

    def test_odd_lists(self):
        # airkeysd sends none of this, but a status must never crash the app.
        a = self.a
        for listed in (None, {}, "x", 3, [None, 3, "x", [], {}], [{"addr": 3}, {"addr": ""}]):
            feed_status(a, **devices_status(devices=listed))
            self.assertEqual(a.devices(), [], listed)
        feed_status(a, **devices_status(devices=[
            {"addr": "A", "name": None, "state": "odd"}, {"addr": "A", "name": "again"},
            {"addr": "B", "name": " two\nlines ", "state": ["connected"]}]))
        self.assertEqual([(dev["id"], dev["name"], dev["state"]) for dev in a.devices()],
                         [("A", "PC", None), ("B", "two lines", None)])
        feed_status(a, **devices_status(*(device(n, "PC") for n in range(40))))
        self.assertEqual(len(a.devices()), ipc.MAX_DEVICES)
        for features in (None, "devices", {"devices": 1}):      # not a list: an old airkeysd
            feed_status(a, **devices_status(self.PC, features=features))
            self.assertIsNone(a.devices()[0]["addr"], features)

    def test_the_other_rows_for_the_last_device_still_work(self):
        # "PC system" changes the connected or else last one, as before.
        a = self.a
        feed_status(a, **devices_status(self.PC, self.TEL))
        a.open_menu("system")
        self.assertEqual(self.footer(), a.t("sys_for", "DESKTOP-PC"))
        a.daemon.sent.clear()
        self.press(app.KEY_RIGHT)
        self.assertEqual(a.daemon.commands(), [{"cmd": "system", "value": "android"}])

    def test_the_rows_as_drawn(self):
        a = self.a
        long = "LAPTOP-WORKSTATION-" * 2
        self.open(dict(device(1, long), state="connected"), dict(device(2, long)))
        fills = {}

        class Draw(RecordingDraw):
            def text(self, xy, text, font=None, fill=None):
                super().text(xy, text, font, fill)
                fills[text] = (xy[0], xy[0] + self.textlength(text), fill)

        a.render_menu(Draw())
        value = fills["Connected"]
        self.assertEqual(value[2], app.GREEN)
        names = sorted(ends for text, ends in fills.items() if text.startswith("LAPTOP"))
        self.assertEqual(len(names), 2)
        self.assertLess(min(end for _, end, _ in names), value[0])      # never over its value
        fills.clear()
        self.press(app.KEY_RIGHT)
        a.render_menu(Draw())
        self.assertEqual(fills["Forget this device"][2], app.RED)
        feed_status(a, **devices_status(dict(self.TEL, state="connecting")))
        fills.clear()
        a.render_menu(Draw())
        self.assertEqual(fills["Connecting…"][2], app.YELLOW)

    def test_a_toast_of_two_lines(self):
        a = self.a
        seven = [device(n, "PC-%d" % n) for n in range(7)]
        self.open(*seven)
        text = a.t("e_dev_unpaired", "LAPTOP-WORKSTATION-…")
        a.say(text)
        for index in range(8):                       # (seven devices and Bluetooth setup)
            a.menu_index = index
            d = RecordingDraw()
            a.render_menu(d)
            # One row less while it is up, and always the selected one.
            labels = [label for _, label, _ in a.menu_items() if label in d.texts]
            self.assertEqual(len(labels), app.MENU_ROWS - 1)
            self.assertIn(a.menu_items()[index][1], labels)
            self.assertIn(text, " ".join(d.texts))   # whole, its two lines in order
            (track, _), (thumb, _) = d.rects
            self.assertLessEqual(thumb[3], track[3])
        a.say("Short")
        d = RecordingDraw()
        a.render_menu(d)
        self.assertEqual(len([x for _, x, _ in a.menu_items() if x in d.texts]), app.MENU_ROWS)


class LetGoTest(unittest.TestCase):
    """After "Disconnect" no key calls the device again: airkeysd says so
    ("let_go"), and the main screen says what Enter and Esc do. Any key called
    it back, even the ones to leave AirKeys."""

    PC, TEL = device(1, "DESKTOP-PC"), device(2, "Phone")

    def setUp(self):
        self.a = a = make_app({"lang": "en", "layout": "us"})
        a.clock = self.clock = FakeClock()
        a.f_title = a.f_big = a.f_text = a.f_bold = a.f_small = a.f_mono = None
        a.hints_shown.add("pc_system")
        a.refresh_bt()
        self.connected()

    def connected(self):
        feed_status(self.a, **devices_status(dict(self.PC, state="connected"), self.TEL,
                                             let_go=False))

    def press(self, *codes):
        for code in codes:
            self.a.handle_key(code, DOWN)
            self.a.handle_key(code, UP)

    def drawn(self):
        d = DictationDraw()
        self.a.render_main(d)
        return d.texts

    def disconnect(self, mode="keyboard"):
        """In the menu, as the user does; airkeysd answers at once."""
        a = self.a
        self.connected()
        a.set_mode(mode)
        a.open_menu("connection")
        self.press(app.KEY_ENTER, app.KEY_ENTER)
        self.assertEqual(a.daemon.commands()[-1], {"cmd": "disconnect"})
        feed_status(a, **devices_status(self.PC, self.TEL, let_go=True))
        a.daemon.sent.clear()

    def test_the_main_screen_says_what_the_keys_do(self):
        a = self.a
        self.disconnect()
        self.assertEqual((a.screen, a.toast), ("main", ""))     # nothing covers the line
        self.assertEqual(a.conn_line(), ("Disconnected", app.MUTED))
        texts = self.drawn()
        self.assertIn("Enter connect · Esc menu", texts)
        self.assertIn(a.t("hint_kb"), texts)
        a.settings["voice"] = "en"
        self.assertNotIn(a.t("hint_kb_voice"), self.drawn())    # (nobody to dictate to)
        a.set_mode("mouse")
        texts = self.drawn()                                    # Esc is not "keyboard" now
        self.assertIn("Enter connect · Esc menu", texts)
        self.assertFalse({a.t("hint_mouse"), a.t("hint_mouse2")} & set(texts), texts)
        # A PC that went away by itself: as ever.
        a.set_mode("keyboard")
        feed_status(a, **devices_status(self.PC, self.TEL, let_go=False))
        self.assertEqual(a.conn_line()[0], a.t("idle_known"))
        self.assertNotIn("Enter connect · Esc menu", self.drawn())

    def test_enter_calls_it(self):
        a = self.a
        for mode in ("keyboard", "mouse"):
            self.disconnect(mode)
            self.press(app.KEY_ENTER)
            self.assertEqual(a.daemon.sent, [ipc.command("connect", addr=self.PC["addr"])], mode)
            self.assertEqual((a.screen, a.conn_line()[0]), ("main", "Connecting to DESKTOP-PC…"))
            # Why not, if it does not come: it was asked for.
            feed_status(a, **devices_status(self.PC, self.TEL, let_go=False, connect_failed={
                "addr": self.PC["addr"], "name": "DESKTOP-PC", "why": "away"}))
            self.assertEqual(a.toast, "DESKTOP-PC does not answer: is it on and near?")

    def test_esc_opens_the_menu(self):
        a = self.a
        for mode in ("keyboard", "mouse"):
            self.disconnect(mode)
            self.press(app.KEY_ESC)                             # its release closes nothing
            self.assertEqual((a.screen, a.menu_key, a.mode, a.daemon.sent),
                             ("menu", "pair", mode, []))
            self.press(app.KEY_ESC)
            self.assertEqual(a.screen, "main")

    def test_any_other_key_only_shows_the_line(self):
        a = self.a
        for mode in ("keyboard", "mouse"):
            self.disconnect(mode)
            a.typed = ""
            for code in (30, app.KEY_SPACE, 115, app.KEY_UP, 464):  # a, Space (a click), volume, ↑, Fn
                a.say("a toast")
                self.press(code)
                self.assertEqual((a.screen, a.typed, a.toast), ("main", "", ""), (mode, code))
                self.assertFalse([m for m in a.daemon.sent if any(m[1:])], (mode, code))
            a.daemon.sent.clear()                       # (the volume key's release)
            # Nor Enter and Esc with Ctrl or Alt: those are no "Enter" and "Esc".
            for mod in (app.KEY_LEFTCTRL, app.KEY_LEFTALT):
                a.handle_key(mod, DOWN)
                self.press(app.KEY_ENTER, app.KEY_ESC)
                a.handle_key(mod, UP)
            self.assertEqual((a.screen, a.daemon.commands()), ("main", []), mode)
            self.assertFalse([k for k in a.daemon.keyboards() if any(k[2:])], mode)

    def test_the_hotkeys_work_as_always(self):
        a = self.a
        self.disconnect()
        for code, check in ((app.KEY_M, lambda: a.mode == "mouse"),
                            (app.KEY_ESC, lambda: a.screen == "menu"),
                            (app.KEY_Q, lambda: not a.running)):
            for c in (app.KEY_LEFTCTRL, app.KEY_LEFTALT, code):
                a.handle_key(c, DOWN)
            for c in (code, app.KEY_LEFTALT, app.KEY_LEFTCTRL):
                a.handle_key(c, UP)
            self.assertTrue(check(), code)
            if code == app.KEY_ESC:
                # Held, Esc leaves AirKeys from the menu.
                a.handle_key(app.KEY_ESC, DOWN)
                self.clock.now += app.ESC_HOLD_EXIT
                a.esc_tick(self.clock.now)
                self.assertFalse(a.running)
                a.running, a.screen = True, "main"
                a.handle_key(app.KEY_ESC, UP)
        self.assertEqual(a.daemon.commands(), [])

    def test_the_key_that_lights_a_dark_screen_only_shows_it(self):
        a = self.a
        self.disconnect()
        a.backlight = mock.Mock(dark=False)
        for code in (app.KEY_ENTER, app.KEY_ESC):
            a.backlight.activity.return_value = True            # it was dark
            a.handle_key(code, DOWN)
            a.backlight.activity.return_value = False
            a.handle_key(code, UP)
            self.assertEqual((a.screen, a.daemon.sent), ("main", []), code)
        self.press(app.KEY_ENTER)                               # now it was read
        self.assertEqual(len(a.daemon.commands()), 1)

    def test_it_ends_when_a_device_connects(self):
        a = self.a
        self.disconnect()
        feed_status(a, **devices_status(dict(self.TEL, state="connected"), self.PC, let_go=False))
        self.assertEqual(a.conn_line(), ("Connected to Phone", app.GREEN))
        self.press(30, app.KEY_ENTER, app.KEY_ESC)              # keys like any others
        self.assertEqual(len([k for k in a.daemon.keyboards() if any(k)]), 3)
        self.assertEqual((a.screen, a.daemon.commands()), ("main", []))

    def test_something_wrong_comes_first(self):
        a = self.a
        self.disconnect()
        a.chip_need_pw = True                                   # (no restart by itself)
        for change, key in (({"error": "hid_listen"}, "err_hid_listen"),
                            ({"error": app.BT_STUCK}, "err_bt_stuck")):
            feed_status(a, **devices_status(self.PC, let_go=True, **change))
            self.assertEqual(a.conn_line()[0], a.t(key))
            self.assertNotIn(a.t("let_go_hint"), self.drawn())
        # Nobody remembered any more.
        feed_status(a, **devices_status(let_go=True))
        self.assertEqual(a.conn_line()[0], a.t("idle_new"))

    def test_an_airkeysd_before_0_3_1(self):
        # There any key calls it again, and the screen says so.
        a = self.a
        feed_status(a, state="connected", host="PC", last_host="PC", adapter="x")
        a.open_menu("connection")
        self.press(app.KEY_ENTER, app.KEY_ENTER)
        self.assertEqual(a.toast, a.t("disconnected"))
        feed_status(a, state="idle", last_host="PC", adapter="x")
        self.assertEqual(a.conn_line()[0], a.t("idle_known"))
        a.daemon.sent.clear()
        self.press(app.KEY_ENTER)
        self.assertTrue(any(any(k) for k in a.daemon.keyboards()))


class PairStageTest(unittest.TestCase):
    """The pairing screen follows the new device (the status' "pair_info"): it
    stayed on the steps although Windows said it was connected."""

    def setUp(self):
        self.a = make_app({"lang": "en", "layout": "us"})
        self.a.f_text = self.a.f_bold = self.a.f_small = None   # (RecordingDraw measures)
        feed_status(self.a, **devices_status(device(2, "Phone", "connected")))
        self.a.open_menu()
        self.press(app.KEY_ENTER, app.KEY_ENTER)
        self.assertEqual(self.a.screen, "pair")
        self.pairing()

    def press(self, *codes):
        for code in codes:
            self.a.handle_key(code, DOWN)
            self.a.handle_key(code, UP)

    def pairing(self, stage=None, name="DESKTOP-PC", **kw):
        info = stage and {"stage": stage, "addr": "AA:00:00:00:00:01", "name": name}
        feed_status(self.a, **devices_status(device(2, "Phone"), state="pairing",
                                             pair_info=info, **kw))

    def drawn(self):
        d = RecordingDraw()
        self.a.render_pair(d)
        return " ".join(d.texts)

    def test_the_steps_until_something_is_known(self):
        a = self.a
        text = self.drawn()
        for i in (1, 2, 3):
            self.assertIn(a.t("pair_linux_%d" % i), text)
        self.assertIn("Already on the PC's list? Remove it there first.", text)
        self.assertIn("Esc cancel", text)
        self.pairing("a newer stage")                # one this app does not know: the steps
        self.assertEqual(self.drawn(), text)
        for info in (3, [], {}, {"stage": None}, {"stage": ["paired"]}):
            feed_status(a, **devices_status(state="pairing", pair_info=info))
            self.assertIsNone(a.pair_info(), info)

    def test_every_stage(self):
        for stage, texts in (
                ("paired", ("Paired with DESKTOP-PC", "Opening the keyboard…")),
                ("opening", ("Paired with DESKTOP-PC", "Opening the keyboard…")),
                ("no_keyboard", ("DESKTOP-PC is paired, but its keyboard did not open",
                                 "Remove AirKeys Zero there and add it again.",
                                 "Restart its Bluetooth, or restart it.")),
                ("stale_pc", ("DESKTOP-PC has an old pairing of AirKeys Zero",
                              "Remove it there, then add it again.")),
                ("retry", ("Almost there: add AirKeys Zero again on DESKTOP-PC",))):
            self.pairing(stage, passkey="012345")
            self.assertEqual(self.a.screen, "pair", stage)
            text = self.drawn()
            for part in texts + ("Esc cancel", "Code: 012345"):
                self.assertIn(part, text, stage)
            self.assertNotIn("Settings > Bluetooth", text, stage)

    def test_the_stages_and_reasons_are_airkeysds(self):
        self.assertEqual(set(app.PAIR_STAGES), set(ipc.PAIR_STAGES))
        self.assertLessEqual(set(app.PAIRED_STAGES), set(ipc.PAIR_STAGES))
        self.assertEqual(set(app.CONNECT_ERRORS), set(ipc.FAILED_WHYS))
        for lang, table in i18n.TEXTS.items():
            keys = [k for stage in app.PAIR_STAGES.values() for k in stage[1:] if k]
            for key in keys + list(app.CONNECT_ERRORS.values()):
                self.assertIn(key, table, (lang, key))

    def test_it_connects(self):
        a = self.a
        self.pairing("paired")
        self.pairing("opening")
        feed_status(a, **devices_status(device(1, "DESKTOP-PC", "connected"), device(2, "Phone")))
        self.assertEqual((a.screen, a.toast), ("main", "Connected to DESKTOP-PC"))
        self.assertNotIn({"cmd": "pair", "on": False}, a.daemon.commands())

    def test_time_is_up_with_a_device_that_paired(self):
        a = self.a
        for stage, text in (("no_keyboard", "Time is up: not connected to DESKTOP-PC"),
                            ("opening", "Time is up: not connected to DESKTOP-PC"),
                            # (that one never paired: it is not in the list)
                            ("stale_pc", "Time is up: nothing connected"),
                            (None, "Time is up: nothing connected")):
            a.start_pair()
            self.pairing(stage)
            if stage:                                # airkeysd's timer came first
                feed_status(a, **devices_status(device(1, "DESKTOP-PC")))
            a.pair_started -= app.PAIR_SECONDS
            a.tick(0.01)
            self.assertEqual((a.screen, a.toast), ("menu", text), stage)
            self.assertEqual(a.daemon.commands()[-1], {"cmd": "pair", "on": False}, stage)
        a.start_pair()                               # nothing of it is left for the next time
        self.assertIsNone(a.pair_last)

    def test_esc_says_nothing(self):
        self.pairing("no_keyboard")
        self.press(app.KEY_ESC)
        self.assertEqual((self.a.screen, self.a.toast), ("menu", ""))


class PcLayoutTest(unittest.TestCase):
    """The PC keyboard's layout is asked once before pairing while it is only
    a guess: on a system without a language it was always English (US)."""

    def setUp(self):
        self.a = make_app()                          # (no settings file)
        self.a.settings["layout"] = "us"
        self.saved = []
        patch = mock.patch.object(app, "save_settings", lambda s: self.saved.append(dict(s)))
        patch.start()
        self.addCleanup(patch.stop)

    def press(self, *codes):
        for code in codes:
            self.a.handle_key(code, DOWN)
            self.a.handle_key(code, UP)

    def test_a_phones_question(self):
        a = self.a
        a.settings["lang"] = "en"
        a.f_bold = a.f_text = a.f_small = None
        for system, question in (("linux", "Which keyboard does that PC have?"),
                                 ("android", "Which keyboard layout does that phone use?")):
            a.open_pair_os()
            a.pair_os_index = app.SYSTEM_CHOICES.index(system)
            self.press(app.KEY_ENTER)
            d = RecordingDraw()
            a.render_pair_kb(d)
            self.assertEqual((a.screen, d.texts[1]), ("pair_kb", question))

    def test_asked_after_the_system(self):
        a = self.a
        a.open_menu()
        self.press(app.KEY_ENTER, app.KEY_DOWN, app.KEY_ENTER)      # Linux
        self.assertEqual((a.screen, a.pair_kb_index), ("pair_kb", 1))   # the current one
        self.assertEqual((a.daemon.commands(), self.saved), ([], []))
        self.press(app.KEY_UP, app.KEY_ENTER)
        self.assertEqual(a.screen, "pair")
        self.assertEqual(a.daemon.commands(), [{"cmd": "pair", "on": True, "system": "linux"}])
        self.assertEqual((a.settings["layout"], a.kb.layout), ("es", "es"))
        self.assertEqual([s["layout"] for s in self.saved], ["es"])
        self.assertIn("pc_layout", app.load_hints(a.hints_file))
        self.press(app.KEY_ESC)
        a.open_menu()
        self.press(app.KEY_ENTER, app.KEY_ENTER)     # once
        self.assertEqual(a.screen, "pair")
        # Nor on the next start, even if the settings could not be saved.
        self.assertFalse(make_app(hints_file=a.hints_file).ask_layout())

    def test_esc_goes_back_to_the_system(self):
        a = self.a
        a.open_menu()
        self.press(app.KEY_ENTER, app.KEY_DOWN, app.KEY_ENTER, app.KEY_UP)
        for code in (app.KEY_ESC, app.KEY_BACKSPACE):
            self.assertEqual(a.screen, "pair_kb", code)
            self.press(code)
            self.assertEqual((a.screen, a.pair_os_index), ("pair_os", 1), code)
            self.press(app.KEY_ENTER)
            self.assertEqual(a.pair_kb_index, 1, code)       # again the current one
        self.assertEqual((a.daemon.commands(), self.saved, a.settings["layout"]), ([], [], "us"))
        self.assertNotIn("pc_layout", a.hints_shown)

    def test_the_keys_of_the_question(self):
        a = self.a
        a.open_menu()
        self.press(app.KEY_ENTER, app.KEY_ENTER)
        a.handle_key(app.KEY_ENTER, REPEAT)          # held: it answers nothing
        self.assertEqual(a.screen, "pair_kb")
        for code, index in ((45, 0), (45, 1), (33, 0), (33, 1), (46, 0), (44, 1),
                            (app.KEY_UP, 0), (app.KEY_LEFT, 1), (app.KEY_RIGHT, 0)):
            self.press(code)                         # X down, F up, C right, Z left
            self.assertEqual(a.pair_kb_index, index, code)
        self.press(app.KEY_SPACE)
        self.assertEqual((a.screen, a.settings["layout"]), ("pair", "es"))

    def test_changing_it_in_the_menu_is_choosing_it(self):
        a = self.a
        self.assertTrue(a.ask_layout())
        a.open_menu("lang")
        self.press(app.KEY_RIGHT)                    # another setting, saved: not a choice
        self.assertTrue(a.ask_layout())
        a.open_menu("layout")
        self.press(app.KEY_RIGHT)
        self.assertFalse(a.ask_layout())
        a.open_menu()
        self.press(app.KEY_ENTER, app.KEY_ENTER)
        self.assertEqual(a.screen, "pair")

    def test_not_asked_with_a_settings_file(self):
        # An update from 0.3.0: whoever used it chose, or had it right.
        self.assertFalse(make_app({"lang": "en"}).ask_layout())

    def test_what_is_drawn(self):
        a = self.a
        a.settings["lang"] = "en"
        a.f_text = a.f_bold = a.f_small = None       # (no fonts: RecordingDraw measures)
        a.open_pair_os()
        d = RecordingDraw()
        a.render_pair_os(d)
        self.assertIn(a.t("os_hint_next"), d.texts)  # Enter does not pair yet
        self.press(app.KEY_ENTER)
        d = RecordingDraw()
        a.render_pair_kb(d)
        for text in ("Which keyboard does that PC have?", "Spanish (Spain)", "English (US)",
                     "You can change it later in Menu > PC keyboard.", a.t("os_hint")):
            self.assertIn(text, d.texts)
        a.hint_done("pc_layout")
        d = RecordingDraw()
        a.render_pair_os(d)
        self.assertIn(a.t("os_hint"), d.texts)


class SystemHintTest(unittest.TestCase):
    """PCs paired before 0.2.0 count as Windows: one hint says where to change it."""

    def setUp(self):
        self.a = make_app({"lang": "en"})
        self.hint = self.a.t("sys_hint")

    def test_shown_once_when_it_can_be_seen(self):
        a = self.a
        feed_status(a, **OLD_PC)
        self.assertTrue(a.has_notice("pc_system"))
        a.backlight.saved = 50                       # screen dark: it waits
        a.notice_tick(100.0)
        self.assertEqual(a.toast, "")
        self.assertEqual(a.backlight.saved, 50)      # and never wakes the screen
        a.backlight.saved = None
        for screen in ("pair", "pair_os", "pair_kb", "setup"):  # no toasts drawn there
            a.screen = screen
            a.notice_tick(101.0)
            self.assertEqual(a.toast, "", screen)
        a.screen = "main"
        a.notice_tick(102.0)
        self.assertEqual(a.toast, self.hint)
        a.notice_tick(102.0 + app.NOTICE_SECONDS - 0.5)
        self.assertNotIn("pc_system", a.hints_shown)
        a.notice_tick(102.0 + app.NOTICE_SECONDS)
        self.assertIn("pc_system", a.hints_shown)
        self.assertFalse(a.has_notice("pc_system"))
        self.assertEqual(app.load_hints(a.hints_file), {"pc_system"})
        feed_status(a, **OLD_PC)                     # later statuses: not again
        self.assertFalse(a.has_notice("pc_system"))
        b = make_app(hints_file=a.hints_file)        # nor on the next start
        feed_status(b, **OLD_PC)
        self.assertFalse(b.has_notice("pc_system"))

    def test_covered_by_another_toast_is_shown_again(self):
        a = self.a
        feed_status(a, **OLD_PC)
        a.screen = "menu"
        a.notice_tick(0.0)
        self.assertEqual(a.toast, self.hint)
        a.say(a.t("disconnected"))                   # e.g. Disconnect, 1 s later
        a.notice_tick(1.0)
        self.assertEqual(a.toast, a.t("disconnected"))
        a.notice_tick(10.0)                          # still that toast: waits
        self.assertNotIn("pc_system", a.hints_shown)
        a.toast = ""                                 # it expired
        a.notice_tick(11.0)
        self.assertEqual(a.toast, self.hint)
        a.notice_tick(11.0 + app.NOTICE_SECONDS)
        self.assertIn("pc_system", a.hints_shown)
        a.toast = ""
        a.notice_tick(30.0)
        self.assertEqual(a.toast, "")                # exactly once

    def test_screen_change_or_dark_while_shown(self):
        a = self.a
        feed_status(a, **OLD_PC)
        a.notice_tick(0.0)
        a.screen = "pair_os"
        a.notice_tick(1.0)
        self.assertEqual(a.toast, "")
        a.screen = "main"
        a.notice_tick(2.0)
        self.assertEqual(a.toast, self.hint)
        a.backlight.saved = 50
        a.notice_tick(3.0)
        self.assertEqual(a.toast, "")
        self.assertNotIn("pc_system", a.hints_shown)
        a.backlight.saved = None
        a.notice_tick(4.0)
        a.notice_tick(4.0 + app.NOTICE_SECONDS)
        self.assertIn("pc_system", a.hints_shown)

    def test_tick_shows_it(self):
        a = self.a
        feed_status(a, **OLD_PC)
        a.tick(0.01)
        self.assertEqual(a.toast, self.hint)

    def test_not_needed(self):
        for st in (dict(OLD_PC, system="linux"), dict(OLD_PC, system=None, last_host=None),
                   {"state": "idle", "last_host": "PC"}):
            a = make_app()
            feed_status(a, **st)
            self.assertFalse(a.has_notice("pc_system"), st)

    def test_pairing_a_pc_makes_it_unneeded(self):
        a = self.a
        feed_status(a, **OLD_PC)
        a.open_menu()
        a.handle_key(app.KEY_ENTER, DOWN)
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertFalse(a.has_notice("pc_system"))
        self.assertIn("pc_system", app.load_hints(a.hints_file))

    def test_changing_the_row_drops_it_from_the_screen(self):
        a = self.a
        feed_status(a, **OLD_PC)
        a.screen = "menu"
        a.notice_tick(0.0)
        a.menu_key = "system"
        a.handle_key(app.KEY_RIGHT, DOWN)
        self.assertEqual(a.toast, "")
        self.assertFalse(a.has_notice("pc_system"))
        self.assertIn("pc_system", a.hints_shown)

    def test_hints_file(self):
        path = self.a.hints_file
        for content in ("not json", "[]", '{"shown": 3}', '{"shown": ["a", 3, null]}'):
            with open(path, "w") as f:
                f.write(content)
            self.assertLessEqual(app.load_hints(path), {"a"}, content)
        os.remove(path)
        self.assertEqual(app.load_hints(path), set())
        app.save_hints(path, {"b", "a"})
        with open(path) as f:
            self.assertEqual(json.load(f), {"shown": ["a", "b"]})


# ------------------------------------------------------------ updates (0.2.0)
def next_patch(version):
    """The next patch release after `version` ("0.2.1" -> "0.2.2"): a newer
    version whatever this one is, so the tests outlive version bumps."""
    major, minor, patch = re.match(r"(\d+)\.(\d+)\.(\d+)", version).groups()
    return "%s.%s.%d" % (major, minor, int(patch) + 1)


NEW = next_patch(__version__)
OFFER = {"version": NEW, "url": store.URL_PINS[0].format(v=NEW, a="all"), "sha256": "a" * 64, "size": 61540}


def available(version=NEW):
    return {"result": "available", "installed": __version__,
            "offer": dict(OFFER, version=version, url=store.URL_PINS[0].format(v=version, a="all"))}


CURRENT = {"result": "current", "offer": None, "installed": __version__}
OFFLINE = {"result": "offline", "offer": None, "installed": __version__}


class ScriptedUpdates:
    """The update backend, scripted: check() answers, install() runs steps.
    An install step is a result code, or (events, code) to send first."""

    disabled, first_delay, needs_route = False, 20, True

    def __init__(self, checks=(), installs=()):
        self.checks, self.installs = list(checks), list(installs)
        self.check_calls, self.install_calls = 0, []

    def check(self):
        self.check_calls += 1
        return self.checks.pop(0)

    def install(self, version, secret, events, cancel):
        self.install_calls.append((version, secret.take() if secret else None))
        self.cancel = cancel
        step = self.installs.pop(0)
        if isinstance(step, tuple):
            for event in step[0]:
                events(*event)
            step = step[1]
        return step


class HeldTask:
    """A job that only ends when the test says so."""

    def __init__(self, fn):
        self.fn, self.done, self.result = fn, False, None

    def finish(self):
        self.result, self.done = self.fn(), True


def upd_app(checks=(), installs=(), settings=None, **kw):
    a = make_app(dict({"lang": "en"}, **(settings or {})), **kw)
    a.upd = ScriptedUpdates(checks, installs)
    return a


def offered_app(**kw):
    """An app that already knows of NEW (notice seen), menu open."""
    a = upd_app(update_state={"offered": dict(OFFER), "notified": NEW}, **kw)
    a.open_menu()
    return a


class UpdateMenuTest(unittest.TestCase):
    def keys(self, a):
        """The main menu's rows (where "Update to X" shows)."""
        return [k for k, _, _ in a.page_items(None)]

    def test_rows(self):
        a = upd_app()
        keys = self.keys(a)
        self.assertEqual(keys[0], "pair")
        self.assertEqual(keys[-1], "exit")
        self.assertEqual({k: v for k, _, v in a.page_items("general")}["updates"], "Auto")
        a.set_offer(dict(OFFER))
        self.assertEqual(self.keys(a)[:2], ["update", "pair"])
        self.assertEqual(a.menu_items()[0][1], "Update to " + NEW)
        self.assertEqual(self.keys(a)[-1], "exit")

    def test_footer_on_the_updates_row(self):
        a = upd_app()
        self.assertEqual(a.menu_footer(None, "updates"), (a.t("upd_row_hint"), app.FAINT))
        self.assertEqual(a.menu_footer(None, "lang")[0], a.t("menu_hint"))
        self.assertEqual(a.menu_footer(None, "pair")[0], a.t("menu_hint_root"))   # no ←→ there

    def test_switch_off_and_on(self):
        a = offered_app()
        a.open_menu("updates")
        with mock.patch.object(app, "save_settings") as save:
            a.handle_key(app.KEY_RIGHT, DOWN)
        save.assert_called_once()
        self.assertEqual(a.settings["updates"], "off")
        self.assertIsNone(a.upd_offer)              # no badge, no row
        self.assertNotIn("update", self.keys(a))
        self.assertEqual(updater.load_state(a.upd_file)["offered"], OFFER)    # (kept, hidden)
        self.assertEqual(a.toast, a.t("upd_auto_off"))
        self.assertEqual(a.menu_key, "updates")
        before = a.upd_next_check
        with mock.patch.object(app, "save_settings"):
            a.handle_key(app.KEY_LEFT, DOWN)
        self.assertEqual(a.settings["updates"], "auto")
        self.assertEqual(a.toast, a.t("upd_auto_on"))
        self.assertEqual(a.upd_offer, OFFER)        # back at once, no check needed
        self.assertEqual(self.keys(a)[0], "update")
        self.assertEqual(a.menu_key, "updates")
        self.assertLess(a.upd_next_check, before)  # looks again soon (if a check is due)

    def test_off_and_on_after_a_recent_check(self):
        # The last check was a minute ago: Auto must not wait a day to show
        # the version it found (and needs no new check to do so).
        a = upd_app(update_state={"offered": dict(OFFER), "notified": NEW,
                                  "last_ok": time.time() - 60, "last_attempt": time.time() - 60})
        a.open_menu("updates")
        with mock.patch.object(app, "save_settings"):
            a.handle_key(app.KEY_RIGHT, DOWN)        # Off
            a.handle_key(app.KEY_RIGHT, DOWN)        # Auto
        self.assertEqual(a.upd_offer, OFFER)
        a.upd_next_check = 0.0
        a.tick(0.01)
        self.assertEqual(a.upd.check_calls, 0)       # not due: no network for it

    def test_offer_hidden_while_off_across_restarts(self):
        st = {"offered": dict(OFFER), "notified": None}
        a = upd_app(update_state=st, settings={"updates": "off"})
        self.assertIsNone(a.upd_offer)
        self.assertFalse(a.has_notice("update"))
        self.assertEqual(updater.load_state(a.upd_file)["offered"], OFFER)
        a.open_menu("updates")
        with mock.patch.object(app, "save_settings"):
            a.handle_key(app.KEY_RIGHT, DOWN)        # Auto
        self.assertEqual(a.upd_offer, OFFER)
        self.assertTrue(a.has_notice("update"))      # never seen yet

    def test_found_by_hand_while_off_then_auto(self):
        a = upd_app([available()], settings={"updates": "off"})
        a.open_menu("updates")
        a.handle_key(app.KEY_ENTER, DOWN)
        a.tick(0.01)
        self.assertIsNone(updater.load_state(a.upd_file)["offered"])
        a.open_menu("updates")                       # (the found row was selected)
        with mock.patch.object(app, "save_settings"):
            a.handle_key(app.KEY_RIGHT, DOWN)        # Auto: now it is kept
        self.assertEqual(updater.load_state(a.upd_file)["offered"]["version"], NEW)

    def test_no_arrows_around_the_checking_value(self):
        a = upd_app([CURRENT])
        a.f_text = a.f_bold = a.f_small = None       # (no fonts: RecordingDraw measures)
        a.upd_spawn = HeldTask
        a.open_menu("updates")
        d = RecordingDraw()
        a.render_menu(d)
        self.assertIn("‹ Auto ›", d.texts)
        a.handle_key(app.KEY_ENTER, DOWN)
        d = RecordingDraw()
        a.render_menu(d)
        self.assertIn(app.CHECKING, d.texts)
        self.assertNotIn("‹ %s ›" % app.CHECKING, d.texts)

    def test_check_now(self):
        cases = [(available(), "upd_found", (NEW,)), (CURRENT, "upd_none", (__version__,)),
                 (OFFLINE, "upd_offline", ()), ({"result": "error"}, "upd_failed", ()),
                 (None, "upd_failed", ())]
        for res, key, args in cases:
            a = upd_app([res])
            a.open_menu("updates")
            a.handle_key(app.KEY_ENTER, DOWN)
            self.assertEqual(a.upd.check_calls, 1)
            self.assertEqual(a.toast, a.t("upd_checking"))
            with mock.patch.object(updater, "log"):
                a.tick(0.01)
            self.assertEqual(a.toast, a.t(key, *args), res)
            st = updater.load_state(a.upd_file)
            self.assertIsNotNone(st["last_attempt"])
            self.assertEqual(st["last_ok"] is not None, key in ("upd_found", "upd_none"), res)
        # Found: the new row is selected, and no one-time notice is needed.
        a = upd_app([available()])
        a.open_menu("updates")
        a.handle_key(app.KEY_ENTER, DOWN)
        a.tick(0.01)
        self.assertEqual((a.menu_key, a.menu_index), ("update", 0))
        self.assertIsNone(a.menu_page())            # from General to the main menu
        self.assertFalse(a.has_notice("update"))
        self.assertEqual(updater.load_state(a.upd_file)["notified"], NEW)

    def test_value_while_checking(self):
        a = upd_app([CURRENT])
        a.upd_spawn = HeldTask
        a.open_menu("updates")
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual({k: v for k, _, v in a.menu_items()}["updates"], "…")
        a.handle_key(app.KEY_ENTER, DOWN)            # again: no second check
        a.upd_task.finish()
        a.tick(0.01)
        self.assertEqual(a.upd.check_calls, 1)
        self.assertEqual({k: v for k, _, v in a.menu_items()}["updates"], "Auto")

    def test_check_from_the_version_row(self):
        # Enter on Version really runs the check: meanwhile the row still
        # shows the version (the "…" is "Check for updates"'s). Up to date,
        # it stays on Version; a newer one goes to its row, as from there.
        for res, key, toast in ((CURRENT, "version", ("upd_none", __version__)),
                                (available(), "update", ("upd_found", NEW))):
            a = upd_app([res])
            a.upd_spawn = HeldTask
            a.open_menu("version")
            a.handle_key(app.KEY_ENTER, DOWN)
            self.assertEqual(a.toast, a.t("upd_checking"))
            values = {k: v for k, _, v in a.menu_items()}
            self.assertEqual((values["updates"], values["version"]), (app.CHECKING, __version__))
            a.upd_task.finish()
            a.tick(0.01)
            self.assertEqual((a.menu_key, a.toast), (key, a.t(*toast)))
            self.assertEqual(a.upd.check_calls, 1)

    def test_manual_check_while_off_is_for_this_session(self):
        a = upd_app([available()], settings={"updates": "off"})
        a.open_menu("updates")
        a.handle_key(app.KEY_ENTER, DOWN)
        a.tick(0.01)
        self.assertEqual(a.upd_offer["version"], NEW)
        self.assertIsNone(updater.load_state(a.upd_file)["offered"])
        b = make_app({"updates": "off"}, update_file=a.upd_file)
        self.assertIsNone(b.upd_offer)

    def test_removed_offer_never_selects_exit(self):
        a = offered_app(checks=[CURRENT])
        a.upd_spawn = HeldTask
        a.open_menu("updates")
        a.handle_key(app.KEY_ENTER, DOWN)            # check by hand...
        a.menu_key = "update"                        # ...and go up to "Update to"
        a.upd_task.finish()
        a.tick(0.01)                                 # no update after all: the row goes
        self.assertEqual(a.menu_items()[a.menu_index][0], "pair")
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertTrue(a.running)
        self.assertEqual(a.screen, "pair_os")

    def test_ctrl_alt_esc_still_opens_on_pair(self):
        a = offered_app()
        a.screen = "main"
        for code in (app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_ESC):
            a.handle_key(code, DOWN)
        for code in (app.KEY_ESC, app.KEY_LEFTALT, app.KEY_LEFTCTRL):
            a.handle_key(code, UP)
        self.assertEqual((a.menu_key, a.menu_index), ("pair", 1))
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(a.screen, "pair_os")


class AutoCheckTest(unittest.TestCase):
    def due_app(self, checks=(), **kw):
        a = upd_app(checks, **kw)
        a.upd_next_check = 0.0
        return a

    def test_first_check_waits_after_start(self):
        start = time.monotonic()
        a = make_app(schedule=True)
        self.assertGreaterEqual(a.upd_next_check, start + updater.FIRST_DELAY)
        a.upd = ScriptedUpdates([available()])
        a.tick(0.01)
        self.assertEqual(a.upd.check_calls, 0)
        a.upd_next_check = 0.0                       # 20 s later
        a.tick(0.01)
        self.assertEqual(a.upd.check_calls, 1)

    def test_due_check_runs(self):
        a = self.due_app([available()])
        a.tick(0.01)                                 # starts it (and its result comes next)
        self.assertEqual(a.upd.check_calls, 1)
        self.assertIsNotNone(updater.load_state(a.upd_file)["last_attempt"])
        a.tick(0.01)
        self.assertEqual(a.upd_offer["version"], NEW)
        self.assertTrue(a.has_notice("update"))
        self.assertEqual(updater.load_state(a.upd_file)["offered"]["version"], NEW)
        self.assertGreater(a.upd_next_check, time.monotonic() + updater.EVAL_EVERY - 60)

    def test_not_when(self):
        cases = [({"settings": {"updates": "off"}}, None), ({}, "mouse"), ({}, "pair"),
                 ({}, "setup"), ({}, "pair_os"), ({}, "update"),
                 ({"update_state": {"last_ok": time.time() - 60}}, None)]
        for kw, where in cases:
            a = self.due_app(**kw)
            if where == "mouse":
                a.set_mode("mouse")
            elif where:
                a.screen = where
            a.tick(0.01)
            self.assertEqual(a.upd.check_calls, 0, (kw, where))
        a = self.due_app()
        a.upd.disabled = True                        # AIRKEYS_UPDATE_TEST=none
        a.tick(0.01)
        self.assertEqual(a.upd.check_calls, 0)

    def test_no_network_yet(self):
        a = self.due_app([CURRENT])
        a.upd_route = lambda: False
        a.tick(0.01)
        self.assertEqual(a.upd.check_calls, 0)
        self.assertLess(a.upd_next_check, time.monotonic() + updater.NO_ROUTE_RETRY + 1)
        self.assertIsNone(updater.load_state(a.upd_file)["last_attempt"])

    def test_offline_retries_after_an_hour(self):
        a = self.due_app([OFFLINE])
        with mock.patch.object(updater, "log"):
            a.tick(0.01)
            a.tick(0.01)
        st = updater.load_state(a.upd_file)
        self.assertIsNone(st["last_ok"])
        self.assertEqual(a.toast, "")                # automatic: silent
        self.assertFalse(updater.due(st, time.time() + 60))
        self.assertTrue(updater.due(st, time.time() + updater.RETRY + 60))

    def test_late_result_after_switching_off_is_dropped(self):
        a = self.due_app([available()])
        a.upd_spawn = HeldTask
        a.tick(0.01)
        a.settings["updates"] = "off"
        a.upd_task.finish()
        a.tick(0.01)
        self.assertIsNone(a.upd_offer)
        self.assertFalse(a.has_notice("update"))

    def test_notice_once_per_version(self):
        a = self.due_app([available()])
        a.tick(0.01)
        a.tick(0.01)
        a.backlight.saved = 50                       # dark: it waits, and never wakes it
        a.notice_tick(100.0)
        self.assertEqual(a.toast, "")
        a.backlight.saved = None
        a.notice_tick(101.0)
        self.assertEqual(a.toast, a.t("upd_toast", NEW))
        self.assertIsNone(updater.load_state(a.upd_file)["notified"])
        a.notice_tick(101.0 + app.NOTICE_SECONDS)
        self.assertEqual(updater.load_state(a.upd_file)["notified"], NEW)
        # Next start: the badge and row, but no notice again.
        b = make_app(update_file=a.upd_file)
        self.assertEqual(b.upd_offer["version"], NEW)
        self.assertFalse(b.has_notice("update"))
        # A newer version: a new notice.
        newer = next_patch(NEW)
        b.upd = ScriptedUpdates([available(newer)])
        b.spawn_check(manual=False)
        b.tick(0.01)
        self.assertTrue(b.has_notice("update"))
        b.screen = "main"
        b.notice_tick(0.0)
        self.assertEqual(b.toast, b.t("upd_toast", newer))

    def test_notice_not_lost_on_other_screens_or_toasts(self):
        a = self.due_app([available()])
        a.tick(0.01)
        a.tick(0.01)
        for screen in ("pair", "setup", "pair_os", "pair_kb", "update"):
            a.screen = screen
            a.notice_tick(0.0)
            self.assertEqual(a.toast, "", screen)
        a.screen = "main"
        a.notice_tick(1.0)
        a.say(a.t("forgot"))                         # covered within a second
        a.notice_tick(2.0)
        a.toast = ""
        a.notice_tick(9.0)
        self.assertEqual(a.toast, a.t("upd_toast", NEW))
        a.notice_tick(9.0 + app.NOTICE_SECONDS)
        self.assertEqual(updater.load_state(a.upd_file)["notified"], NEW)

    def test_notice_in_the_menu_does_not_say_see_the_menu(self):
        a = self.due_app([available()])
        a.open_menu()
        a.tick(0.01)                                 # the check starts...
        a.tick(0.01)                                 # ...and its notice comes up
        self.assertEqual(a.toast, a.t("upd_found", NEW))
        a.notice_tick(time.monotonic() + app.NOTICE_SECONDS + 1)
        self.assertEqual(updater.load_state(a.upd_file)["notified"], NEW)

    def test_start_up(self):
        st = {"offered": dict(OFFER), "notified": None}
        a = make_app(update_state=st)
        self.assertEqual(a.upd_offer["version"], NEW)
        self.assertTrue(a.has_notice("update"))      # found while dark, never seen
        for stale in (dict(OFFER, version=__version__, url=store.URL_PINS[0].format(v=__version__, a="all")),
                      dict(OFFER, version="0.0.1", url=store.URL_PINS[0].format(v="0.0.1", a="all"))):
            a = make_app(update_state={"offered": stale})
            self.assertIsNone(a.upd_offer)
            self.assertIsNone(updater.load_state(a.upd_file)["offered"])
        a = make_app(update_state={"offered": dict(OFFER), "rejected": [NEW]})
        self.assertIsNone(a.upd_offer)

    def test_updated_marker(self):
        a = make_app(update_state={"updating_to": NEW})
        self.assertFalse(a.updated)
        self.assertIsNone(updater.load_state(a.upd_file)["updating_to"])
        env = {updater.UPDATED_ENV: "0.2.0", "OTHER": "1"}
        a.upd_startup(env)
        self.assertTrue(a.updated)
        self.assertEqual(env, {"OTHER": "1"})
        a = make_app(update_state={"updating_to": __version__})   # closed while installing
        self.assertTrue(a.updated)
        a.upd_startup({updater.UPDATED_ENV: "rm -rf /"})
        self.assertFalse(a.updated)


def next_minor(version):
    """The next minor release after `version` ("0.3.0" -> "0.4.0"): newer
    than this one, so the Store tests outlive version bumps."""
    major, minor = re.match(r"(\d+)\.(\d+)\.", version).groups()
    return "%s.%d.0" % (major, int(minor) + 1)


STORE_V = next_minor(__version__)


def store_only(version=STORE_V):
    """A newer release the Store offers at an address AirKeys does not pin."""
    return {"result": "store_only", "offer": None, "installed": __version__, "version": version}


class StoreOnlyTest(unittest.TestCase):
    """A newer release only the Store app may install: AirKeys says so (a
    toast or one-time notice, and a menu row with a hint), never offers
    Update now for it and never hands it to sudo."""

    def keys(self, a):
        """The main menu's rows (where "AirKeys X is in the Store" shows)."""
        return [k for k, _, _ in a.page_items(None)]

    def check_by_hand(self, a):
        a.open_menu("updates")
        a.handle_key(app.KEY_ENTER, DOWN)
        a.tick(0.01)

    def test_check_by_hand(self):
        a = upd_app([store_only()])
        self.check_by_hand(a)
        self.assertEqual(a.toast, "AirKeys %s: use the Store app" % STORE_V)
        self.assertIsNone(a.upd_offer)                   # no badge, no Update now
        self.assertNotIn("update", self.keys(a))
        self.assertEqual(self.keys(a)[0], "store")
        self.assertEqual(a.menu_items()[0][1:], ("AirKeys %s is in the Store" % STORE_V, ""))
        self.assertEqual(a.menu_key, "store")            # the row is selected
        self.assertEqual(a.menu_footer(None, "store"), (a.t("upd_store_hint"), app.MUTED))
        st = updater.load_state(a.upd_file)
        self.assertEqual((st["store_only"], st["store_notified"], st["offered"]), (STORE_V, STORE_V, None))
        self.assertIsNone(st["notified"])                # (that one is for offers)
        self.assertIsNotNone(st["last_ok"])
        self.assertFalse(a.has_notice("store"))          # seen: no notice needed
        # Enter on the row only repeats where to update; nothing is installed.
        a.toast = ""
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual((a.screen, a.toast), ("menu", a.t("upd_store_only", STORE_V)))
        self.assertEqual(a.upd.install_calls, [])
        for code in (app.KEY_LEFT, app.KEY_RIGHT):
            a.handle_key(code, DOWN)                     # not a value to change
        self.assertEqual(a.screen, "menu")
        self.assertEqual(a.upd.install_calls, [])

    def test_spanish(self):
        a = upd_app([store_only()], settings={"lang": "es"})
        self.check_by_hand(a)
        self.assertEqual(a.toast, "AirKeys %s: usa la app Store" % STORE_V)
        self.assertEqual(a.menu_items()[0][1], "AirKeys %s está en la Store" % STORE_V)
        self.assertEqual(a.menu_footer(None, "store")[0], "Actualízala desde la app Store.")

    def test_automatic_check_notice_once(self):
        a = upd_app([store_only()])
        a.upd_next_check = 0.0
        a.tick(0.01)                                     # the check starts...
        a.tick(0.01)                                     # ...and its notice comes up
        self.assertTrue(a.has_notice("store"))
        self.assertEqual(a.upd_store, STORE_V)
        self.assertEqual(a.toast, a.t("upd_store_only", STORE_V))
        self.assertIsNone(updater.load_state(a.upd_file)["store_notified"])
        a.notice_tick(time.monotonic() + app.NOTICE_SECONDS + 1)
        self.assertEqual(updater.load_state(a.upd_file)["store_notified"], STORE_V)
        self.assertIsNone(updater.load_state(a.upd_file)["notified"])
        # Next start: the menu row again, but no notice.
        b = make_app(update_file=a.upd_file)
        self.assertEqual(b.upd_store, STORE_V)
        self.assertIsNone(b.upd_offer)
        self.assertFalse(b.has_notice("store"))
        self.assertEqual([k for k, _, _ in b.menu_items()][0], "store")
        # The same answer again: still no notice; a newer one: a new notice.
        b.upd = ScriptedUpdates([store_only(), store_only(next_minor(STORE_V))])
        b.spawn_check(manual=False)
        b.tick(0.01)
        self.assertFalse(b.has_notice("store"))
        b.spawn_check(manual=False)
        b.tick(0.01)
        self.assertTrue(b.has_notice("store"))
        self.assertEqual(b.upd_store, next_minor(STORE_V))

    def test_replaces_an_offer_and_goes_away(self):
        # The Store now only has the new release (it keeps the newest one):
        # the old offer goes, and Update now is never shown for the new one.
        a = offered_app(checks=[store_only(), available("0.3.1"), store_only(), CURRENT])
        self.assertEqual(self.keys(a)[0], "update")
        self.check_by_hand(a)
        self.assertIsNone(a.upd_offer)
        self.assertEqual(self.keys(a)[0], "store")
        self.assertIsNone(updater.load_state(a.upd_file)["offered"])
        # A pinned release again: the offer, and the store row goes.
        self.check_by_hand(a)
        self.assertEqual(a.upd_offer["version"], "0.3.1")
        self.assertNotIn("store", self.keys(a))
        self.assertIsNone(updater.load_state(a.upd_file)["store_only"])
        # Up to date (e.g. updated from the Store app): no row at all.
        self.check_by_hand(a)
        self.check_by_hand(a)
        self.assertEqual(a.toast, a.t("upd_none", __version__))
        self.assertNotIn("store", self.keys(a))
        self.assertIsNone(updater.load_state(a.upd_file)["store_only"])

    def test_not_newer_is_up_to_date(self):
        a = upd_app([store_only(__version__)])
        self.check_by_hand(a)
        self.assertEqual(a.toast, a.t("upd_none", __version__))
        self.assertIsNone(a.upd_store)
        for stale in (__version__, "0.0.1", "../x"):
            b = make_app(update_state={"store_only": stale})
            self.assertIsNone(b.upd_store, stale)
            self.assertIsNone(updater.load_state(b.upd_file)["store_only"], stale)

    def test_update_now_finds_only_a_store_release(self):
        a = offered_app(checks=[store_only()], installs=["ok"])
        a.battery = 80
        a.open_menu("update")
        a.handle_key(app.KEY_ENTER, DOWN)                # the ask step
        with mock.patch.object(updater, "log"):
            a.handle_key(app.KEY_ENTER, DOWN)            # its own check first
            a.tick(0.01)
        self.assertEqual((a.upd_step, a.upd_msg, a.upd_hint),
                         ("error", "e_upd_gone", "upd_store_hint"))
        self.assertEqual(a.upd.install_calls, [])        # never sudo
        self.assertIsNone(a.upd_offer)
        st = updater.load_state(a.upd_file)
        self.assertNotIn(STORE_V, st["rejected"])
        self.assertIsNone(st["updating_to"])
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(a.screen, "menu")
        self.assertEqual(self.keys(a)[0], "store")

    def test_off_hides_it_and_auto_shows_it_again(self):
        a = upd_app([store_only()])
        self.check_by_hand(a)
        a.open_menu("updates")
        with mock.patch.object(app, "save_settings"):
            a.handle_key(app.KEY_RIGHT, DOWN)            # Off
        self.assertNotIn("store", self.keys(a))
        self.assertEqual(updater.load_state(a.upd_file)["store_only"], STORE_V)   # kept, hidden
        b = make_app({"updates": "off"}, update_file=a.upd_file)
        self.assertIsNone(b.upd_store)
        with mock.patch.object(app, "save_settings"):
            a.handle_key(app.KEY_LEFT, DOWN)             # Auto
        self.assertEqual(self.keys(a)[0], "store")
        # Found by hand while Off: for this session only, like an offer.
        c = upd_app([store_only()], settings={"updates": "off"})
        self.check_by_hand(c)
        self.assertEqual(c.upd_store, STORE_V)
        self.assertIsNone(updater.load_state(c.upd_file)["store_only"])
        # A late automatic answer after switching Off is dropped.
        d = upd_app([store_only()])
        d.upd_spawn = HeldTask
        d.spawn_check(manual=False)
        d.settings["updates"] = "off"
        d.upd_task.finish()
        d.tick(0.01)
        self.assertIsNone(d.upd_store)
        self.assertFalse(d.has_notice("store"))

    def test_unseen_notice_comes_back(self):
        # Found while the screen was dark and AirKeys was closed before it
        # was seen: the next start shows it (like an offer's notice).
        a = make_app(update_state={"store_only": STORE_V})
        self.assertEqual(a.upd_store, STORE_V)
        self.assertTrue(a.has_notice("store"))
        a = make_app(update_state={"store_only": STORE_V, "store_notified": STORE_V})
        self.assertFalse(a.has_notice("store"))
        # Off hides it; Auto brings back the row and the unseen notice.
        a = make_app(update_state={"store_only": STORE_V})
        a.open_menu("updates")
        with mock.patch.object(app, "save_settings"):
            a.handle_key(app.KEY_RIGHT, DOWN)            # Off
            self.assertFalse(a.has_notice("store"))
            a.handle_key(app.KEY_LEFT, DOWN)             # Auto
        self.assertEqual(a.upd_store, STORE_V)
        self.assertTrue(a.has_notice("store"))
        # Off at start: neither.
        a = make_app({"updates": "off"}, update_state={"store_only": STORE_V})
        self.assertIsNone(a.upd_store)
        self.assertFalse(a.has_notice("store"))

    def test_offer_and_store_notices_are_separate(self):
        # The same version seen as "only in the Store" and later offered
        # here (e.g. the Store fixed its address), or the other way round:
        # each kind of notice once.
        def see(a):
            now = time.monotonic()
            for _ in range(2):                           # shown, then seen
                now += app.NOTICE_SECONDS + 1
                a.notice_tick(now)
            a.toast = ""                                 # (its toast is over too)
        for checks, kinds in (([store_only(), available(STORE_V), store_only(), available(STORE_V)],
                               ("store", "update", None, None)),
                              ([available(STORE_V), store_only(), available(STORE_V), store_only()],
                               ("update", "store", None, None))):
            a = upd_app(checks)
            for kind in kinds:
                a.spawn_check(manual=False)
                a.tick(0.01)
                for name in ("update", "store"):
                    self.assertEqual(a.has_notice(name), name == kind, (checks, kind, name))
                see(a)
            st = updater.load_state(a.upd_file)
            self.assertEqual((st["notified"], st["store_notified"]), (STORE_V, STORE_V))


class UpdateFlowTest(unittest.TestCase):
    def ready(self, checks=(), installs=(), fresh=True, **kw):
        a = offered_app(checks=checks, installs=installs, **kw)
        if fresh:
            a.upd_state["last_ok"] = time.time() - 30
        a.battery = 80
        a.open_menu("update")
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual((a.screen, a.upd_step, a.upd_target), ("update", "ask", NEW))
        return a

    def type(self, a, *codes):
        for code in codes:
            a.handle_key(code, DOWN)
            a.handle_key(code, UP)

    def test_not_now(self):
        a = self.ready()
        a.handle_key(app.KEY_ESC, DOWN)
        self.assertEqual((a.screen, a.menu_key), ("menu", "update"))

    def test_keys_were_released_on_the_pc(self):
        a = offered_app()
        a.screen = "main"
        a.handle_key(30, DOWN)                       # "a" held on the PC
        a.open_menu("update")
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(a.daemon.keyboards()[-1], bytes(8))

    def test_happy_path_with_a_password(self):
        events = [("started", None), ("phase", "download"), ("pct", 40)]
        a = self.ready(installs=["password", (events, "ok")])
        a.handle_key(app.KEY_ENTER, DOWN)            # sudo -n: it wants a password
        self.assertEqual((a.upd_step, a.upd_stage), ("working", "install"))
        a.tick(0.01)
        self.assertEqual(a.upd_step, "password")
        self.assertEqual(a.upd.install_calls, [(NEW, None)])
        a.daemon.sent.clear()
        self.type(a, 25, 30, 31)                     # p a s: nothing reaches the PC
        self.assertEqual(a.daemon.sent, [])
        self.assertEqual(a.password, "pas")
        with mock.patch.object(app.os, "access", return_value=True), \
                mock.patch.object(a, "draw_now"):
            a.handle_key(app.KEY_ENTER, DOWN)
            self.assertEqual(a.password, "")
            self.assertEqual(a.upd.install_calls[-1], (NEW, "pas"))
            self.assertEqual((a.upd_phase, a.upd_pct, a.upd_started), ("download", 40, True))
            a.tick(0.01)
        self.assertFalse(a.running)
        self.assertEqual(a.restart_env[updater.UPDATED_ENV], __version__)
        self.assertEqual(a.upd_phase, "restart")
        st = updater.load_state(a.upd_file)
        self.assertIsNone(st["offered"])
        self.assertEqual(st["updating_to"], NEW)

    def test_passwordless_sudo(self):
        a = self.ready(installs=["ok"])
        with mock.patch.object(app.os, "access", return_value=True), \
                mock.patch.object(a, "draw_now"):
            a.handle_key(app.KEY_ENTER, DOWN)
            a.tick(0.01)
        self.assertFalse(a.running)
        self.assertIsNotNone(a.restart_env)

    def test_cannot_restart_itself(self):
        a = self.ready(installs=["ok"])
        with mock.patch.object(app.os, "access", return_value=False), \
                mock.patch.object(a, "draw_now"):
            a.handle_key(app.KEY_ENTER, DOWN)
            a.tick(0.01)
        self.assertEqual(a.upd_step, "done")
        self.assertTrue(a.running)
        self.assertIsNone(a.restart_env)
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertFalse(a.running)

    def test_wrong_password(self):
        a = self.ready(installs=["password", "badpass", "badpass", "ok"])
        a.handle_key(app.KEY_ENTER, DOWN)
        a.tick(0.01)
        for _ in range(2):
            self.type(a, 30)
            a.handle_key(app.KEY_ENTER, DOWN)
            a.tick(0.01)
            self.assertEqual((a.upd_step, a.upd_msg), ("password", "e_badpass"))
        self.type(a, 30)
        self.assertEqual(a.upd_msg, "")              # typing clears the message
        with mock.patch.object(app.os, "access", return_value=True), \
                mock.patch.object(a, "draw_now"):
            a.handle_key(app.KEY_ENTER, DOWN)
            a.tick(0.01)
        self.assertFalse(a.running)

    def test_three_wrong_passwords(self):
        a = self.ready(installs=["password", "badpass", "badpass", "badpass"])
        a.handle_key(app.KEY_ENTER, DOWN)
        a.tick(0.01)
        with mock.patch.object(updater, "log"):
            for _ in range(3):
                self.type(a, 30)
                a.handle_key(app.KEY_ENTER, DOWN)
                a.tick(0.01)
        self.assertEqual((a.upd_step, a.upd_msg), ("error", "e_badpass"))
        self.assertEqual(a.password, "")
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(a.screen, "menu")

    def test_esc_on_the_password_step(self):
        a = self.ready(installs=["password"])
        a.handle_key(app.KEY_ENTER, DOWN)
        a.tick(0.01)
        self.type(a, 30, 31)
        a.handle_key(app.KEY_ESC, DOWN)
        self.assertEqual((a.screen, a.password, a.toast), ("menu", "", a.t("upd_cancelled")))

    def test_its_own_check_first(self):
        a = self.ready(checks=[available()], installs=["password"], fresh=False)
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual((a.upd_stage, a.upd_phase), ("check", "check"))
        self.assertEqual(a.upd.check_calls, 1)
        a.tick(0.01)
        self.assertEqual(a.upd.install_calls, [(NEW, None)])
        self.assertEqual(a.toast, "")                # no "Update available" toast meanwhile

    def test_check_finds_a_newer_version(self):
        a = self.ready(checks=[available("0.2.2")], installs=["password"], fresh=False)
        a.handle_key(app.KEY_ENTER, DOWN)
        a.tick(0.01)
        self.assertEqual(a.upd.install_calls, [("0.2.2", None)])
        self.assertEqual(a.upd_target, "0.2.2")

    def test_check_says_no(self):
        for res, msg in ((CURRENT, "e_upd_gone"), (OFFLINE, "e_upd_offline"),
                         ({"result": "error"}, "e_upd_error")):
            a = self.ready(checks=[res], fresh=False)
            a.handle_key(app.KEY_ENTER, DOWN)
            with mock.patch.object(updater, "log"):
                a.tick(0.01)
            self.assertEqual((a.upd_step, a.upd_msg), ("error", msg), res)
            self.assertEqual(a.upd.install_calls, [])
        self.assertIsNotNone(a.upd_offer)            # (an error keeps the offer)

    def test_update_now_waits_for_a_running_check(self):
        a = self.ready(checks=[available()], installs=["password"], fresh=False)
        a.upd_spawn = HeldTask
        a.spawn_check(manual=False)                  # an automatic one is running
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(a.upd.check_calls, 0)       # no second job
        self.assertEqual((a.upd_step, a.upd_stage), ("working", "check"))
        a.upd_task.finish()
        a.upd_spawn = ImmediateTask
        a.tick(0.01)
        self.assertEqual(a.upd.check_calls, 1)
        self.assertEqual(a.upd.install_calls, [(NEW, None)])

    def test_esc_while_checking(self):
        a = self.ready(checks=[available()], fresh=False)
        a.upd_spawn = HeldTask
        a.handle_key(app.KEY_ENTER, DOWN)
        a.handle_key(app.KEY_ESC, DOWN)
        self.assertEqual((a.screen, a.toast), ("menu", a.t("upd_cancelled")))
        a.upd_task.finish()                          # its answer only updates the offer
        a.tick(0.01)
        self.assertEqual(a.screen, "menu")
        self.assertEqual(a.upd.install_calls, [])

    def test_esc_before_and_after_the_helper_starts(self):
        a = self.ready(installs=["cancelled"])
        a.upd_spawn = HeldTask
        a.handle_key(app.KEY_ENTER, DOWN)            # sudo running, helper not yet
        self.assertTrue(a.upd_cancellable())
        a.handle_key(app.KEY_ESC, DOWN)
        cancel = a.upd_cancel
        self.assertTrue(cancel.is_set())
        self.assertEqual(a.screen, "update")         # until sudo is really gone
        a.upd_task.finish()
        a.tick(0.01)
        self.assertEqual((a.screen, a.toast), ("menu", a.t("upd_cancelled")))
        # Esc while sudo was already answering "password needed": no prompt.
        a = self.ready(installs=["password"])
        a.upd_spawn = HeldTask
        a.handle_key(app.KEY_ENTER, DOWN)
        a.handle_key(app.KEY_ESC, DOWN)
        a.upd_task.finish()
        a.tick(0.01)
        self.assertEqual((a.screen, a.toast), ("menu", a.t("upd_cancelled")))
        # Once the helper runs (download, install), Esc does nothing.
        a = self.ready(installs=[([("started", None)], "install")])
        a.upd_spawn = HeldTask
        a.handle_key(app.KEY_ENTER, DOWN)
        a.upd_event("started", None)
        self.assertFalse(a.upd_cancellable())
        a.handle_key(app.KEY_ESC, DOWN)
        a.handle_key(app.KEY_BACKSPACE, DOWN)
        self.assertFalse(a.upd_cancel.is_set())
        self.assertEqual((a.screen, a.upd_step), ("update", "working"))

    def test_sigterm_during_the_install(self):
        a = self.ready(installs=["ok"])
        a.upd_spawn = HeldTask
        a.handle_key(app.KEY_ENTER, DOWN)
        a.upd_event("started", None)
        a.on_term()
        self.assertTrue(a.running)                   # waits for the install
        self.assertTrue(a.exit_after_update)
        a.upd_task.finish()
        a.tick(0.01)
        self.assertFalse(a.running)
        self.assertIsNone(a.restart_env)             # exits, no restart
        b = upd_app()
        b.on_term()                                  # otherwise: just quit
        self.assertFalse(b.running)

    def test_failures(self):
        for code in sorted(updater.ERROR_KEYS):
            if code in ("battery", "badpass"):
                continue
            a = self.ready(installs=[code])
            with mock.patch.object(updater, "log"):
                a.handle_key(app.KEY_ENTER, DOWN)
                a.tick(0.01)
            self.assertEqual((a.upd_step, a.upd_msg), ("error", updater.ERROR_KEYS[code]), code)
            self.assertEqual(a.upd_hint, updater.HINT_KEYS.get(code))
            self.assertNotEqual(a.t(a.upd_msg), a.upd_msg)
            st = updater.load_state(a.upd_file)
            self.assertEqual(NEW in st["rejected"], code == "verify", code)
            self.assertEqual(a.upd_offer is None, code in ("verify", "gone"), code)
            # Nothing is being installed any more: no "Updated to X" later.
            self.assertIsNone(st["updating_to"], code)

    def test_updating_to_only_while_an_install_may_finish(self):
        a = self.ready(installs=["password"])
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(updater.load_state(a.upd_file)["updating_to"], NEW)
        a.tick(0.01)                                 # sudo wants a password
        a.handle_key(app.KEY_ESC, DOWN)              # ...and the user gives up
        self.assertIsNone(updater.load_state(a.upd_file)["updating_to"])
        # The helper started and the app was closed: it stays (the next
        # start says "Updated to X" if the install finished meanwhile).
        a = self.ready(installs=["ok"])
        a.upd_spawn = HeldTask
        a.handle_key(app.KEY_ENTER, DOWN)
        a.upd_event("started", None)
        a.on_term()
        a.leave_update()                             # (not reachable by keys; still safe)
        self.assertEqual(updater.load_state(a.upd_file)["updating_to"], NEW)

    def test_progress_redraws_a_few_times_a_second(self):
        a = self.ready(installs=["ok"])
        a.upd_spawn = HeldTask
        a.handle_key(app.KEY_ENTER, DOWN)
        now = time.monotonic()
        a.dirty, a.last_frame = False, now
        a.upd_tick(now + 0.05)
        self.assertFalse(a.dirty)                    # just drawn: not yet
        a.upd_tick(now + app.WORKING_FRAME + 0.01)
        self.assertTrue(a.dirty)
        a.dirty = False
        a.upd_event("pct", 42)                       # news: drawn at once
        self.assertTrue(a.dirty)

    def test_one_bar_for_the_whole_update(self):
        # Update now right after a check: from sudo to the restart, the
        # overall bar only moves forward, and fills at the end.
        steps = [("started", None), ("phase", "check"), ("phase", "download"), ("pct", 0),
                 ("pct", 100), ("phase", "verify"), ("phase", "preparing"), ("installer", "dpkg"),
                 ("phase", "install"), ("pct", 5), ("pct", 50), ("pct", 95), ("pct", 100)]
        a = self.ready()
        a.clock = clock = FakeClock()
        seen, phases, creeping = [], [], []

        class Timed(ScriptedUpdates):
            def install(self, version, secret, events, cancel):
                for kind, value in steps:
                    clock.now += 0.4
                    events(kind, value)
                    phases.append(a.upd_phase)
                    seen.append(a.upd_progress.value(clock()))
                    clock.now += 0.4
                    seen.append(a.upd_progress.value(clock()))
                    if kind in ("started", "phase"):    # nothing real yet: it creeps
                        creeping.append((kind, value, seen[-1] > seen[-2]))
                return "ok"
        a.upd = Timed()
        a.upd_spawn = HeldTask
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(a.upd_phase, "auth")
        seen.append(a.upd_progress.value(clock()))
        self.assertEqual(seen[-1], dict((n, w) for n, w, _ in updater.PLAN)["check"])
        clock.now += 1.0
        seen.append(a.upd_progress.value(clock()))
        self.assertGreater(seen[-1], seen[-2])          # sudo thinking: it creeps
        with mock.patch.object(app.os, "access", return_value=True), \
                mock.patch.object(a, "draw_now"), mock.patch.object(updater, "log") as log:
            a.upd_task.finish()
            log.assert_any_call("installing with dpkg")
            a.tick(0.01)
        self.assertEqual(phases[:3], ["check", "check", "download"])
        self.assertEqual(phases[6:9], ["preparing", "preparing", "install"])
        # Every phase moves the bar on its own, the helper's check of the
        # Store too (its own slice, after sudo's).
        self.assertTrue(all(moved for _, _, moved in creeping), creeping)
        self.assertEqual(a.upd_phase, "restart")
        seen.append(a.upd_progress.value(clock()))
        self.assertEqual(seen, sorted(seen))
        self.assertEqual(seen[-1], 100.0)
        self.assertFalse(a.running)

    def test_bar_survives_the_password_step_and_restarts_with_a_new_attempt(self):
        a = self.ready(installs=["password", "install", "password"])
        a.clock = clock = FakeClock()
        a.handle_key(app.KEY_ENTER, DOWN)
        clock.now += 1.0
        before = a.upd_progress.value(clock())
        a.tick(0.01)
        self.assertEqual(a.upd_step, "password")
        self.type(a, 30)
        with mock.patch.object(updater, "log"):
            a.handle_key(app.KEY_ENTER, DOWN)            # auth again: not back to its start
            self.assertGreaterEqual(a.upd_progress.value(clock()), before)
            a.tick(0.01)
        self.assertEqual(a.upd_step, "error")
        a.handle_key(app.KEY_ENTER, DOWN)                # back to the menu
        a.open_menu("update")
        a.handle_key(app.KEY_ENTER, DOWN)
        a.handle_key(app.KEY_ENTER, DOWN)                # a new attempt
        self.assertEqual(a.upd_progress.value(clock()),
                         dict((n, w) for n, w, _ in updater.PLAN)["check"])

    def test_working_screen_shows_the_overall_percentage(self):
        a = self.ready(installs=["ok"])
        with_fonts(self, a)
        a.clock = clock = FakeClock()
        a.upd_spawn = HeldTask
        a.handle_key(app.KEY_ENTER, DOWN)
        a.upd_event("started", None)
        label = (app.W - 52, 82, app.W, 102)             # right of the bar
        bar = (10, 86, app.W - 52, 98)
        first = a.render()
        clock.now += 0.5
        a.upd_event("phase", "install")
        a.upd_event("pct", 60)
        second = a.render()
        self.assertNotEqual(first.crop(label).tobytes(), second.crop(label).tobytes())
        self.assertNotEqual(first.crop(bar).tobytes(), second.crop(bar).tobytes())
        self.assertEqual(int(a.upd_progress.value(clock())), 74)     # 37 + 63 * 60%

    def test_slow_hint_after_a_phase_runs_long(self):
        a = self.ready(installs=["ok"])
        with_fonts(self, a)
        a.clock = clock = FakeClock()
        a.upd_spawn = HeldTask
        a.handle_key(app.KEY_ENTER, DOWN)
        a.upd_event("started", None)
        a.upd_event("phase", "preparing")

        def slow_hint():
            keys = []
            with mock.patch.object(a, "t", side_effect=lambda key, *args: keys.append(key)
                                   or i18n.tr("en", key, *args)):
                a.render()
            self.assertIn("upd_ph_" + a.upd_phase, keys)
            return "upd_slow" in keys
        self.assertFalse(slow_hint())
        clock.now += 5
        self.assertFalse(slow_hint())
        clock.now += 60
        self.assertTrue(slow_hint())
        a.upd_event("phase", "install")                 # a new phase counts from its start
        self.assertFalse(slow_hint())
        self.assertEqual(i18n.tr("en", "upd_slow"), "This can take a minute; it is normal")
        self.assertEqual(i18n.tr("es", "upd_slow"), "Tarda un poco; es normal")

    def test_rejected_version_is_not_offered_again(self):
        a = self.ready(installs=["verify"])
        with mock.patch.object(updater, "log"):
            a.handle_key(app.KEY_ENTER, DOWN)
            a.tick(0.01)
        a.leave_update()
        a.upd.checks.append(available())
        a.check_now()
        a.tick(0.01)
        self.assertIsNone(a.upd_offer)
        # Still newer than this version: never "up to date", but (as the
        # error screen said) only for the Store app.
        self.assertEqual(a.toast, a.t("upd_store_only", NEW))
        self.assertEqual(a.upd_store, NEW)
        self.assertEqual([k for k, _, _ in a.menu_items()][0], "store")
        self.assertEqual(updater.load_state(a.upd_file)["store_only"], NEW)
        self.assertEqual(a.upd.install_calls[1:], [])            # nothing more for sudo
        # Its automatic check gives the one-time notice, once.
        b = upd_app([available()], update_state={"rejected": [NEW], "notified": NEW})
        b.spawn_check(manual=False)
        b.tick(0.01)
        self.assertEqual((b.upd_offer, b.upd_store), (None, NEW))
        self.assertTrue(b.has_notice("store"))
        # Update now's own check meets it: the Store app's hint, never sudo.
        c = offered_app(checks=[available(NEW)], installs=["ok"])
        c.upd_state["rejected"].append(NEW)
        c.battery = 80
        c.open_menu("update")
        c.handle_key(app.KEY_ENTER, DOWN)
        with mock.patch.object(updater, "log"):
            c.handle_key(app.KEY_ENTER, DOWN)
            c.tick(0.01)
        self.assertEqual((c.upd_step, c.upd_msg, c.upd_hint), ("error", "e_upd_gone", "upd_store_hint"))
        self.assertEqual(c.upd.install_calls, [])

    def test_battery(self):
        for level, charging, blocked in ((10, False, True), (10, True, False), (15, False, False),
                                         (None, False, False)):
            a = self.ready(installs=["password"])
            a.battery = level
            with mock.patch.object(app, "battery_percent", return_value=level), \
                    mock.patch.object(app, "battery_charging", return_value=charging), \
                    mock.patch.object(updater, "log"):
                a.handle_key(app.KEY_ENTER, DOWN)
            if blocked:
                self.assertEqual((a.upd_step, a.upd_msg), ("error", "e_upd_battery"))
                self.assertEqual(a.upd.install_calls, [])
            else:
                self.assertEqual(a.upd_step, "working", (level, charging))

    def test_progress_keeps_the_screen_on(self):
        a = self.ready(installs=["ok"])
        a.upd_spawn = HeldTask
        a.handle_key(app.KEY_ENTER, DOWN)
        a.backlight.last_input = 0
        a.tick(0.01)
        self.assertGreater(a.backlight.last_input, 0)

    def test_stop_sudo_on_exit(self):
        a = self.ready(installs=["cancelled"])
        a.upd_spawn = HeldTask
        a.handle_key(app.KEY_ENTER, DOWN)
        a.stop_sudo(wait=0.05)
        self.assertTrue(a.upd_cancel.is_set())
        a = self.ready(installs=["ok"])
        a.upd_spawn = HeldTask
        a.handle_key(app.KEY_ENTER, DOWN)
        a.upd_event("started", None)
        a.stop_sudo(wait=0.05)
        self.assertFalse(a.upd_cancel.is_set())     # started: left to finish


# --------------------------------------------- WiFi/BT coexistence (0.2.1)
class CoexBase(unittest.TestCase):
    """An app on a CardputerZero with its own WiFi chip: the coexistence
    view, the service's systemctl state and the off marker are the test's."""

    def setUp(self):
        self.hints = os.path.join(tempfile.mkdtemp(), "hints.json")
        _TMP_DIRS.append(os.path.dirname(self.hints))
        self.a = self.make()
        self.logs = []
        patcher = mock.patch.object(app, "log", lambda *a: self.logs.append(" ".join(map(str, a))))
        patcher.start()
        self.addCleanup(patcher.stop)

    def make(self):
        a = make_app({"lang": "en"}, hints_file=self.hints)
        a.clock = self.clock = FakeClock()
        self.view, self.unit, self.marked, self.bt = "on", "active", False, "ready"
        self.views = []
        a.coex_view_fn = lambda unit=None: self.views.append(self.view) or self.view
        a.coex_unit_fn = lambda: self.unit
        a.coex_marked = lambda: self.marked
        a.bt_probe = lambda: self.bt
        a.f_title = a.f_big = a.f_text = a.f_bold = a.f_small = a.f_mono = None   # RecordingDraw
        return a

    def helper(self, *results, view=None, marked=None):
        """bt_helper answering `results` in turn. While it runs, the view
        (and the off marker) become `view` (`marked`), as on the device."""
        answers = list(results)

        def run(action, password):
            if view is not None:
                self.view = view
            if marked is not None:
                self.marked = marked
            return answers.pop(0)

        self.a.bt_helper = mock.Mock(side_effect=run)
        return self.a.bt_helper

    def press(self, code):
        self.a.handle_key(code, DOWN)
        self.a.handle_key(code, UP)

    def wait(self, seconds):
        """Time passes as in the main loop (a tick every 50 ms)."""
        for _ in range(int(round(seconds / 0.05))):
            self.clock.now += 0.05
            self.a.tick(0.05)

    def keys(self):
        """The Devices page's rows (where "WiFi/BT coexistence" is)."""
        return [k for k, _, _ in self.a.page_items("connection")]

    def row(self):
        return {k: v for k, _, v in self.a.page_items("connection")}.get("coex")


class CoexInfoTest(CoexBase):
    """The one-time "WiFi/BT coexistence on" screen: AirKeys turned it on by
    itself (after the update), and says so once."""

    def test_shown_once_at_start(self):
        a = self.a
        a.status = {"state": "idle", "last_host": "PC"}
        a.start_screen()
        self.assertEqual(a.screen, "coex_info")
        self.assertNotIn("coex_info", a.hints_shown)         # not seen yet
        self.wait(app.COEX_INFO_PAUSE)
        self.press(app.KEY_ENTER)
        self.assertEqual(a.screen, "main")
        with open(self.hints) as f:
            self.assertIn("coex_info", json.load(f)["shown"])
        b = self.a = self.make()                               # the next start
        b.start_screen()
        self.assertEqual(b.screen, "main")

    def test_enter_on_time_whatever_the_clock_reads(self):
        # COEX_INFO_PAUSE summed in 50 ms ticks onto a large clock value can
        # come out a hair short (0.99999999 s): Enter must still close it.
        # (Before CLOCK_SLACK this failed for about half of these starts.)
        for start in (37.5, 100.3, 511.99, 1023.7, 8191.9, 12345.678, 131071.7, 3000000.3):
            a = self.a = self.make()
            self.clock.now = start
            a.status = {"state": "idle", "last_host": "PC"}
            a.start_screen()
            self.wait(app.COEX_INFO_PAUSE)
            self.press(app.KEY_ENTER)
            self.assertEqual(a.screen, "main", start)

    def test_only_once_the_service_has_turned_it_on(self):
        for view in ("absent", "off", "waiting", "system", "pending"):
            self.view = view
            self.a.start_screen()
            self.assertEqual(self.a.screen, "main", view)
        self.assertNotIn("coex_info", self.a.hints_shown)
        self.view = "on"                                       # a later start
        self.a.start_screen()
        self.assertEqual(self.a.screen, "coex_info")

    def test_not_over_the_bluetooth_setup(self):
        self.bt, self.a.status = "needed", {"state": "idle", "error": SETUP_ERROR}
        self.a.start_screen()
        self.assertEqual((self.a.screen, self.a.setup_action), ("setup", "enable"))
        self.a.handle_key(app.KEY_ESC, DOWN)                   # not now
        self.assertEqual(self.a.screen, "main")
        self.assertNotIn("coex_info", self.a.hints_shown)

    def test_chained_after_the_bluetooth_setup(self):
        # No PC yet: after the info, the menu on "Pair", as after the setup.
        self.bt, self.a.status = "needed", {"state": "idle", "error": SETUP_ERROR}
        self.a.start_screen()
        self.helper("ok")
        self.bt = "ready"
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(self.a.screen, "coex_info")
        self.a.handle_key(app.KEY_ENTER, UP)
        self.press(app.KEY_ENTER)                              # a second press, at once: ignored
        self.assertEqual(self.a.screen, "coex_info")
        self.wait(4)                                           # reading it (it draws no toasts)
        self.press(app.KEY_ENTER)
        self.assertEqual((self.a.screen, self.a.menu_key), ("menu", "pair"))
        self.assertIn("coex_info", self.a.hints_shown)
        # The setup's result was kept for then: "Bluetooth ready" is seen.
        self.wait(0.1)
        self.assertEqual(self.a.toast, self.a.t("bt_done"))

    def test_chained_after_a_setup_saved_for_later(self):
        # Bluetooth stopped: "Saved: applies when Bluetooth starts" (why no
        # PC can connect yet) must not expire unseen under the info screen.
        self.bt = "needed"
        self.a.status = {"state": "idle", "last_host": "PC", "error": SETUP_ERROR}
        self.a.start_screen()
        self.helper("ok")
        self.bt = "stopped"
        self.press(app.KEY_ENTER)
        self.assertEqual(self.a.screen, "coex_info")
        self.wait(4)                    # longer than a toast lasts (FakeClock: not past 6 s)
        self.press(app.KEY_ESC)
        self.assertEqual(self.a.screen, "main")
        self.wait(0.1)
        self.assertEqual(self.a.toast, self.a.t("bt_saved"))

    def test_chained_after_the_setup_with_a_known_pc(self):
        self.bt = "needed"
        self.a.status = {"state": "idle", "last_host": "PC", "error": SETUP_ERROR}
        self.a.start_screen()
        self.helper("ok")
        self.bt = "ready"
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(self.a.screen, "coex_info")
        self.press(app.KEY_ESC)
        self.assertEqual(self.a.screen, "main")

    def test_setup_without_the_info_goes_on_as_before(self):
        self.a.hints_shown.add("coex_info")
        self.bt, self.a.status = "needed", {"state": "idle", "error": SETUP_ERROR}
        self.a.start_screen()
        self.helper("ok")
        self.bt = "ready"
        self.a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual((self.a.screen, self.a.menu_key), ("menu", "pair"))

    def test_never_from_tick(self):
        # It turns on while the app is open: an Enter typed for the PC must
        # never land on a screen that pops up.
        self.view = "pending"
        self.a.start_screen()
        self.assertEqual(self.a.screen, "main")
        self.view = "on"
        self.wait(30)
        self.a.open_menu()
        self.wait(app.COEX_REFRESH * 3)
        self.assertEqual(self.a.coex, "on")                    # seen by the menu row...
        self.press(app.KEY_BACKSPACE)
        self.wait(5)
        self.assertEqual(self.a.screen, "main")                # ...but no screen
        self.assertNotIn("coex_info", self.a.hints_shown)

    def test_keys_that_close_it(self):
        for code in (app.KEY_ENTER, app.KEY_ESC, app.KEY_BACKSPACE):
            self.a.hints_shown.discard("coex_info")
            self.a.status = {"state": "connected", "host": "PC", "last_host": "PC"}
            self.a.start_screen()
            self.wait(app.COEX_INFO_PAUSE)
            self.a.daemon.sent.clear()
            for other in (30, app.KEY_SPACE, app.KEY_DOWN, app.KEY_LEFT):   # these do nothing
                self.press(other)
            self.assertEqual(self.a.screen, "coex_info")
            self.assertEqual(self.a.daemon.sent, [])           # nothing reaches the PC
            self.press(code)
            self.assertEqual(self.a.screen, "main", code)
            self.assertIn("coex_info", self.a.hints_shown)

    def test_esc_and_backspace_close_it_at_once(self):
        self.a.status = {"state": "idle", "last_host": "PC"}
        self.a.start_screen()
        self.press(app.KEY_ESC)
        self.assertEqual(self.a.screen, "main")

    def test_status_that_came_while_it_was_up(self):
        # airkeysd's first status (no PC known) came while the info was up:
        # closing it opens the menu on "Pair", as run() would have.
        self.a.status = {}
        self.a.start_screen()
        feed_status(self.a, state="idle", last_host=None)
        self.assertEqual(self.a.screen, "coex_info")
        self.press(app.KEY_ESC)
        self.assertEqual((self.a.screen, self.a.menu_key), ("menu", "pair"))

    def test_holding_esc_on_it_does_not_exit(self):
        self.a.status = {"state": "idle", "last_host": None}
        self.a.start_screen()
        self.a.handle_key(app.KEY_ESC, DOWN)                   # closes it: the menu
        self.assertEqual(self.a.screen, "menu")
        for i in range(int((app.ESC_HOLD_EXIT + 1) / app.TICK)):
            self.clock.now += app.TICK
            if i % 5 == 4:
                self.a.handle_key(app.KEY_ESC, REPEAT)
            self.a.tick(app.TICK)
        self.a.handle_key(app.KEY_ESC, UP)
        self.assertEqual((self.a.screen, self.a.running, self.a.toast), ("menu", True, ""))

    def test_the_esc_hold_still_exits_from_the_menu_after_it(self):
        self.a.status = {"state": "idle", "last_host": None}
        self.a.start_screen()
        self.press(app.KEY_ESC)
        self.assertEqual(self.a.screen, "menu")
        self.a.handle_key(app.KEY_ESC, DOWN)
        for _ in range(int((app.ESC_HOLD_EXIT + 0.1) / app.TICK)):
            self.clock.now += app.TICK
            self.a.tick(app.TICK)
        self.assertFalse(self.a.running)

    def test_updated_is_said_after_it(self):
        self.a.updated = True
        self.a.status = {"state": "idle", "last_host": "PC"}
        self.a.start_screen()
        self.assertEqual((self.a.screen, self.a.toast), ("coex_info", ""))
        self.press(app.KEY_ESC)
        self.a.tick(0.01)
        self.assertEqual(self.a.toast, self.a.t("upd_done", __version__))

    def test_a_stuck_chip_is_still_restarted_under_it(self):
        self.a.wall_clock = FakeWall()
        self.a.status = {"state": "idle", "last_host": "PC"}
        self.a.start_screen()
        helper = self.helper("ok")
        feed_status(self.a, **STUCK)
        self.a.tick(0.01)
        helper.assert_called_once_with("reset-controller", None)
        self.assertEqual(self.a.screen, "coex_info")


class CoexMenuTest(CoexBase):
    """The menu row "WiFi/BT coexistence": On / Off / Pending, its footer,
    and what Enter does in each state."""

    def open(self, view):
        self.view = view
        self.a.open_menu("coex")

    def test_systemctl_asked_once_per_refresh(self):
        # No report: the view asks systemctl, and "pending" needs the same
        # answer: one fork on the UI thread, not two.
        calls = []

        def unit_fn():
            calls.append(1)
            return "failed"

        def view_fn(unit=None):
            return "pending" if unit() == "failed" else "waiting"

        self.a.coex_unit_fn, self.a.coex_view_fn = unit_fn, view_fn
        self.a.refresh_coex()
        self.assertEqual((self.a.coex, self.a.coex_unit, len(calls)), ("pending", "failed", 1))
        # Opening the menu right after a helper run reads it once, too.
        calls.clear()
        self.a.open_menu("coex", coex_fresh=True)
        self.assertEqual(calls, [])

    def test_row_only_with_the_chip(self):
        self.open("absent")
        self.assertNotIn("coex", self.keys())
        # (on the Devices page still: its first row)
        self.assertEqual(self.a.menu_items()[self.a.menu_index][0], "devices")
        for view in ("on", "off", "waiting", "system", "pending"):
            self.open(view)
            self.assertEqual(self.keys(), ["devices", "bt", "coex"], view)
            self.assertEqual(self.a.menu_key, "coex")
            self.assertEqual(self.a.menu_items(), self.a.page_items("connection"))

    def test_values_and_footers(self):
        t = self.a.t
        for view, unit, value, footer in (
                ("on", "active", t("coex_on_v"), "coex_row_hint"),
                ("waiting", "active", t("coex_on_v"), "coex_nowifi_hint"),
                ("system", "active", t("coex_on_v"), "coex_system_hint"),
                ("off", "inactive", t("off"), "coex_row_hint"),
                ("pending", "failed", t("coex_pending_v"), "coex_pending_hint"),
                ("pending", "inactive", t("coex_pending_v"), "coex_pending_hint"),
                ("pending", "active", t("coex_pending_v"), "coex_retry_hint")):
            self.unit = unit
            self.open(view)
            self.assertEqual(self.row(), value, view)
            self.assertEqual(self.a.menu_footer(None, "coex"), (t(footer), app.MUTED), (view, unit))
        self.assertEqual(self.a.t("coex_on_v"), "On")

    def test_left_right_do_nothing(self):
        self.helper()
        for view in ("on", "off", "pending"):
            self.open(view)
            before = dict(self.a.settings)
            with mock.patch.object(app, "save_settings") as save:
                for code in (app.KEY_LEFT, app.KEY_RIGHT):
                    self.press(code)
            save.assert_not_called()
            self.assertEqual((self.a.screen, self.a.settings, self.a.toast), ("menu", before, ""))
        self.a.bt_helper.assert_not_called()

    def test_system_is_left_alone(self):
        helper = self.helper()
        self.open("system")
        self.press(app.KEY_ENTER)
        self.assertEqual((self.a.screen, self.a.toast), ("menu", self.a.t("coex_system_hint")))
        helper.assert_not_called()

    def test_pending_while_the_service_retries(self):
        # It is (re)trying by itself: Enter says so, and never restarts it
        # (that would undo its own back-off and re-apply limit).
        helper = self.helper()
        self.unit = "active"
        self.open("pending")
        self.press(app.KEY_ENTER)
        self.assertEqual((self.a.screen, self.a.toast), ("menu", self.a.t("coex_retry_hint")))
        helper.assert_not_called()

    def test_pending_with_the_service_stopped(self):
        for unit in ("failed", "inactive"):
            helper = self.helper("ok", view="on")
            self.unit = unit
            self.open("pending")
            self.press(app.KEY_ENTER)
            helper.assert_called_once_with("coex-on", None)
            self.assertEqual((self.a.screen, self.a.menu_key, self.a.toast),
                             ("menu", "coex", self.a.t("coex_done")))

    def test_turn_on_again(self):
        helper = self.helper("ok", view="on")
        self.open("off")
        self.a.handle_key(app.KEY_ENTER, DOWN)                 # at once: on is the default
        helper.assert_called_once_with("coex-on", None)
        self.assertEqual((self.a.screen, self.a.menu_key, self.a.toast),
                         ("menu", "coex", self.a.t("coex_done")))
        self.assertEqual(self.row(), self.a.t("coex_on_v"))

    def test_turn_on_again_while_the_wifi_is_off(self):
        self.helper("ok", view="waiting")
        self.open("off")
        self.press(app.KEY_ENTER)
        self.assertEqual(self.a.toast, self.a.t("coex_saved"))

    def test_undo_asks_first(self):
        for view in ("on", "waiting"):
            helper = self.helper("ok", view="off", marked=True)
            self.marked = False
            self.open(view)
            self.press(app.KEY_ENTER)
            self.assertEqual((self.a.screen, self.a.setup_action, self.a.setup_step),
                             ("setup", "coex-off", "ask"))
            helper.assert_not_called()
            self.press(app.KEY_ESC)                            # cancel
            self.assertEqual((self.a.screen, self.a.menu_key), ("menu", "coex"))
            helper.assert_not_called()
            self.press(app.KEY_ENTER)
            self.press(app.KEY_ENTER)                          # turn off
            helper.assert_called_once_with("coex-off", None)
            self.assertEqual((self.a.screen, self.a.menu_key, self.a.toast),
                             ("menu", "coex", self.a.t("coex_off_done")))
            self.assertEqual(self.row(), self.a.t("off"))

    def test_undo_screen_texts(self):
        self.open("on")
        self.press(app.KEY_ENTER)
        d = RecordingDraw()
        self.a.render_coex(d, "ask")
        self.assertEqual(d.texts, [self.a.t(k) for k in ("uncoex_title", "uncoex_1", "uncoex_2",
                                                         "uncoex_3", "uncoex_4", "uncoex_hint")])

    def test_refreshed_every_10_s_on_the_menu_only(self):
        self.view = "pending"
        self.a.open_menu("coex")
        self.assertEqual(len(self.views), 1)
        self.wait(app.COEX_REFRESH - 0.2)
        self.assertEqual(len(self.views), 1)                   # never per frame
        self.view = "on"
        self.wait(0.4)
        self.assertEqual((len(self.views), self.row()), (2, self.a.t("coex_on_v")))
        self.press(app.KEY_ESC)
        self.wait(0.1)
        self.press(app.KEY_ESC)
        self.assertEqual(self.a.screen, "main")
        self.wait(60)
        self.assertEqual(len(self.views), 2)                   # not on the main screen

    def test_refreshed_after_a_chip_restart(self):
        self.a.chip_restarted()
        self.assertEqual(self.views, ["on"])

    def test_refused_while_the_chip_restarts(self):
        helper = self.helper("ok")
        self.a.chip_job = PendingTask()
        for view in ("off", "on"):
            self.open(view)
            self.press(app.KEY_ENTER)
            self.assertEqual((self.a.screen, self.a.toast), ("menu", self.a.t("chip_working")))
        helper.assert_not_called()

    def test_refused_on_the_undo_screen_if_a_job_started_meanwhile(self):
        helper = self.helper("ok")
        self.open("on")
        self.press(app.KEY_ENTER)
        self.assertEqual(self.a.screen, "setup")
        self.a.chip_job = PendingTask()
        self.press(app.KEY_ENTER)
        self.assertEqual((self.a.screen, self.a.toast), ("menu", self.a.t("chip_working")))
        helper.assert_not_called()

    def test_refused_while_an_update_installs(self):
        helper = self.helper("ok")
        self.a.upd_task, self.a.upd_task_kind = PendingTask(), "install"
        self.open("off")
        self.press(app.KEY_ENTER)
        self.assertEqual((self.a.screen, self.a.toast), ("menu", self.a.t("e_upd_busy")))
        helper.assert_not_called()

    def test_not_refused_during_an_update_check(self):
        # A check only reads the catalog: it touches neither the chip, the
        # unit nor the coexistence lock (the automatic one often runs right
        # after start, when the user has just read the info screen).
        self.a.upd_task, self.a.upd_task_kind = PendingTask(), "check"
        self.open("on")
        self.press(app.KEY_ENTER)
        self.assertEqual((self.a.screen, self.a.setup_action, self.a.setup_step),
                         ("setup", "coex-off", "ask"))


class CoexResultTest(CoexBase):
    """The helper's answers, judged on what the view and the marker say
    afterwards; every one but ok is logged."""

    def run_coex(self, action, *results, view_after=None, marked=False):
        """From the menu row: coex-on at once (from Off), or coex-off after
        its ask step (from On)."""
        helper = self.helper(*results, view=view_after, marked=marked)
        self.view, self.marked = ("off" if action == "coex-on" else "on"), False
        self.a.open_menu("coex")
        self.press(app.KEY_ENTER)
        if action == "coex-off":
            self.assertEqual(self.a.setup_step, "ask")
            self.press(app.KEY_ENTER)
        return helper

    def restart_app(self):
        """The next start of the app (the same hints file), with the view and
        the marker as they are now."""
        view, marked = self.view, self.marked
        self.a = self.make()
        self.view, self.marked = view, marked
        self.a.status = {"state": "idle", "last_host": "PC"}
        self.a.start_screen()
        return self.a.screen

    def test_turned_off_and_on_from_the_menu_needs_no_info(self):
        # First start: not in effect yet, so no info screen. The user finds
        # the row, turns it off and on again: the info ("AirKeys turned it
        # on") would be wrong and redundant at the next start.
        self.view = "waiting"
        self.assertEqual(self.restart_app(), "main")
        self.run_coex("coex-off", "ok", view_after="off", marked=True)
        self.run_coex("coex-on", "ok", view_after="on")
        self.assertEqual(self.a.toast, self.a.t("coex_done"))
        self.assertIn("coex_info", self.a.hints_shown)
        self.view = "on"
        self.assertEqual(self.restart_app(), "main")

    def test_on_again_by_itself_after_off_tells_once_more(self):
        # The info was seen; the user turned it off. A reinstall (or a
        # downgrade and an update) forgets the off marker and the service
        # turns it on again: the user is told once more.
        self.view = "on"
        self.assertEqual(self.restart_app(), "coex_info")
        self.press(app.KEY_ESC)
        self.assertIn("coex_info", self.a.hints_shown)
        for result in ("ok", "off_later"):
            self.a.hint_done("coex_info")
            self.a.screen = "main"
            self.run_coex("coex-off", result, view_after="off", marked=True)
            self.assertNotIn("coex_info", self.a.hints_shown, result)
            with open(self.hints) as f:
                self.assertNotIn("coex_info", json.load(f), result)
        self.view, self.marked = "off", True
        self.assertEqual(self.restart_app(), "main")            # off: nothing to say
        self.view, self.marked = "on", False
        self.assertEqual(self.restart_app(), "coex_info")       # on again without the user

    def test_failed_off_keeps_the_info_seen(self):
        self.a.hint_done("coex_info")
        self.run_coex("coex-off", "error", view_after="on", marked=False)
        self.assertEqual(self.a.setup_step, "error")
        self.assertIn("coex_info", self.a.hints_shown)

    def test_on_timeout_that_finished_anyway(self):
        self.run_coex("coex-on", "timeout", view_after="on")
        self.assertEqual((self.a.screen, self.a.toast), ("menu", self.a.t("coex_done")))

    def test_on_timeout_still_pending(self):
        self.run_coex("coex-on", "timeout", view_after="pending")
        self.assertEqual((self.a.setup_step, self.a.setup_msg), ("error", "e_timeout"))
        d = RecordingDraw()
        self.a.render_coex(d, "error")
        self.assertIn("sudo airkeys-zero-bluetooth coex-on", d.texts)
        self.assertIn(self.a.t("coex_keeps"), d.texts)
        self.assertIn("wifi/bt coexistence coex-on: timeout", self.logs)

    def test_password_flow(self):
        helper = self.run_coex("coex-on", "password", "badpass", "ok", view_after="on")
        self.assertEqual((self.a.screen, self.a.setup_step, self.a.setup_msg),
                         ("setup", "password", ""))
        self.press(30)
        self.press(app.KEY_ENTER)
        self.assertEqual(helper.call_args, mock.call("coex-on", "a"))
        self.assertEqual((self.a.setup_step, self.a.setup_msg), ("password", "e_badpass"))
        self.press(31)
        self.press(app.KEY_ENTER)
        self.assertEqual(helper.call_args, mock.call("coex-on", "s"))
        self.assertEqual((self.a.screen, self.a.toast, self.a.password),
                         ("menu", self.a.t("coex_done"), ""))

    def test_off_password_flow(self):
        helper = self.run_coex("coex-off", "password", "ok", view_after="off", marked=True)
        self.assertEqual(self.a.setup_step, "password")
        self.press(30)
        self.press(app.KEY_ENTER)
        self.assertEqual(helper.call_args, mock.call("coex-off", "a"))
        self.assertEqual(self.a.toast, self.a.t("coex_off_done"))

    def test_unsupported(self):
        # Not the CardputerZero's own WiFi chip: nothing was changed, and no
        # command would help.
        self.run_coex("coex-on", "unsupported", view_after="off")
        self.assertEqual((self.a.setup_step, self.a.setup_msg), ("error", "e_coex_unsupported"))
        d = RecordingDraw()
        self.a.render_coex(d, "error")
        self.assertNotIn(self.a.t("manual"), d.texts)
        self.assertFalse([t for t in d.texts if t.startswith("sudo")])
        self.assertIn(self.a.t("coex_keeps"), d.texts)
        self.press(app.KEY_ENTER)
        self.assertEqual((self.a.screen, self.a.menu_key), ("menu", "coex"))

    def test_on_error(self):
        # Failed, and the service is not running: the error screen.
        self.unit = "failed"
        for view in ("waiting", "pending"):         # (waiting: just booted, no report)
            self.a.screen = "main"
            self.run_coex("coex-on", "error", view_after=view)
            self.assertEqual((self.a.screen, self.a.setup_step, self.a.setup_msg),
                             ("setup", "error", "e_coex_error"), view)
        d = RecordingDraw()
        self.a.render_coex(d, "error")
        self.assertIn("sudo airkeys-zero-bluetooth coex-on", d.texts)
        self.assertIn(self.a.t("coex_keeps"), d.texts)

    def test_on_error_while_the_service_keeps_trying(self):
        # coex-on removed the marker and restarted the service, whose first
        # try failed: it keeps trying by itself. No red error saying "do it
        # by hand" (that would only restart it): the menu, with the row's
        # own words.
        for view, text in (("pending", "coex_retry_hint"), ("waiting", "coex_nowifi_hint")):
            self.unit = "active"
            self.a.screen = "main"
            self.run_coex("coex-on", "error", view_after=view)
            self.assertEqual((self.a.screen, self.a.menu_key, self.a.toast),
                             ("menu", "coex", self.a.t(text)), view)
            self.assertIn("wifi/bt coexistence coex-on: error", self.logs)

    def test_sudo_errors_keep_their_words(self):
        for result in ("denied", "expired", "missing"):
            self.a.screen = "main"
            self.run_coex("coex-on", result, view_after="off")
            self.assertEqual(self.a.setup_msg, "e_" + result)

    def test_off_later(self):
        # coex-off's marker is there (off from now on), but the chip kept
        # AirKeys' values: they go at the next restart.
        for result in ("off_later", "timeout", "error"):
            self.a.screen = "main"
            self.run_coex("coex-off", result, view_after="off", marked=True)
            self.assertEqual((self.a.screen, self.a.menu_key, self.a.toast),
                             ("menu", "coex", self.a.t("coex_off_later")), result)
            self.assertIn("wifi/bt coexistence coex-off: off_later", self.logs)

    def test_off_failed_before_the_marker(self):
        for result in ("off_later", "error", "timeout"):
            self.a.screen = "main"
            self.run_coex("coex-off", result, view_after="on", marked=False)
            self.assertEqual((self.a.setup_step, self.a.setup_msg), ("error", "e_coex_error"), result)
            d = RecordingDraw()
            self.a.render_coex(d, "error")
            self.assertIn("sudo airkeys-zero-bluetooth coex-off", d.texts)
            self.assertNotIn(self.a.t("coex_keeps"), d.texts)

    def test_working_texts(self):
        for action, key in (("coex-on", "coex_working"), ("coex-off", "coex_off_working")):
            self.a.setup_action = action
            d = RecordingDraw()
            self.a.render_coex(d, "working")
            self.assertEqual(d.texts, [self.a.t("m_coex"), self.a.t(key)])

    def test_chip_log_line_says_the_coexistence_state(self):
        self.a.wall_clock = FakeWall()
        self.a.coex_describe = lambda: "on since 21:04 (1/30000/20000)"
        self.helper("ok")
        self.a.chip_auto_start()
        line = [l for l in self.logs if "trying to restart it automatically" in l]
        self.assertEqual(len(line), 1)
        self.assertTrue(line[0].endswith("; WiFi/BT coexistence: on since 21:04 (1/30000/20000)"),
                        line[0])

    def test_view_errors_hide_the_row(self):
        def broken(unit=None):
            raise OSError(5, "I/O error")
        self.a.coex_view_fn = broken
        self.a.open_menu()
        self.assertNotIn("coex", self.keys())


class MainTest(unittest.TestCase):
    def test_reexec_after_an_update(self):
        fake = mock.Mock(restart_env={"A": "1"})
        with mock.patch.object(app, "App", return_value=fake), \
                mock.patch.object(updater, "reexec") as reexec:
            app.main()
        reexec.assert_called_once_with({"A": "1"})
        fake.restart_env = None
        with mock.patch.object(app, "App", return_value=fake), \
                mock.patch.object(updater, "reexec") as reexec:
            app.main()
        reexec.assert_not_called()


def _font_dir():
    for d in ("/usr/share/fonts/truetype/dejavu/", "C:/Windows/Fonts/"):
        if os.path.exists(d + "DejaVuSans.ttf") and os.path.exists(d + "DejaVuSans-Bold.ttf"):
            return d
    return None


def with_fonts(test, a):
    """The real fonts in a, for a test that draws (skipped without them)."""
    font_dir = _font_dir()
    if not (hasattr(app.Image, "new") and font_dir):
        test.skipTest("needs Pillow + DejaVu")
    with mock.patch.object(app, "DEJAVU", font_dir), \
            mock.patch.object(app, "TITLE_FONT", font_dir + "no-such-font.ttf"):
        app.App.load_fonts(a)


@unittest.skipUnless(hasattr(app.Image, "new") and _font_dir(), "needs Pillow + DejaVu")
class RenderTest(unittest.TestCase):
    """Draw every screen and state the PC system touches, in both languages,
    with real fonts: no exception, and the main-screen label shows up."""

    def make(self, lang):
        a = make_app({"lang": lang, "layout": "es"})
        font_dir = _font_dir()
        with mock.patch.object(app, "DEJAVU", font_dir), \
                mock.patch.object(app, "TITLE_FONT", font_dir + "no-such-font.ttf"):
            app.App.load_fonts(a)
        return a

    def test_screens(self):
        long = "LAPTOP-WORKSTATION-" * 4
        for lang in ("en", "es"):
            a = self.make(lang)
            for st in ({"state": "connected", "host": long, "last_host": long, "system": "linux",
                        "pcs": 3, "leds": 2},
                       dict(OLD_PC), {"state": "idle", "last_host": "PC"}, {}):
                a.status = dict(st)
                a.screen = "main"
                a.render()
                a.set_mode("mouse")
                a.render()
                a.set_mode("keyboard")
                for key in app.PAGE_OF:             # every row of every page
                    a.open_menu(key)
                    a.render()
                a.open_voice_menu("lang")
                a.render()
                a.say(a.t("sys_hint"))
                a.render()
                a.toast = ""
                a.open_pair_os()
                for i in range(len(app.SYSTEM_CHOICES)):
                    a.pair_os_index = i
                    a.render()
                a.screen = "pair_kb"
                for i in range(len(app.CHOICES["layout"])):
                    a.pair_kb_index = i
                    a.render()
                for system in app.SYSTEM_CHOICES:
                    a.start_pair(system)
                    a.render()
                    for stage in app.PAIR_STAGES:
                        a.status["pair_info"] = {"stage": stage, "addr": "AA", "name": long}
                        a.render()

    def test_setup_screens(self):
        """The Bluetooth setup and restore screens, every step, both
        languages; and the main screen's status line before the setup, just
        after it (BT_SETTLE) and with an error that outlasts it."""
        for lang in ("en", "es"):
            a = self.make(lang)
            sock = a.daemon
            for bt, settle in (("needed", 0.0), ("ready", time.monotonic() + 60), ("ready", 0.0)):
                a.bt_proc, a.bt_settle_until = bt, settle
                for daemon in (sock, None):
                    a.daemon = daemon
                    a.status = {"state": "idle", "error": SETUP_ERROR} if daemon else {}
                    a.screen = "main"
                    a.render()
            a.bt_proc, a.daemon = "needed", sock
            for action in ("enable", "disable"):
                a.open_setup(action)
                for step in ("ask", "working", "password"):
                    a.setup_step = step
                    a.render()
                a.setup_step = "error"
                for msg in ("e_denied", "e_overridden", "e_timeout", "e_service"):
                    a.setup_msg = msg
                    a.render()
            # In a sandbox, every command; and AirKeys' service not running.
            a.confined, a.daemon, a.status = True, None, {}
            for saved in (False, True):
                a.bt_saved = lambda saved=saved: saved
                for action in ("enable", "disable", "coex-on", "coex-off"):
                    a.open_setup(action)
                    self.assertEqual(a.setup_step, "manual")
                    a.render()

    def test_chip_screens(self):
        """Bluetooth chip not responding: the main screen (keyboard and
        mouse, with and without a toast) while the automatic restart runs,
        when Enter is offered and when only restarting the CardputerZero is
        left; the menu's row and footer; the restart's working, password
        and error steps; both languages."""
        hint = (10, 110, app.W - 10, 128)               # the line under the mode box
        for lang in ("en", "es"):
            a = self.make(lang)
            a.bt_proc = "ready"
            a.status = dict(STUCK)
            a.screen = "main"
            a.typed = ""
            a.chip_job = PendingTask()                  # the automatic restart runs
            working = a.render()
            a.open_menu("pair")
            a.render()
            a.screen = "main"
            a.chip_job = None
            a.chip_need_pw = True                       # Enter is offered
            stuck = a.render()
            for mode in ("mouse", "keyboard"):
                a.set_mode(mode)
                a.render()
                a.say(a.t("chip_done"))
                a.render()
                a.toast = ""
            a.chip_fails = app.CHIP_MAX_FAILS           # "Restart the CardputerZero."
            hopeless = a.render()
            a.chip_fails = 0
            a.status = dict(STUCK, error=None)
            fine = a.render()
            for shot in (stuck, hopeless):
                self.assertNotEqual(shot.crop(hint).tobytes(), fine.crop(hint).tobytes(), lang)
            self.assertNotEqual(stuck.crop(hint).tobytes(), hopeless.crop(hint).tobytes(), lang)
            self.assertEqual(working.crop(hint).tobytes(), fine.crop(hint).tobytes(), lang)
            a.status = dict(STUCK)
            a.open_menu("chip")
            a.render()
            a.open_menu("pair")
            a.render()
            a.open_setup(app.btsetup.RESET)
            for step in ("working", "password"):
                a.setup_step = step
                a.render()
            a.setup_step = "error"
            for fails in (1, app.CHIP_MAX_FAILS):
                a.chip_fails = fails
                for msg in ("e_not_uart", "e_denied", "e_chip_timeout", "e_chip_error",
                            "e_missing", "e_expired"):
                    a.setup_msg = msg
                    a.render()

    def test_coex_screens(self):
        """WiFi/BT coexistence: the one-time info screen, the menu row in
        every state (selected or not), the undo ask, working, password and
        error steps of both actions; both languages."""
        for lang in ("en", "es"):
            a = self.make(lang)
            a.coex_unit_fn = lambda: "failed"
            a.open_coex_info()
            info = a.render()
            a.screen = "main"
            self.assertNotEqual(info.tobytes(), a.render().tobytes(), lang)
            for view in ("on", "off", "waiting", "system", "pending"):
                a.coex_view_fn = lambda unit=None: view
                for key in ("coex", "updates", "bt"):
                    a.open_menu(key)
                    a.render()
                a.say(a.t("coex_system_hint"))
                a.render()
                a.toast = ""
            for action in (app.btsetup.COEX_OFF, app.btsetup.COEX_ON):
                a.open_setup(action, back="menu")
                for step in ("ask", "working", "password"):
                    a.setup_step = step
                    a.render()
                a.setup_step = "error"
                for msg in ("e_coex_error", "e_coex_unsupported", "e_timeout", "e_denied",
                            "e_missing", "e_expired"):
                    a.setup_msg = msg
                    a.render()

    def test_main_screen_label(self):
        a = self.make("en")
        box = (180, 62, app.W - 10, 82)             # right of KEYBOARD, above the layout
        a.status = {"state": "connected", "host": "PC", "system": None}
        empty = a.render().crop(box).tobytes()
        a.status["system"] = "linux"
        linux = a.render().crop(box).tobytes()
        a.status["system"] = "windows"
        windows = a.render().crop(box).tobytes()
        self.assertEqual(len({empty, linux, windows}), 3)
        a.set_mode("mouse")                          # not in mouse mode
        mouse = a.render().crop((180, 62, app.W - 10, 78)).tobytes()
        a.status["system"] = None
        self.assertEqual(mouse, a.render().crop((180, 62, app.W - 10, 78)).tobytes())

    def test_update_screens(self):
        """Every update step and phase, both languages, short and long versions."""
        for lang in ("en", "es"):
            for version in ("0.2.1", "0.10.10", "0.2.0~test12", "1234.5678.9012.3456"):
                a = self.make(lang)
                a.battery = 7
                a.status = {"state": "connected", "host": "PC", "leds": 2}
                a.set_offer(dict(OFFER, version=version, url=store.URL_PINS[0].format(v=version, a="all")))
                for screen in ("main", "menu"):
                    a.screen = screen
                    a.render()
                a.open_menu("update")
                a.render()
                a.open_menu("updates")
                a.render()
                a.upd_manual, a.upd_task_kind = True, "check"
                a.render()                           # "…" while checking by hand
                a.upd_manual = a.upd_task_kind = None
                a.screen = "main"
                a.say(a.t("upd_toast", version), 6)
                a.render()
                a.open_update()
                a.render()                           # ask
                a.upd_step, a.upd_stage = "working", "check"
                a.clock = clock = FakeClock()
                for phase in ("check", "auth", "download", "verify", "preparing", "install",
                              "restart"):
                    for pct in (None, 0, 3, 57, 100):
                        a.set_phase(phase)
                        a.upd_pct = pct
                        if pct is not None:
                            a.upd_progress.real(pct, clock())
                        a.upd_started = phase not in ("check", "auth")
                        a.render()
                a.set_phase("preparing")
                clock.now += 3600
                a.render()                           # "this can take a minute"
                a.exit_after_update = True
                a.render()                           # "will close when it ends"
                a.exit_after_update = False
                a.upd_step, a.password = "password", "secret"
                for msg in ("", "e_badpass"):
                    a.upd_msg = msg
                    a.render()
                for code in updater.ERROR_KEYS:
                    a.upd_step, a.upd_msg = "error", updater.ERROR_KEYS[code]
                    a.upd_hint = updater.HINT_KEYS.get(code)
                    a.render()
                a.upd_step = "done"
                a.render()
                # A newer release only the Store app may install.
                a.set_offer(None)
                a.set_store_only(version)
                a.open_menu("store")
                a.render()
                a.say(a.t("upd_store_only", version), 5)
                a.render()
                a.screen = "main"
                a.render()

    def test_menu_rows_with_the_longest_version(self):
        # "AirKeys X is in the Store" (and "Update to X") with a version as
        # long as an offer may be: shortened, never past the row's margin.
        long = "1234.5678.9012.3456"
        self.assertTrue(store.valid_version(long))
        right = (app.W - 12, 34, app.W - 5, 54)      # the selected first row's right end
        for lang in ("en", "es"):
            a = self.make(lang)
            for key in ("store", "update"):
                if key == "store":
                    a.set_store_only(long)
                else:
                    a.set_offer(dict(OFFER, version=long, url=store.URL_PINS[0].format(v=long, a="all")))
                a.open_menu(key)
                a.toast = ""
                colours = set(a.render().crop(right).getdata())
                self.assertLessEqual(colours, {app.ROW, app.BG}, (lang, key))
                a.set_offer(None)
                a.set_store_only(None)

    def test_header_badge(self):
        a = self.make("es")
        a.battery = 100
        a.status = {"state": "connected", "host": "PC", "leds": 2}     # MAYÚS too
        box = (110, 4, app.W - 40, 24)              # right of the title, left of the battery
        plain = a.render().crop(box).tobytes()
        a.set_offer(dict(OFFER))
        with_offer = a.render()
        self.assertNotEqual(with_offer.crop(box).tobytes(), plain)
        # Never over the title, even with the longest version and CAPS on.
        long = "1234.5678.9012.3456"
        a.set_offer(dict(OFFER, version=long, url=store.URL_PINS[0].format(v=long, a="all")))
        title = (0, 4, 112, 24)
        a.status["leds"] = 2
        with_long = a.render().crop(title).tobytes()
        a.set_offer(None)
        self.assertEqual(with_long, a.render().crop(title).tobytes())
        a.set_offer(dict(OFFER))
        a.screen = "update"                         # not on the update screen itself
        a.upd_step, a.upd_target = "ask", NEW
        on_update = a.render().crop(box).tobytes()
        a.set_offer(None)
        self.assertEqual(on_update, a.render().crop(box).tobytes())
        # No badge for a release only the Store app may install.
        a.screen = "main"
        no_badge = a.render().crop(box).tobytes()
        a.set_store_only(STORE_V)
        self.assertEqual(no_badge, a.render().crop(box).tobytes())


    def drawn(self, a):
        """Render a; returns the header's texts [(x, text, fill)] (y=6) and the
        update badge's left edge (None without one)."""
        calls = []
        real = app.ImageDraw.Draw

        class Spy:
            def __init__(self, im):
                self.d = real(im)

            def __getattr__(self, name):
                return getattr(self.d, name)

            def text(self, xy, text, **kw):
                calls.append(("text", xy, text, kw.get("fill")))
                return self.d.text(xy, text, **kw)

            def rounded_rectangle(self, xy, **kw):
                calls.append(("box", xy, None, kw.get("fill")))
                return self.d.rounded_rectangle(xy, **kw)

        with mock.patch.object(app.ImageDraw, "Draw", Spy):
            a.render()
        header = [(xy[0], text, fill) for kind, xy, text, fill in calls
                  if kind == "text" and xy[1] == 6]
        badges = [xy[0] for kind, xy, _, fill in calls if kind == "box" and fill == app.GREEN]
        return header, (badges[0] if badges else None)

    def test_the_header_names_the_page(self):
        for lang in ("en", "es"):
            a = self.make(lang)
            a.battery = 100
            a.status = {"state": "connected", "host": "PC", "last_host": "PC", "leds": 0}
            a.open_menu()
            a.toast = ""
            self.assertEqual(self.drawn(a)[0], [(10, app.APP_NAME, app.FG)])
            pages = [("bt", "m_connection"), ("motion", "m_mouse"),
                     ("layout", "m_keyboard"), ("lang", "m_general"), (None, "m_voice")]
            # (The longest version an offer may have: its badge must give way.)
            for crowded, version in ((False, None), (True, "0.10.10"),
                                     (True, "1234.5678.9012.3456")):
                if crowded:
                    # CAPS and an update badge: the page's name alone, whole,
                    # never under the badge (which gives way if need be).
                    a.status["leds"] = 2
                    a.set_offer(dict(OFFER, version=version,
                                     url=store.URL_PINS[0].format(v=version, a="all")))
                for row, key in pages:
                    if row:
                        a.open_menu(row)
                    else:
                        a.open_voice_menu("lang")
                    a.toast = ""
                    header, badge = self.drawn(a)
                    texts = [text for _, text, _ in header]
                    name = a.t(key)
                    self.assertEqual(texts[-1], name, (lang, key))
                    x, _, fill = header[-1]
                    self.assertEqual(fill, app.FG)
                    end = x + a.f_title.getlength(name)
                    if badge is not None:
                        self.assertLessEqual(end + 8, badge, (lang, key))
                    if not crowded:
                        # "Menu › " in grey first
                        self.assertEqual(header[0], (10, a.t("crumb", a.t("menu")) + " ",
                                                     app.MUTED), (lang, key))
                    elif len(header) == 1:
                        self.assertEqual(x, 10, (lang, key))
                if version == "0.10.10":
                    # The longest names lose "Menu ›" there; the short ones keep it.
                    a.open_menu("layout")
                    self.assertEqual(len(self.drawn(a)[0]), 1, lang)
                    a.open_menu("motion")
                    self.assertEqual(len(self.drawn(a)[0]), 2, lang)

    def test_short_pages_and_the_scroll_bar(self):
        a = self.make("es")
        a.f_text = a.f_bold = a.f_small = None       # (no fonts: RecordingDraw measures)
        a.coex_view_fn = lambda unit=None: "on"
        a.settings["voice"] = "es"
        for row, count in (("layout", 1), ("lang", 4), ("motion", 3), ("coex", 3), ("pair", 7),
                           ("voice_menu", None)):
            if row == "voice_menu":
                a.open_voice_menu("lang")
                labels = [label for _, label, _ in a.voice_menu_items()]
            else:
                a.open_menu(row)
                labels = [label for _, label, _ in a.menu_items()]
                self.assertEqual(len(labels), count, row)
            a.toast = ""
            for key in [k for k, _, _ in (a.voice_menu_items() if row == "voice_menu"
                                          else a.menu_items())]:
                if row == "voice_menu":
                    a.vmenu_key = key
                else:
                    a.menu_key = key
                d = RecordingDraw()
                a.render_menu(d)
                shown = [t for t in d.texts if t in labels]
                # Each row at most once, as many as fit.
                self.assertEqual(len(shown), len(set(shown)), (row, key))
                self.assertEqual(len(shown), min(len(labels), app.MENU_ROWS), (row, key))
                if len(labels) > app.MENU_ROWS:
                    # The bar: its track, and the part shown, at the right edge.
                    (track, tfill), (thumb, mfill) = d.rects
                    self.assertEqual((track[0], track[2], tfill, mfill),
                                     (app.W - 4, app.W - 3, app.RULE, app.MUTED))
                    self.assertTrue(track[1] <= thumb[1] < thumb[3] <= track[3], (row, key))
                else:
                    self.assertEqual(d.rects, [], (row, key))
        # The bar's part moves with the rows shown: at the top, then at the bottom.
        a.open_menu("pair")
        d = RecordingDraw()
        a.render_menu(d)
        top = d.rects[1][0]
        a.open_menu("exit")
        d = RecordingDraw()
        a.render_menu(d)
        bottom = d.rects[1][0]
        self.assertEqual((top[1], bottom[3]), (33, 147))
        self.assertLess(top[3], bottom[3])


# --------------------------------------------------------------- voice dictation
CONNECTED = {"state": "connected", "host": "PC", "last_host": "PC", "features": ["type"]}
CTRL_ALT = (app.KEY_LEFTCTRL, app.KEY_LEFTALT)


class ScriptedWorker(voice._Tracker):
    """A worker the test drives: it records the commands it gets, and
    push() queues the events its next poll() returns."""

    def __init__(self, lang, model, listen, clock, engine, step=None, tuning=None):
        voice._Tracker.__init__(self, lang, model, clock, engine, step, tuning)
        self.listen_arg = listen
        self.sent, self.pending = [], []
        self.sessions = 1 if listen else 0

    def fds(self):
        return []

    def send(self, cmd):
        self.sent.append(cmd)
        return True

    def listen(self):
        self.sent.append("listen")
        self.sessions += 1
        return True

    def stop(self):
        return self.send("stop")

    def cancel(self):
        return self.send("cancel")

    def flush(self):
        return self.send("flush")

    def quit(self):
        self.sent.append("quit")
        self.quitting = True

    def kill(self):
        self.sent.append("KILL")
        self.quitting = True

    def close(self, wait=None, sleep=None):
        self.sent.append("CLOSE")
        self.gone = True

    def err_tail(self):
        return ""

    def push(self, *events):
        self.pending.extend(events)

    def poll(self, now=None):
        events, self.pending = self.pending, []
        for ev in events:
            self.note(ev)
        return events


class FakeDesk:
    """desktop.DesktopPause's interface, scripted: start() answers
    start_result; events come from push(). calls: ("start", secret), with
    "extra" after it for a "pause extra". extra_running: the helper finds
    other apps to stop ("pause extra"). slow_end: end() leaves it "ending"
    until the test pushes "resumed" (the other apps starting again). end()
    before "paused" is an attempt "cancelled", as DesktopPause reports it."""

    def __init__(self, start_result=True, result=None, extra_running=True, slow_end=False):
        self.state, self.result = "off", result
        self.start_result = start_result
        self.events = []
        self.calls = []
        self.hdmi = False
        self.extra = self.extra_paused = False
        self.extra_running, self.slow_end = extra_running, slow_end

    @property
    def active(self):
        return self.state in ("starting", "paused")

    def start(self, secret=None, extra=False):
        self.calls.append(("start", secret.take() if hasattr(secret, "take") else secret)
                          + (("extra",) if extra else ()))
        self.extra = bool(extra)
        self.extra_paused = False
        if not self.start_result:
            return False
        self.state = "starting"
        return True

    def poll(self, now=None):
        if not self.events:
            return None
        event = self.events.pop(0)
        if event == "paused":
            self.state = "paused"
            self.extra_paused = self.extra and self.extra_running
        elif event in ("resumed", "ended", "failed"):
            self.state = "off"
        return event

    def end(self):
        if self.active:
            self.calls.append("end")
            starting, self.state = self.state == "starting", "ending"
            if starting:
                self.result = "cancelled"
                self.events.append("failed")
            elif not self.slow_end:
                self.events.append("resumed")

    def hdmi_plugged(self, now=None):
        return self.state == "paused" and self.hdmi


class VoiceBase(unittest.TestCase):
    """An app with dictation in Spanish, the Spanish model of the default
    engine (Moonshine) installed and a connected PC whose airkeysd types
    (unless a test says otherwise). installed: languages of the chosen
    engine's models, or "<engine>:<lang>" for any model. "Also pause other
    apps" is off unless a test says otherwise (VoiceExtraPauseTest is about
    it and its default)."""

    def make(self, settings=None, installed=("es",), status=None, mem="ok", view="missing",
             desk=None, hints=()):
        s = {"voice": "es", "voice_mem": "never", "lang": "es", "layout": "es",
             "voice_extra": "off"}
        s.update(settings or {})
        engine = s.get("voice_engine", app.VOICE_ENGINE)
        hints_file = os.path.join(tempfile.mkdtemp(), "hints.json")
        _TMP_DIRS.append(os.path.dirname(hints_file))
        if hints:
            app.save_hints(hints_file, set(hints))
        a = make_app(s, hints_file=hints_file)
        a.clock = self.clock = FakeClock()
        a.models = voicemodels.FakeModels(
            [m if ":" in m else "%s:%s" % (engine, m) for m in installed], sleep=lambda s: None)
        a.desk = desk or FakeDesk()
        a.desk_view = lambda: view
        a.guard = lambda: voice.test_snapshot(["mem:" + mem])
        self.workers = []
        self.spawned = []           # (lang, model folder, engine) of every worker started

        def spawn(lang, model, listen, engine, tuning=None):
            w = ScriptedWorker(lang, model, listen, self.clock, engine, tuning=tuning)
            self.workers.append(w)
            self.spawned.append((lang, model, engine))
            return w
        a.worker_spawn = spawn
        if status is not False:
            feed_status(a, **(status or CONNECTED))
        a.daemon.sent.clear()
        self.a = a
        return a

    @property
    def worker(self):
        return self.workers[-1]

    def keys(self, *codes, value=None):
        for code in codes:
            self.a.handle_key(code, DOWN if value is None else value)

    def hotkey(self, release=True, hold=0.0):
        """Ctrl+Alt+V: Ctrl and Alt go up at once, V after `hold` s. A
        chord pressed again sooner than VOICE_BOUNCE after the last V went
        up is the same press: the next one comes when that time is over."""
        a = self.a
        if a.vup_at is not None and self.clock.now < a.vup_at + app.VOICE_BOUNCE:
            self.clock.now = a.vup_at + app.VOICE_BOUNCE
        for code in CTRL_ALT + (app.KEY_V,):
            a.handle_key(code, DOWN)
        for code in CTRL_ALT:
            a.handle_key(code, UP)
        if release:
            self.clock.now += hold
            a.handle_key(app.KEY_V, UP)

    def tick(self, seconds=0.0):
        self.clock.now += seconds
        self.a.voice_tick(self.clock.now)

    def ready(self, backlog=0):
        """The worker loads and opens the microphone (backlog: seconds of
        audio recorded while it loaded, not decoded yet)."""
        self.worker.push({"ev": "hello", "proto": 1, "version": __version__,
                          "engine": self.worker.engine},
                         {"ev": "listening", "recorder": "pw-record"},
                         {"ev": "loading", "mem_available_mb": 200},
                         {"ev": "ready", "load_s": 5, "rss_mb": 120, "hwm_mb": 125,
                          "backlog_s": backlog, "lost_s": 0})
        self.tick()

    def typed(self, result="done", sent=None, index=-1):
        """airkeysd answers a T message (the last one by default)."""
        msgs = [m for m in self.a.daemon.sent if m[:1] == b"T"]
        batch_id, reports = ipc.decode_typing(msgs[index])
        ev = {"ev": "typed", "id": batch_id, "result": result,
              "sent": len(reports) if sent is None else sent}
        with mock.patch.object(self.a.daemon, "recv", create=True,
                               side_effect=[ipc.typed(batch_id, result, ev["sent"]),
                                            BlockingIOError()]):
            self.a.read_daemon()
        return reports

    def keys_sent(self):
        """Keyboard reports with a key in them (Ctrl and Alt alone reach the
        PC as usual before the V of Ctrl+Alt+V)."""
        return [r for r in self.a.daemon.keyboards() if any(r[2:])]

    def typing_msgs(self):
        return [ipc.decode_typing(m) for m in self.a.daemon.sent if m[:1] == b"T"]


class VoiceSettingsMenuTest(VoiceBase):
    def test_settings_kept_and_dropped(self):
        s = app.clean_settings({"voice": "en", "voice_cmds": "off", "voice_mem": "never"})
        self.assertEqual((s["voice"], s["voice_cmds"], s["voice_mem"]), ("en", "off", "never"))
        s = app.clean_settings({"voice": "fr", "voice_cmds": True, "voice_mem": "always"})
        self.assertEqual((s["voice"], s["voice_cmds"], s["voice_mem"]), ("off", "on", "auto"))

    def test_group_row_and_cycling(self):
        a = make_app({"lang": "en"})
        keys = [k for k, _, _ in a.menu_items()]
        self.assertEqual(keys, ["pair", "connection", "mouse", "keyboard", "voice", "general",
                                "exit"])
        a.open_menu("voice")
        with mock.patch.object(app, "save_settings") as save:
            a.handle_key(app.KEY_LEFT, DOWN)            # a group row: ← does nothing
            self.assertEqual((a.screen, a.menu_key, a.settings["voice"]), ("menu", "voice", "off"))
            a.handle_key(app.KEY_RIGHT, DOWN)           # → opens its page, as Enter does
            self.assertEqual((a.screen, a.vmenu_key, a.settings["voice"]),
                             ("voice_menu", "lang", "off"))
            save.assert_not_called()
            a.handle_key(app.KEY_RIGHT, DOWN)           # from Off: the screen's language
            self.assertEqual(a.settings["voice"], "en")
            self.assertEqual(a.screen, "voice_menu")    # ←→ only change the value
            a.handle_key(app.KEY_RIGHT, DOWN)
            self.assertEqual(a.settings["voice"], "es")
            a.handle_key(app.KEY_RIGHT, DOWN)
            self.assertEqual(a.settings["voice"], "off")
            self.assertEqual(a.toast, a.t("v_off"))
            a.handle_key(app.KEY_LEFT, DOWN)            # ← from Off: the other one
            self.assertEqual(a.settings["voice"], "es")
        text, _ = a.menu_footer(FakeDraw(), "voice")
        self.assertEqual(text, a.t("v_row_nomodel"))   # no Spanish model yet

    def test_enter_without_the_model_opens_the_intro(self):
        a = self.make(installed=())
        a.open_menu("voice")
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual((a.screen, a.vlang), ("voice_intro", "es"))
        a.handle_key(app.KEY_ENTER, DOWN)               # too soon: an Enter meant for the PC
        self.assertEqual(a.screen, "voice_intro")
        a.handle_key(app.KEY_ESC, DOWN)                 # to the submenu, on the engine row
        self.assertEqual((a.screen, a.vmenu_key), ("voice_menu", "engine"))
        a.handle_key(app.KEY_ESC, UP)                   # (its release does nothing there)
        self.assertEqual(a.screen, "voice_menu")
        self.assertEqual(a.settings["voice"], "es")     # the value is kept
        a.handle_key(app.KEY_ESC, DOWN)
        self.assertEqual(a.screen, "voice_menu")        # on its release, as on the menu
        a.handle_key(app.KEY_ESC, UP)
        self.assertEqual((a.screen, a.menu_key), ("menu", "voice"))

    def test_the_dictation_row_says_when_its_language_has_no_model(self):
        # It took Esc and Enter on the main menu's row to be offered the
        # download: the page offers it at once, and so does the row itself.
        a = self.make(settings={"voice": "off"}, installed=("es",))
        a.open_voice_menu("lang")
        first = lambda: a.voice_menu_items()[0]                     # noqa: E731
        footer = lambda: a.voice_menu_footer(FakeDraw(), "lang")    # noqa: E731
        self.assertEqual(footer(), (a.t("v_f_lang"), app.MUTED))   # Off
        self.assertEqual(first()[0], "lang")
        with mock.patch.object(app, "save_settings"):
            a.handle_key(app.KEY_RIGHT, DOWN)           # Spanish: installed
            self.assertEqual((a.settings["voice"], a.toast), ("es", a.t("v_on")))
            self.assertEqual(footer(), (a.t("v_f_lang"), app.MUTED))
            self.assertEqual(first()[0], "dictate")
            a.handle_key(app.KEY_RIGHT, DOWN)           # English: no model yet
            self.assertEqual((a.settings["voice"], a.vmenu_key), ("en", "lang"))
            self.assertEqual(footer(), ("Enter: descargar el modelo (39 MB)", app.YELLOW))
            self.assertEqual(first(), ("download", "Descargar el modelo de voz", "39 MB"))
            # What it says: Enter downloads it. "Not now" is back on the row.
            for code in (app.KEY_ENTER, app.KEY_ESC):
                self.keys(code)
                self.keys(code, value=UP)
                if code == app.KEY_ENTER:
                    self.assertEqual((a.screen, a.vlang, a.vengine),
                                     ("voice_intro", "en", "moonshine"))
            self.assertEqual((a.screen, a.vmenu_key, a.settings["voice"]),
                             ("voice_menu", "lang", "en"))
            a.handle_key(app.KEY_RIGHT, DOWN)           # ←→ still change it
            self.assertEqual(a.settings["voice"], "off")

    def test_the_download_row(self):
        # In the place of "Dictate now", in yellow; done, the user is on that one.
        for engine, hints in (("moonshine", ("voice_help",)), ("vosk", ())):
            a = self.make(settings={"voice_engine": engine, "lang": "en"}, installed=(), hints=hints)
            a.f_text = a.f_bold = a.f_small = None
            a.open_voice_menu("lang")
            size = a.voice_model("es", engine)["zip_mb"]
            self.keys(app.KEY_UP)
            self.assertEqual((a.vmenu_key, a.vmenu_index()), ("download", 0))
            self.assertEqual(a.voice_menu_footer(FakeDraw(), "download"),
                             ("Enter: download the model (%d MB)" % size, app.YELLOW))
            d = RecordingDraw()
            a.render_menu(d)
            self.assertEqual(d.fills["Download the voice model"], app.YELLOW)
            self.keys(app.KEY_ENTER)
            self.assertEqual((a.screen, a.vlang, a.vengine), ("voice_intro", "es", engine))
            self.keys(app.KEY_ESC)                      # "not now": on the same row
            self.assertEqual((a.screen, a.vmenu_key), ("voice_menu", "download"))
            self.keys(app.KEY_ESC, value=UP)
            self.keys(app.KEY_ENTER)
            self.clock.now += app.VOICE_SCREEN_PAUSE
            self.keys(app.KEY_ENTER)
            a.vdl.join(5)
            self.tick()
            if not hints:                               # the first one: how to dictate
                self.assertEqual(a.screen, "voice_help")
                self.keys(app.KEY_ENTER)
            self.assertEqual((a.screen, a.vmenu_key, a.toast),
                             ("voice_menu", "dictate", a.t("v_model_ok")))
            self.assertEqual(a.vmenu_index(), 0)

    def test_an_engine_without_a_model(self):
        # The same on the engine's row: changed to one without a model.
        a = self.make(settings={"lang": "en"}, installed=("es",))
        a.open_voice_menu("engine")
        footer = lambda: a.voice_menu_footer(FakeDraw(), "engine")  # noqa: E731
        first = lambda: a.voice_menu_items()[0][0]                  # noqa: E731
        with mock.patch.object(app, "save_settings"):
            self.assertEqual((first(), footer()), ("dictate", (a.t("v_f_engine_moonshine"), app.MUTED)))
            self.keys(app.KEY_ENTER)                    # changes it, as ever
            self.assertEqual((a.settings["voice_engine"], a.screen), ("vosk", "voice_menu"))
            self.assertEqual((first(), footer()), ("download", (
                "Lighter and faster · Enter: download it (40 MB)", app.YELLOW)))
            self.keys(app.KEY_ENTER)
            self.assertEqual((a.screen, a.vlang, a.vengine), ("voice_intro", "es", "vosk"))
            self.keys(app.KEY_ESC)                      # "not now": ←→ change it back
            self.assertEqual((a.screen, a.vmenu_key), ("voice_menu", "engine"))
            self.keys(app.KEY_LEFT)
        self.assertEqual((a.settings["voice_engine"], first()), ("moonshine", "dictate"))
        # With dictation off there is nothing to download yet: Enter changes it.
        a = self.make(settings={"voice": "off"}, installed=())
        a.open_voice_menu("engine")
        with mock.patch.object(app, "save_settings"):
            self.keys(app.KEY_ENTER)
        self.assertEqual((a.settings["voice_engine"], a.screen), ("vosk", "voice_menu"))

    def test_another_models_download_is_back_on_its_row(self):
        a = self.make(installed=("es",), hints=("voice_help",))
        a.open_voice_menu("model_moonshine_en")
        self.keys(app.KEY_ENTER)
        self.clock.now += app.VOICE_SCREEN_PAUSE
        self.keys(app.KEY_ENTER)
        a.vdl.join(5)
        self.tick()
        self.assertEqual((a.screen, a.vmenu_key), ("voice_menu", "model_moonshine_en"))

    def test_the_other_engines_model_can_be_chosen_from_the_intro(self):
        # Dictation on, the chosen engine (Accurate) without its model, the
        # Light one installed: Esc on the intro leads to the engine row, so
        # the installed model is a key away (not a dead end).
        a = self.make(installed=("vosk:es",))
        a.open_menu("voice")
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual((a.screen, a.vengine), ("voice_intro", "moonshine"))
        a.handle_key(app.KEY_ESC, DOWN)
        self.assertEqual((a.screen, a.vmenu_key), ("voice_menu", "engine"))
        with mock.patch.object(app, "save_settings"):
            a.handle_key(app.KEY_RIGHT, DOWN)
        self.assertEqual(a.settings["voice_engine"], "vosk")
        a.handle_key(app.KEY_ESC, DOWN)
        a.handle_key(app.KEY_ESC, UP)
        self.assertEqual((a.screen, a.menu_key), ("menu", "voice"))
        self.assertEqual(a.menu_footer(FakeDraw(), "voice")[0], a.t("v_row_hint"))
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(a.screen, "voice_menu")
        a.screen = "main"
        self.hotkey()
        self.assertEqual(self.spawned[-1][2], "vosk")
        # A download that failed: Esc leads there too.
        a = self.make(installed=("vosk:es",))
        a.models = voicemodels.FakeModels(("vosk:es",), fail="space", sleep=lambda s: None)
        a.open_menu("voice")
        a.handle_key(app.KEY_ENTER, DOWN)
        self.clock.now += app.VOICE_SCREEN_PAUSE
        a.handle_key(app.KEY_ENTER, DOWN)
        a.vdl.join(5)
        self.tick()
        self.assertEqual((a.screen, a.vdl_err), ("voice_dl", "space"))
        a.handle_key(app.KEY_ESC, DOWN)
        self.assertEqual((a.screen, a.vmenu_key), ("voice_menu", "engine"))

    def download_from_the_row(self, a):
        a.open_menu("voice")
        a.handle_key(app.KEY_ENTER, DOWN)
        self.clock.now += app.VOICE_SCREEN_PAUSE
        a.handle_key(app.KEY_ENTER, DOWN)
        a.vdl.join(5)
        self.tick()

    def test_a_download_from_the_row_lands_on_the_row(self):
        # Only Esc leads to the engine row: after a download, done or
        # cancelled, it is the main menu's "Voice dictation" row, so a stray
        # ←→ there cannot switch away from the engine just downloaded.
        a = self.make(installed=(), hints=("voice_help",))
        self.download_from_the_row(a)
        self.assertEqual((a.screen, a.menu_key), ("menu", "voice"))
        self.assertTrue(a.voice_have("es"))
        a.handle_key(app.KEY_ENTER, DOWN)               # the submenu, on "Dictation"
        self.assertEqual((a.screen, a.vmenu_key), ("voice_menu", "lang"))
        # The first time, the help screen comes first, then the same row.
        a = self.make(installed=())
        self.download_from_the_row(a)
        self.assertEqual(a.screen, "voice_help")
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual((a.screen, a.menu_key), ("menu", "voice"))
        # Cancelled.
        a = self.make(installed=())
        a.models.sleep = lambda s: time.sleep(0.05)
        a.open_menu("voice")
        a.handle_key(app.KEY_ENTER, DOWN)
        self.clock.now += app.VOICE_SCREEN_PAUSE
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(a.screen, "voice_dl")
        a.handle_key(app.KEY_ESC, DOWN)
        self.assertEqual((a.screen, a.menu_key), ("menu", "voice"))

    def test_esc_on_the_hotkeys_intro_is_back_to_the_pc(self):
        # Ctrl+Alt+V, the chosen engine's model missing (the other engine's
        # installed or not): Esc is back to the main screen, so the keys
        # typed next reach the PC, never a settings row.
        for installed in (("vosk:es",), ("vosk:en",), ()):
            a = self.make(installed=installed)
            self.hotkey()
            self.assertEqual((a.screen, a.vengine), ("voice_intro", "moonshine"), installed)
            a.handle_key(app.KEY_ESC, DOWN)
            self.assertEqual(a.screen, "main", installed)
            a.daemon.sent.clear()
            with mock.patch.object(app, "save_settings") as save:
                self.keys(app.KEY_SPACE)
                self.keys(app.KEY_SPACE, value=UP)
            save.assert_not_called()
            self.assertEqual(a.settings.get("voice_engine", app.VOICE_ENGINE), "moonshine")
            self.assertTrue(self.keys_sent(), installed)
        # Its failed download too.
        a = self.make(installed=("vosk:es",))
        a.models = voicemodels.FakeModels(("vosk:es",), fail="space", sleep=lambda s: None)
        self.hotkey()
        self.clock.now += app.VOICE_SCREEN_PAUSE
        a.handle_key(app.KEY_ENTER, DOWN)
        a.vdl.join(5)
        self.tick()
        self.assertEqual((a.screen, a.vdl_err), ("voice_dl", "space"))
        a.handle_key(app.KEY_ESC, DOWN)
        self.assertEqual(a.screen, "main")

    def test_a_model_rows_intro_is_back_on_its_row(self):
        # Even after the main menu row's intro led to the engine row (its
        # flag must not stay for later screens): Esc on a model row's
        # intro, or on its failed download, is back on that row.
        a = self.make(installed=("vosk:es",))
        a.models = voicemodels.FakeModels(("vosk:es",), fail="space", sleep=lambda s: None)
        a.open_menu("voice")
        a.handle_key(app.KEY_ENTER, DOWN)
        a.handle_key(app.KEY_ESC, DOWN)
        self.assertEqual((a.screen, a.vmenu_key), ("voice_menu", "engine"))
        a.vmenu_key = "model_moonshine_en"
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual((a.screen, a.vlang), ("voice_intro", "en"))
        a.handle_key(app.KEY_ESC, DOWN)
        self.assertEqual((a.screen, a.vmenu_key), ("voice_menu", "model_moonshine_en"))
        a.open_menu("voice")
        a.handle_key(app.KEY_ENTER, DOWN)
        a.handle_key(app.KEY_ESC, DOWN)
        self.assertEqual(a.vmenu_key, "engine")
        a.vmenu_key = "model_moonshine_en"
        a.handle_key(app.KEY_ENTER, DOWN)
        self.clock.now += app.VOICE_SCREEN_PAUSE
        a.handle_key(app.KEY_ENTER, DOWN)
        a.vdl.join(5)
        self.tick()
        self.assertEqual((a.screen, a.vdl_err), ("voice_dl", "space"))
        a.handle_key(app.KEY_ESC, DOWN)
        self.assertEqual((a.screen, a.vmenu_key), ("voice_menu", "model_moonshine_en"))

    def test_enter_with_the_model_opens_the_submenu(self):
        a = self.make()
        a.open_menu("voice")
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(a.screen, "voice_menu")
        keys = [k for k, _, _ in a.voice_menu_items()]
        self.assertEqual(keys, ["dictate", "lang", "engine", "cmds", "mem", "extra",
                                "model_moonshine_es", "model_moonshine_en", "help"])
        values = dict((k, v) for k, _, v in a.voice_menu_items())
        self.assertEqual((values["model_moonshine_es"], values["model_moonshine_en"]),
                         ("31 MB", "—"))
        with mock.patch.object(app, "save_settings"):
            a.vmenu_key = "mem"
            a.handle_key(app.KEY_RIGHT, DOWN)
            self.assertEqual(a.settings["voice_mem"], "auto")
            a.vmenu_key = "cmds"
            a.handle_key(app.KEY_ENTER, DOWN)
            self.assertEqual(a.settings["voice_cmds"], "off")
        a.vmenu_key = "model_moonshine_es"
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual((a.screen, a.vlang, a.vengine), ("voice_del", "es", "moonshine"))
        self.clock.now += app.VOICE_SCREEN_PAUSE
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(a.screen, "voice_menu")
        self.assertFalse(a.models.installed("es", engine="moonshine"))
        self.assertEqual(a.toast, a.t("v_deleted", "español (Preciso)"))
        a.handle_key(app.KEY_ESC, DOWN)
        a.handle_key(app.KEY_ESC, UP)                   # (Esc acts on its release)
        self.assertEqual((a.screen, a.menu_key), ("menu", "voice"))

    def test_the_page_opens_on_dictation_and_keeps_its_row_within_a_visit(self):
        a = self.make()
        a.vmenu_key = "help"                            # (as a visit before left it)
        a.open_menu("voice")
        self.keys(app.KEY_ENTER)
        self.assertEqual((a.screen, a.vmenu_key), ("voice_menu", "lang"))
        a.vmenu_key = "help"
        self.keys(app.KEY_ENTER)
        self.assertEqual(a.screen, "voice_help")
        self.keys(app.KEY_ESC)                          # back from its own screen: same row
        self.assertEqual((a.screen, a.vmenu_key), ("voice_menu", "help"))
        self.keys(app.KEY_ESC, value=UP)
        self.keys(app.KEY_ESC)
        self.keys(app.KEY_ESC, value=UP)                # a tap: the main menu, on its row
        self.assertEqual((a.screen, a.menu_key), ("menu", "voice"))
        self.keys(app.KEY_RIGHT)                        # → opens it too, on "Dictation" again
        self.assertEqual((a.screen, a.vmenu_key), ("voice_menu", "lang"))

    def test_off_hides_dictate_now(self):
        a = self.make({"voice": "off"})
        a.open_voice_menu()
        self.assertNotIn("dictate", [k for k, _, _ in a.voice_menu_items()])
        self.assertEqual(a.mic_badge(), None)

    def test_download_then_help_once(self):
        a = self.make(installed=())
        a.open_voice_screen("voice_intro", "voice_menu", "en")
        self.clock.now += app.VOICE_SCREEN_PAUSE
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(a.screen, "voice_dl")
        a.vdl.join(5)
        self.tick()
        self.assertEqual(a.screen, "voice_help")       # the first model: how to dictate
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(a.screen, "voice_menu")
        self.assertEqual(a.toast, a.t("v_model_ok"))
        self.assertIn("voice_help", a.hints_shown)
        self.assertTrue(a.models.installed("en", engine="moonshine"))
        self.assertFalse(a.models.installed("en", engine="vosk"))

    def test_download_error_and_cancel(self):
        a = self.make(installed=())
        a.models = voicemodels.FakeModels((), fail="space", sleep=lambda s: None)
        a.open_voice_screen("voice_intro", "main", "es")
        a.voice_download("es")
        a.vdl.join(5)
        self.tick()
        self.assertEqual((a.screen, a.vdl_err), ("voice_dl", "space"))
        a.handle_key(app.KEY_ESC, DOWN)
        self.assertEqual(a.screen, "main")
        held = threading.Event()
        a.models = voicemodels.FakeModels((), sleep=lambda s: held.wait(0.01))
        a.voice_download("es")
        a.handle_key(app.KEY_ESC, DOWN)                  # Esc while downloading
        self.assertEqual((a.screen, a.toast), ("main", a.t("v_dl_cancelled")))
        a.voice_close()                                  # (exit: cancelled and joined)
        self.assertFalse(a.models.installed("es"))


class SmokeScriptTest(VoiceBase):
    """scripts/device_smoke_test.sh makes the store screenshots and asserts
    nothing: its pretend models, settings and key presses must still land
    on the screens its comments name."""

    def script(self):
        path = os.path.join(os.path.dirname(__file__), "..", "scripts", "device_smoke_test.sh")
        with open(path, encoding="utf-8") as f:
            return f.read()

    def play(self, a, run, start, shot=None):
        """The script's key presses in `run`, from the line with `start` up to
        the screenshot `shot`, or that line alone ("key 29 56 1": all down,
        then up in reverse; "for i in 1 2 3; do key 108; done")."""
        lines = run.splitlines()
        first = next(i for i, line in enumerate(lines) if start in line)
        for line in lines[first:] if shot else lines[first:first + 1]:
            loop = re.match(r"for i in ([\d ]+); do (key [\d ]+); done", line)
            if loop:
                parts = [loop.group(2)] * len(loop.group(1).split())
            else:
                parts = line.split("#")[0].split(";")
            for part in parts:
                words = part.split()
                if words[:2] == ["shot", shot]:
                    return
                if words[:1] == ["key"]:
                    codes = [int(c) for c in words[1:]]
                    for code in codes:
                        a.handle_key(code, DOWN)
                    for code in reversed(codes):
                        a.handle_key(code, UP)
        if shot:
            self.fail("no shot " + shot)

    def test_the_menu_runs_land_where_they_say(self):
        script = self.script()
        first = script.split("# Second run:")[0]
        fifth = script.split("# Fifth run:")[1].split("# Sixth run:")[0]
        sixth = script.split("# Sixth run:")[1]
        for lang in ("en", "es"):
            # (the fake daemon: a connected PC; AIRKEYS_COEX_STATE=on: its row shows)
            a = self.make(settings={"lang": lang}, status={"state": "connected",
                                                           "host": "DESKTOP-PC",
                                                           "last_host": "DESKTOP-PC"})
            a.coex_view_fn = lambda unit=None: "on"
            self.play(a, first, "shot menu-top", "menu-top")
            self.assertEqual((a.screen, a.menu_key), ("menu", "pair"), lang)
            self.play(a, first, "shot menu ", "menu")      # the Mouse page: a store screenshot
            self.assertEqual((a.screen, a.menu_key, a.menu_page()), ("menu", "motion", "mouse"))
            self.play(a, first, "shot pair-system", "pair-system")
            self.assertEqual(a.screen, "pair_os", lang)
            a.screen = "main"
            self.play(a, fifth, "shot menu-coex", "menu-coex")
            self.assertEqual((a.screen, a.menu_key), ("menu", "coex"), lang)
            self.play(a, fifth, "shot coex-off", "coex-off")
            self.assertEqual((a.screen, a.setup_action), ("setup", app.btsetup.COEX_OFF), lang)
            self.play(a, fifth, "# cancel, back to the main menu, close it")
            self.assertEqual(a.screen, "main", lang)
            self.play(a, sixth, "# the menu, down to", "menu-voice")
            self.assertEqual((a.screen, a.menu_key), ("menu", "voice"), lang)

    def test_the_dictation_run_lands_where_it_says(self):
        run = self.script().split("# Sixth run:")[1]
        env = re.search(r'AIRKEYS_VOICE_TEST="([^"]+)"', run).group(1)
        engine = re.search(r'\\"voice_engine\\": \\"(\w+)\\"', run)
        engine = engine.group(1) if engine else app.VOICE_ENGINE
        downs = re.search(r'DOWNS=\$\(\[ "\$UI_LANG" = es \] && echo (\d+) \|\| echo (\d+)\)', run)
        downs = {"es": int(downs.group(1)), "en": int(downs.group(2))}
        for lang, other in (("es", "en"), ("en", "es")):
            a = self.make(settings={"lang": lang, "voice": lang, "voice_engine": engine,
                                    "voice_mem": app.DEFAULTS["voice_mem"]},
                          installed=(), view="available")
            a.models = voicemodels.backend({"AIRKEYS_VOICE_TEST": env.replace("$UI_LANG", lang)})
            self.hotkey()                               # "voice-choice": the model is there
            self.assertEqual(a.screen, "voice_choice", lang)
            a.handle_key(app.KEY_ESC, DOWN)
            a.open_menu("voice")
            a.handle_key(app.KEY_ENTER, DOWN)           # "voice-menu"
            self.assertEqual((a.screen, a.vmenu_key), ("voice_menu", "lang"), lang)
            for _ in range(downs[lang]):
                a.handle_key(app.KEY_DOWN, DOWN)
            # "voice-model": the other language's model, not downloaded.
            self.assertEqual(a.vmenu_key, "model_%s_%s" % (engine, other), lang)
            self.assertFalse(a.voice_have(other, engine))
            a.handle_key(app.KEY_ENTER, DOWN)           # "voice-intro"
            self.assertEqual((a.screen, a.vlang, a.vengine), ("voice_intro", other, engine))


class VoiceHotkeyTest(VoiceBase):
    def test_off_goes_to_the_pc(self):
        a = self.make({"voice": "off"})
        self.hotkey()
        self.assertEqual(a.mode, "keyboard")
        self.assertEqual(self.workers, [])
        usage_v = keymap.USAGES[app.KEY_V]
        self.assertTrue(any(r[2] == usage_v for r in a.daemon.keyboards()))

    def test_prechecks(self):
        a = self.make(status={"state": "idle"})
        self.hotkey()
        self.assertEqual((a.mode, a.toast), ("keyboard", a.t("no_pc")))
        a = self.make()
        a.drop_daemon()
        self.hotkey()
        self.assertEqual((a.mode, a.toast), ("keyboard", a.t("no_daemon")))
        a = self.make(status=dict(CONNECTED, state="idle", host=None, adapter="x", error=app.BT_OFF))
        self.hotkey()
        self.assertEqual((a.mode, a.toast), ("keyboard", a.t("err_bt_off")))
        self.assertEqual(a.daemon.commands(), [])            # no PC is called in vain
        a = self.make(status=dict(CONNECTED, features=[]))   # an airkeysd from before 0.3.0
        self.hotkey()
        self.assertEqual((a.mode, a.toast), ("keyboard", a.t("e_v_restart")))
        a = self.make(installed=())
        self.hotkey()
        self.assertEqual((a.screen, a.mode), ("voice_intro", "keyboard"))
        self.assertEqual(self.keys_sent(), [])
        self.assertEqual(self.workers, [])

    def test_it_calls_nobody_the_user_let_go_of(self):
        # (LetGoTest is about the keys.) The main screen says what calls it.
        a = self.make(status=dict(CONNECTED, state="idle", host=None, let_go=True))
        for how in ("hotkey", "dictate"):
            if how == "hotkey":
                self.hotkey()
            else:
                a.open_voice_menu("dictate")
                self.keys(app.KEY_ENTER)
            self.assertEqual((a.screen, a.mode, a.daemon.commands()), ("main", "keyboard", []), how)
            self.assertEqual((a.conn_line()[0], a.toast), (a.t("disconnected"), ""), how)
        self.assertEqual(self.workers, [])

    def test_tap_toggles(self):
        a = self.make()
        a.set_mode("mouse")
        a.daemon.sent.clear()
        self.hotkey(hold=0.1)
        self.assertEqual((a.mode, a.vstate), ("voice", "active"))
        self.assertTrue(self.worker.listen_arg)            # the microphone opens at once
        self.assertEqual(self.keys_sent(), [])             # V never reached the PC
        self.assertEqual(a.mic_badge(), app.BLUE)
        self.ready()
        self.assertEqual(a.mic_badge(), app.RED)
        self.tick(5)
        self.assertEqual(a.vstate, "active")
        self.hotkey()
        self.assertEqual(self.worker.sent, ["stop"])
        self.worker.push({"ev": "mic_closed"}, {"ev": "idle", "reason": "stop", "rss_mb": 1,
                                                 "lost_s": 0})
        self.tick()
        self.assertEqual((a.mode, a.vstate), ("mouse", None))     # back where it was

    def test_a_long_press_is_a_tap_too(self):
        # A three-key chord is easily held half a second: held or tapped,
        # Ctrl+Alt+V starts a dictation that the next one finishes. Its
        # release, however late, never ends it.
        for hold in (0.6, 3.0):
            a = self.make()
            self.hotkey(hold=hold)
            self.assertEqual((a.mode, a.vstate), ("voice", "active"), hold)
            self.ready()
            self.tick(5)
            self.assertEqual((self.worker.sent, a.vstate), ([], "active"), hold)
            self.assertEqual(a.voice_hint(), "v_h_toggle")
            self.hotkey(hold=hold)
            self.assertEqual((self.worker.sent, a.vstate), (["stop"], "stopping"), hold)
            self.assertEqual(self.keys_sent(), [], hold)

    def test_vs_repeat_and_release_never_reach_the_pc(self):
        a = self.make()
        for code in CTRL_ALT + (app.KEY_V,):
            a.handle_key(code, DOWN)
        for _ in range(20):                              # auto-repeat while held
            self.clock.now += 0.05
            a.handle_key(app.KEY_V, REPEAT)
        self.ready()
        for code in CTRL_ALT:
            a.handle_key(code, UP)
        a.handle_key(app.KEY_V, UP)
        self.tick(1)
        self.assertEqual((self.worker.sent, a.vstate), ([], "active"))   # never a second toggle
        self.assertEqual(self.keys_sent(), [])
        self.assertEqual(a.vqueue, [])
        # The same in mouse mode (V is the right button there).
        a = self.make()
        a.set_mode("mouse")
        a.daemon.sent.clear()
        self.hotkey(release=False)
        a.handle_key(app.KEY_V, REPEAT)
        a.handle_key(app.KEY_V, UP)
        self.assertEqual(a.daemon.mice(), [])            # no right click either
        self.assertEqual((self.keys_sent(), a.vstate), ([], "active"))

    def test_esc_discards(self):
        a = self.make()
        self.hotkey()
        self.ready()
        self.worker.push({"ev": "partial", "text": "hola"})
        self.tick()
        self.keys(app.KEY_ESC)
        self.assertEqual(self.worker.sent, ["cancel"])
        self.assertEqual((a.mode, a.toast), ("keyboard", a.t("v_discarded")))
        a.handle_key(app.KEY_ESC, UP)
        self.assertEqual(self.keys_sent(), [])             # Esc never reached the PC

    def test_ctrl_alt_q_cancels_and_quits(self):
        a = self.make()
        self.hotkey()
        self.ready()
        for code in CTRL_ALT + (app.KEY_Q,):
            a.handle_key(code, DOWN)
        self.assertEqual(self.worker.sent, ["cancel"])
        self.assertFalse(a.running)

    def test_ctrl_alt_esc_finishes_then_opens_the_menu(self):
        a = self.make()
        self.hotkey()
        self.ready()
        for code in CTRL_ALT + (app.KEY_ESC,):
            a.handle_key(code, DOWN)
        self.assertEqual((self.worker.sent, a.vstate), (["stop"], "stopping"))
        self.worker.push({"ev": "mic_closed"}, {"ev": "final", "text": "hola"})
        self.tick()
        self.assertEqual(len(self.typing_msgs()), 1)
        self.worker.push({"ev": "idle", "reason": "stop", "rss_mb": 1, "lost_s": 0})
        self.tick()
        self.assertEqual(a.screen, "main")               # still typing: no menu yet
        self.typed()
        self.tick()
        self.assertEqual((a.screen, a.mode), ("menu", "keyboard"))

    def test_waits_for_the_pc(self):
        a = self.make(status=dict(CONNECTED, state="idle", host=None))
        self.hotkey()
        self.assertEqual((a.mode, a.vstate), ("voice", "waitpc"))
        self.assertIn({"cmd": "connect"}, a.daemon.commands())
        self.assertEqual(self.workers, [])               # no microphone before the PC
        feed_status(a, **dict(CONNECTED, state="connecting"))
        self.tick(4)
        self.assertEqual(a.vstate, "waitpc")
        feed_status(a, **CONNECTED)
        self.tick()
        self.assertEqual(a.vstate, "active")
        self.assertEqual(len(self.workers), 1)

    def test_pc_never_comes(self):
        a = self.make(status=dict(CONNECTED, state="idle", host=None))
        self.hotkey()
        self.tick(app.VOICE_CONNECT_GRACE)
        self.assertEqual(a.mode, "keyboard")
        self.assertEqual(a.toast, a.t("e_v_nopc", "PC"))


class VoiceTypingTest(VoiceBase):
    def start(self, **kw):
        a = self.make(**kw)
        self.hotkey()
        self.ready()
        a.daemon.sent.clear()
        return a

    def test_final_is_typed_through_the_daemon(self):
        a = self.start()
        self.worker.push({"ev": "final", "text": "hola coma qué tal interrogación"})
        self.tick()
        (batch_id, reports), = self.typing_msgs()
        expected, chars, _ = keymap.type_text(("Hola, ¿qué tal?",), "es")
        self.assertEqual(reports, expected)
        self.assertEqual(a.vlast, "Hola, ¿qué tal?")
        self.typed()
        self.assertEqual(a.status["state"], "connected")    # the event is not a status
        self.assertFalse(a.typer.busy)
        # "borra eso": as many Backspaces as characters were typed.
        self.worker.push({"ev": "final", "text": "borra eso"})
        self.tick()
        (_, reports), = self.typing_msgs()[1:]
        self.assertEqual(reports, keymap.edit_reports("backspace", chars))
        self.assertEqual(a.toast, a.t("v_undone"))

    def test_long_phrase_in_several_batches(self):
        a = self.start()
        self.worker.push({"ev": "final", "text": " ".join(["palabra"] * 60)})
        self.tick()
        msgs = self.typing_msgs()
        self.assertGreater(len(msgs), 1)
        self.assertTrue(all(len(r) <= ipc.MAX_TYPE_REPORTS for _, r in msgs))
        for i in range(len(msgs)):
            self.typed(index=i)
        self.assertFalse(a.typer.busy)

    def test_keys_held_while_typing_then_replayed(self):
        a = self.start()
        self.worker.push({"ev": "partial", "text": "hola que tal"})
        self.tick()
        self.keys(30)                                    # A, with words pending
        self.assertEqual(self.worker.sent, ["flush"])    # what was said goes first
        a.handle_key(30, UP)
        self.assertEqual(a.daemon.keyboards(), [])
        self.worker.push({"ev": "final", "text": "hola que tal", "flush": True})
        self.tick()
        self.assertEqual(len(self.typing_msgs()), 1)
        self.assertEqual(a.daemon.keyboards(), [])        # still typing
        self.typed()
        self.tick()
        usage_a = keymap.USAGES[30]
        self.assertEqual([r[2] for r in a.daemon.keyboards()], [usage_a, 0])
        # Typed by hand since: "borra eso" no longer deletes anything.
        self.worker.push({"ev": "final", "text": "borra eso"})
        self.tick()
        self.assertEqual(len(self.typing_msgs()), 1)
        self.assertEqual(a.voice_info(self.clock.now)[0], a.t("v_i_nothing"))

    def test_keys_go_straight_without_pending_words(self):
        a = self.start()
        self.keys(30)
        a.handle_key(30, UP)
        self.assertEqual(len(a.daemon.keyboards()), 2)
        self.assertEqual(self.worker.sent, [])

    def test_esc_while_typing_stops_it(self):
        a = self.start()
        self.worker.push({"ev": "final", "text": "hola"})
        self.tick()
        self.keys(app.KEY_ESC)
        self.assertIn({"cmd": ipc.TYPE_STOP}, a.daemon.commands())
        self.assertEqual((a.mode, a.toast), ("keyboard", a.t("v_type_stopped")))

    def test_pc_lost_then_reconnect_retypes(self):
        a = self.start()
        self.worker.push({"ev": "final", "text": "hola"})
        self.tick()
        self.keys(30)                                    # held behind the typing
        self.typed("lost", sent=0)
        self.assertEqual(a.vstate, "paused_pc")
        self.assertEqual(self.worker.sent, ["cancel"])   # the microphone closes
        self.assertEqual(a.toast, a.t("v_keys_dropped"))
        self.assertEqual(a.voice_info(self.clock.now)[0], a.t("v_i_untyped", "Hola"))
        feed_status(a, **dict(CONNECTED, state="idle", host=None))
        a.handle_key(30, UP)
        self.keys(app.KEY_ENTER)
        self.assertIn({"cmd": "connect"}, a.daemon.commands())
        self.assertEqual(a.vstate, "waitpc")
        feed_status(a, **CONNECTED)
        self.tick()
        self.assertEqual(a.vstate, "active")
        self.assertEqual(len(self.typing_msgs()), 2)     # typed again
        self.assertEqual(self.worker.sent[-1], "listen")

    def test_silence_stops_a_tapped_dictation(self):
        a = self.start()
        self.tick(app.VOICE_SILENCE - app.VOICE_COUNTDOWN)
        self.assertEqual(a.voice_info(self.clock.now)[0], a.t("v_i_quiet", 5))
        self.tick(app.VOICE_COUNTDOWN - 0.5)
        self.assertEqual(self.worker.sent, [])
        self.tick(0.5)
        self.assertEqual(self.worker.sent, ["stop"])
        self.assertEqual(a.toast, a.t("v_quiet"))

    def test_time_limit_even_with_noise(self):
        a = self.start()
        for i in range(app.VOICE_CAP):
            self.worker.push({"ev": "partial", "text": "el %d" % i})
            self.tick(1)
            if self.worker.sent:
                break
        self.assertEqual(self.worker.sent, ["stop"])
        self.assertEqual(a.toast, a.t("v_capped", 3))

    def test_us_layout_info_line(self):
        a = self.start(settings={"layout": "us"})
        self.assertEqual(a.voice_info(self.clock.now)[0], a.t("v_i_us"))

    def test_worker_dies(self):
        a = self.start()
        self.worker.push({"ev": "error", "code": "engine", "msg": "x"}, {"ev": "exit", "code": 3})
        self.tick()
        self.assertIsNone(a.worker)
        self.assertEqual((a.mode, a.toast), ("keyboard", a.t("e_v_engine")))

    def test_memory_is_only_guessed_for_a_killed_worker(self):
        # A library it may not load ended as "(memory?)" on Gh0st OS.
        for events, key in (([{"ev": "exit", "code": -9}], "e_v_killed"),       # without a word
                            ([{"ev": "exit", "code": 1}], "e_v_engine"),
                            ([{"ev": "error", "code": "engine", "msg": "libvosk belongs to another "
                              "user"}, {"ev": "exit", "code": 3}], "e_v_engine"),
                            ([{"ev": "error", "code": "engine", "msg": "x"},
                              {"ev": "exit", "code": -9}], "e_v_engine")):
            a = self.make()
            self.hotkey()
            self.worker.push({"ev": "hello", "proto": 1, "version": __version__,
                              "engine": "moonshine"}, *events)
            self.tick()
            self.assertEqual((a.mode, a.toast), ("keyboard", a.t(key)), events)
        for lang, word in (("es", "memoria"), ("en", "memory")):
            self.assertIn(word, i18n.tr(lang, "e_v_killed"))
            self.assertNotIn(word, i18n.tr(lang, "e_v_engine"))

    def test_version_mismatch(self):
        a = self.start()
        self.worker.push({"ev": "error", "code": "version", "msg": "x"}, {"ev": "exit", "code": -9})
        self.tick()
        self.hotkey()
        self.assertEqual(a.toast, a.t("e_v_restart"))
        self.assertEqual(len(self.workers), 1)

    def test_daemon_gone_while_typing(self):
        a = self.start()
        self.worker.push({"ev": "final", "text": "hola"})
        self.tick()
        a.drop_daemon()
        self.assertFalse(a.typer.busy)
        self.assertEqual(a.vstate, "paused_pc")

    def test_no_recognized_text_in_the_log(self):
        sentinel = "zarzaparrilla"
        err = io.StringIO()
        with mock.patch.object(sys, "stderr", err):
            a = self.start()
            self.worker.push({"ev": "partial", "text": sentinel},
                             {"ev": "final", "text": sentinel, "conf": [0.2]},
                             {"ev": "final", "text": sentinel + " " + sentinel},
                             {"ev": "error", "code": "mic", "msg": "x"},
                             {"ev": "idle", "reason": "mic", "rss_mb": 1, "lost_s": 0},
                             {"ev": "exit", "code": 3})
            self.tick()
            self.typed("cancelled", sent=0)
            a.voice_close()
        self.assertNotIn(sentinel, err.getvalue())

    def test_keeps_warm_then_listens_again(self):
        a = self.start()
        self.hotkey()
        self.worker.push({"ev": "mic_closed"}, {"ev": "idle", "reason": "stop", "rss_mb": 1,
                                                 "lost_s": 0})
        self.tick()
        self.assertEqual(a.mode, "keyboard")
        self.assertEqual(a.mic_badge(), app.BLUE)         # loaded, microphone closed
        self.hotkey()
        self.assertEqual(len(self.workers), 1)
        self.assertEqual(self.worker.sent[-1], "listen")
        self.assertEqual(a.vstate, "active")

    def test_voice_off_quits_the_worker(self):
        a = self.start()
        self.hotkey()
        self.worker.push({"ev": "mic_closed"}, {"ev": "idle", "reason": "stop", "rss_mb": 1,
                                                 "lost_s": 0})
        self.tick()
        a.open_voice_menu("lang")
        with mock.patch.object(app, "save_settings"):
            a.handle_key(app.KEY_RIGHT, DOWN)             # Español -> Inglés
        self.assertEqual(self.worker.sent[-1], "quit")

    def test_no_update_check_while_dictating(self):
        a = self.start()
        self.assertEqual(a.auto_check(), updater.BUSY_RETRY)

    def test_update_quits_the_worker_and_exit_closes_it(self):
        a = self.start()
        a.voice_leave_now()
        a.upd_offer = {"version": "9.9.9", "url": "x"}
        a.open_update()
        self.assertEqual(self.worker.sent[-1], "quit")
        a.voice_close()
        self.assertEqual(self.worker.sent[-1], "CLOSE")

    def test_exit_stops_typing_and_closes_everything(self):
        a = self.start()
        self.worker.push({"ev": "final", "text": "hola"})
        self.tick()
        a.voice_close()
        self.assertIn({"cmd": ipc.TYPE_STOP}, a.daemon.commands())
        self.assertEqual(self.worker.sent[-1], "CLOSE")
        self.assertIsNone(a.worker)


class VoiceMemoryTest(VoiceBase):
    def test_always_asks_the_pause_choice_once_then_pauses(self):
        # D: the desktop alone, kept as "Also pause other apps" Off.
        a = self.make(settings={"voice_mem": "auto", "voice_extra": "on"}, view="available")
        self.hotkey()
        self.assertEqual(a.screen, "voice_choice")
        self.assertEqual(a.desk.calls, [])
        with mock.patch.object(app, "save_settings") as save:
            a.handle_key(app.KEY_D, DOWN)                 # too soon: a key meant for the PC
            a.handle_key(app.KEY_ENTER, DOWN)
            self.assertEqual(a.screen, "voice_choice")
            self.clock.now += app.VOICE_SCREEN_PAUSE
            a.handle_key(app.KEY_D, DOWN)
        self.assertIn(app.PAUSE_CHOICE, a.hints_shown)
        self.assertEqual(a.settings["voice_extra"], "off")
        self.assertEqual(save.call_args[0][0]["voice_extra"], "off")
        self.assertEqual((a.screen, a.mode, a.vstate), ("main", "voice", "pausing"))
        self.assertEqual(a.desk.calls, [("start", None)])
        a.desk.events.append("paused")
        self.tick()
        self.assertEqual(a.toast, a.t("v_desk_paused"))
        self.assertEqual(self.workers, [])                # memory read again first
        self.tick(app.DESK_SETTLE)
        self.assertEqual(a.vstate, "active")
        self.assertEqual(len(self.workers), 1)
        self.assertEqual(a.voice_info(self.clock.now)[0], a.t("v_i_desk"))
        # The model unloads (keep-warm over): the desktop stays paused,
        # until AirKeys closes.
        self.hotkey()
        self.worker.push({"ev": "idle", "reason": "stop", "rss_mb": 1, "lost_s": 0})
        self.tick()
        self.assertEqual(a.desk.state, "paused")
        self.worker.push({"ev": "unloaded", "reason": "idle"}, {"ev": "exit", "code": 0})
        self.tick(voice.IDLE_S)
        self.tick()
        self.assertEqual((a.desk.state, a.desk.calls), ("paused", [("start", None)]))
        self.assertEqual(a.loop_timeout(), 0.25)        # (no fast loop for a pause that holds)
        a.voice_close()
        self.assertEqual(a.desk.calls[-1], "end")

    def test_always_second_time_no_screen(self):
        a = self.make(settings={"voice_mem": "auto"}, view="available", hints=(app.PAUSE_CHOICE,))
        self.hotkey()
        self.assertEqual((a.screen, a.vstate), ("main", "pausing"))

    def test_hdmi_plugged_in_stops_the_worker_first(self):
        a = self.make(settings={"voice_mem": "auto"}, view="available", hints=(app.PAUSE_CHOICE,))
        self.hotkey()
        a.desk.events.append("paused")
        self.tick()
        self.tick(app.DESK_SETTLE)
        self.ready()
        a.desk.hdmi = True
        self.tick()
        # The dictation finishes first (what it heard is typed), the desktop
        # still paused; then the worker goes, then the desktop comes back.
        self.assertEqual((self.worker.sent, a.desk.state), (["stop"], "paused"))
        self.assertEqual((a.vstate, a.toast), ("stopping", a.t("v_desk_hdmi")))
        self.worker.push({"ev": "mic_closed"},
                         {"ev": "idle", "reason": "stop", "rss_mb": 120, "lost_s": 0})
        self.tick()
        self.assertEqual(self.worker.sent, ["stop", "KILL"])
        self.assertEqual(a.desk.calls[-1], "end")
        self.assertEqual((a.mode, a.toast), ("keyboard", a.t("v_desk_hdmi")))

    def test_password_screen(self):
        desk = FakeDesk(start_result=False, result="password")
        a = self.make(settings={"voice_mem": "auto"}, view="available", hints=(app.PAUSE_CHOICE,),
                      desk=desk)
        self.hotkey()
        self.assertEqual(a.screen, "voice_pw")
        desk.start_result = True
        for code in (30, 31, app.KEY_ENTER):              # "as", Enter
            a.handle_key(code, DOWN)
        self.assertEqual(desk.calls[-1], ("start", "as"))
        self.assertEqual((a.screen, a.vstate), ("main", "pausing"))
        self.assertEqual(a.password, "")

    def test_ask_tight(self):
        a = self.make(settings={"voice_mem": "ask"}, view="available", mem="tight")
        self.hotkey()
        self.assertEqual(a.screen, "voice_ask")
        a.handle_key(app.KEY_ESC, DOWN)                    # go on without
        self.assertEqual((a.screen, a.vstate), ("main", "active"))
        self.assertEqual(a.desk.calls, [])
        self.assertEqual(a.voice_info(self.clock.now)[0], a.t("v_i_tight"))
        a.voice_leave_now()
        self.worker.push({"ev": "exit", "code": 0})
        self.tick()
        self.hotkey()                                       # remembered: not asked again
        self.assertEqual(a.screen, "main")
        self.assertEqual(len(self.workers), 2)

    def test_ask_refuse_enter_pauses(self):
        a = self.make(settings={"voice_mem": "ask"}, view="available", mem="refuse",
                      hints=(app.PAUSE_CHOICE,))
        self.hotkey()
        self.assertEqual((a.screen, a.vlevel), ("voice_ask", "refuse"))
        a.handle_key(app.KEY_ENTER, DOWN)                 # too soon: meant for the PC
        self.assertEqual(a.desk.calls, [])
        self.clock.now += app.VOICE_SCREEN_PAUSE
        a.handle_key(app.KEY_D, DOWN)                     # (the choice is made: D is nothing)
        self.assertEqual(a.screen, "voice_ask")
        with mock.patch.object(app, "save_settings") as save:
            a.handle_key(app.KEY_ENTER, DOWN)
        save.assert_not_called()                           # the choice made before stays
        self.assertEqual((a.screen, a.vstate), ("main", "pausing"))
        self.assertEqual(a.desk.calls, [("start", None)])
        a.desk.events.append("paused")
        self.tick()
        self.tick(app.DESK_SETTLE)                         # still too little memory
        self.assertEqual((a.screen, a.vnomem), ("voice_nomem", "paused"))
        self.assertEqual(self.workers, [])
        # The pause stays: other apps closed, the next try loads with the
        # memory read as it is, and never pauses again.
        self.assertEqual((a.desk.state, a.desk.calls), ("paused", [("start", None)]))
        a.handle_key(app.KEY_ENTER, DOWN)
        a.guard = lambda: voice.test_snapshot(["mem:ok"])
        self.hotkey()
        self.assertEqual((a.screen, a.vstate, len(self.workers)), ("main", "active", 1))
        self.assertEqual(a.desk.calls, [("start", None)])

    def test_ask_refuse_esc_cancels(self):
        a = self.make(settings={"voice_mem": "ask"}, view="available", mem="refuse")
        self.hotkey()
        a.handle_key(app.KEY_ESC, DOWN)
        self.assertEqual((a.screen, a.mode), ("main", "keyboard"))
        self.assertEqual((a.desk.calls, self.workers), ([], []))

    def test_never_and_refuse_blocks(self):
        a = self.make(settings={"voice_mem": "never"}, view="available", mem="refuse")
        self.hotkey()
        self.assertEqual((a.screen, a.vnomem), ("voice_nomem", "never"))
        self.assertEqual(self.workers, [])
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(a.screen, "main")

    def test_hdmi_tight_warns(self):
        a = self.make(settings={"voice_mem": "auto"}, view="hdmi", mem="tight")
        self.hotkey()
        self.assertEqual(a.vstate, "active")
        self.assertEqual(a.voice_info(self.clock.now)[0], a.t("v_i_hdmi"))

    def test_watchdog_stops_on_low_memory(self):
        a = self.make()
        self.hotkey()
        self.ready()
        a.guard = lambda: dict(voice.test_snapshot([]), avail=20.0)
        self.tick(app.VOICE_WATCH)
        self.assertEqual(self.worker.sent, ["cancel", "KILL"])
        self.assertEqual((a.mode, a.toast), ("keyboard", a.t("v_oom_toast")))


class VoiceCatchUpTest(VoiceBase):
    """The microphone opens before the model loads: at "ready" the worker
    holds all that audio and reports it as lag until it is decoded. That is
    not even called slow while the lag falls (voice._Tracker.behind); a lag
    that does not fall, or falling behind later, is said on the info line,
    and dictation goes on: it catches up in the pauses between sentences.
    Only voice.LAG_HARD stops it, before the worker would drop audio, and
    that stop finishes the dictation as Ctrl+Alt+V does: what was heard is
    still typed, and the model stays."""

    # The spread of the readings: Moonshine's lag_s depends on where its
    # 1 s pass is when the event goes out (0.2-1.0 s while keeping up,
    # emulated); Vosk's first decode came about 1 s late, emulated.
    JITTER = (0.0, 0.45, 0.9)

    def run_lag(self, lags, step=0.5):
        """An audio event with each lag_s, every `step` s, and new words
        (no silence stop); the info lines on the way."""
        infos = []
        for k, lag in enumerate(lags):
            self.worker.push({"ev": "audio", "level": 3, "lag_s": lag},
                             {"ev": "partial", "text": "palabra %d" % k})
            self.tick(step)
            infos.append(self.a.voice_info(self.clock.now))
            if self.a.vstate != "active":
                break                   # (stopped: the microphone is closing)
        return [info and info[0] for info in infos]

    def start(self, engine, backlog=0):
        a = self.make(settings={"voice_engine": engine})
        self.hotkey()
        self.ready(backlog=backlog)
        self.assertEqual(self.worker.engine, engine)
        return a

    def cold_start(self, load, rtf, seconds, jitter=JITTER, step=0.5):
        """The lag readings of a decoder at real-time factor rtf working
        through `load` s of backlog: it clears 1 - rtf s of it per s (what
        Moonshine's 1 s passes did, emulated; slower than 1/rtf - 1, so
        harder on the rule), and grows by rtf - 1 when rtf > 1."""
        out = []
        for k in range(1, int(seconds / step) + 1):
            base = max(0.1, load - (1 - rtf) * step * k)
            out.append(base + jitter[k % len(jitter)])
        return out

    def test_a_cold_start_that_falls_is_never_stopped(self):
        # The device: Moonshine 0.88, Vosk 0.44-0.63. Up to 0.9 is allowed,
        # with backlogs of a fast load (3.5 s) to a slow one (10 s), until
        # the backlog is gone (100 s at 0.9).
        for engine in voicemodels.ENGINES:
            for load in (3.5, 7.0, 10.0):
                for rtf in (0.44, 0.63, 0.88, 0.9):
                    a = self.start(engine, backlog=load)
                    seconds = min(110.0, load / (1 - rtf) + 10)
                    infos = self.run_lag(self.cold_start(load, rtf, seconds))
                    why = (engine, load, rtf)
                    self.assertNotIn("KILL", self.worker.sent, why)
                    self.assertEqual((a.mode, a.vstate), ("voice", "active"), why)
                    self.assertEqual(set(infos) - {None}, set(), why)    # not even "slow"
                    self.assertFalse(self.worker.catching_up, why)       # caught up

    def test_a_cold_start_that_does_not_fall_is_only_said(self):
        # A real-time factor of 1 or more: the backlog stays (or grows).
        # The worst case for the rule: every reading at the bottom of its
        # spread. Said within about 15 s of "ready" with Vosk, 27.5 s with
        # Moonshine (its spread grows with its longest pass, CATCHUP_MAX_S);
        # dictation goes on. (A backlog that stays under the slow line is
        # never said: Moonshine's 2 s at 1.0, by then its usual rules.)
        for engine, within in (("vosk", 15.0), ("moonshine", 27.5)):
            for load in (2.0, 5.0, 8.0):
                for rtf in (1.0, 1.05, 1.2):
                    a = self.start(engine, backlog=load)
                    infos = self.run_lag(self.cold_start(load, rtf, 40, jitter=(0.0,)))
                    why = (engine, load, rtf)
                    self.assertEqual(self.worker.sent, [], why)
                    self.assertEqual((a.mode, a.vstate), ("voice", "active"), why)
                    slow = a.t(app.VOICE_SLOW_TEXTS[engine])
                    if rtf == 1.0 and load < self.worker.lag_slow():
                        self.assertNotIn(slow, infos, why)
                    else:
                        self.assertIn(slow, infos[:int(within / 0.5)], why)

    def test_a_cold_start_that_grows_to_the_hard_limit_is_stopped(self):
        # 20 s of backlog that grows by 0.2 s per s: LAG_HARD 20 s later.
        for engine in voicemodels.ENGINES:
            a = self.start(engine, backlog=20.0)
            ready = self.clock.now
            self.run_lag(self.cold_start(20.0, 1.2, 40, jitter=(0.0,)))
            self.assertEqual(self.worker.sent, ["stop"], engine)
            self.assertGreaterEqual(self.clock.now - ready, 20.0 - 1e-6, engine)
            self.assertLessEqual(self.clock.now - ready, 20.0 + app.VOICE_WATCH + 0.5, engine)
            self.assertEqual((a.mode, a.vstate), ("voice", "stopping"), engine)
            self.assertEqual(a.toast, a.t(app.VOICE_LAG_TOASTS[engine]), engine)

    def test_the_lag_toast_per_engine(self):
        # Moonshine falls behind for want of CPU: try the light engine.
        # Vosk is light already: there it is memory (today's words).
        self.assertEqual(app.VOICE_LAG_TOASTS, {"moonshine": "v_lag_toast",
                                                "vosk": "v_oom_toast"})
        self.assertEqual(app.VOICE_SLOW_TEXTS, {"moonshine": "v_i_behind",
                                                "vosk": "v_i_slow"})

    def test_steady_state_boundaries(self):
        # Caught up (no backlog), each engine's lag that stays: below
        # LAG_SLOW nothing, from there the notice and no stop (4 s stopped
        # dictation before 0.3.0~test2), at LAG_HARD the stop.
        cases = {"moonshine": ((1.0, None), (2.4, None), (2.6, "v_i_behind"),
                               (4.1, "v_i_behind"), (12.0, "v_i_behind"),
                               (voice.LAG_HARD - 0.1, "v_i_behind"), (voice.LAG_HARD, "stop")),
                 "vosk": ((0.5, None), (1.4, None), (1.6, "v_i_slow"), (3.1, "v_i_slow"),
                          (voice.LAG_HARD - 0.1, "v_i_slow"), (voice.LAG_HARD, "stop"))}
        for engine, steady in cases.items():
            for lag, expected in steady:
                a = self.start(engine)
                infos = self.run_lag([lag] * 20)
                why = (engine, lag)
                if expected == "stop":
                    self.assertEqual(self.worker.sent, ["stop"], why)
                    self.assertEqual(a.toast, a.t(app.VOICE_LAG_TOASTS[engine]), why)
                else:
                    self.assertEqual(self.worker.sent, [], why)
                    self.assertEqual(set(infos), {a.t(expected) if expected else None}, why)

    def test_falling_behind_without_pause_stops_only_at_the_hard_limit(self):
        # 1 s more lag every second (nothing is ever decoded): the notice,
        # then the stop at the first check at LAG_HARD (checks every
        # VOICE_WATCH s), long before the worker's buffer is full.
        self.assertEqual(app.VOICE_WATCH, 2.0)          # (voice.LAG_HARD's margin counts on it)
        for engine in voicemodels.ENGINES:
            a = self.start(engine)
            start = self.clock.now
            infos = self.run_lag([0.5 * k for k in range(1, 80)])
            self.assertIn(a.t(app.VOICE_SLOW_TEXTS[engine]), infos, engine)
            self.assertEqual(self.worker.sent, ["stop"], engine)
            self.assertGreaterEqual(self.clock.now - start, voice.LAG_HARD - 1e-6, engine)
            self.assertLessEqual(self.clock.now - start, voice.LAG_HARD + app.VOICE_WATCH + 1e-6,
                                 engine)
            self.assertLess(self.worker.lag, voice.WORKER_BUFFER_S, engine)
            self.assertEqual(a.toast, a.t(app.VOICE_LAG_TOASTS[engine]), engine)

    def test_the_hard_limit_stop_types_what_was_heard(self):
        # The stop at LAG_HARD is Ctrl+Alt+V's: the microphone closes, the
        # worker decodes what it holds (under its buffer: nothing dropped)
        # and it is all typed, with a key pressed meanwhile after it. The
        # model stays loaded; the next check finds nothing more to stop.
        for engine in voicemodels.ENGINES:
            a = self.start(engine)
            self.worker.push({"ev": "partial", "text": "hola"})
            self.tick()
            self.run_lag([voice.LAG_HARD] * 6)
            self.assertEqual((self.worker.sent, a.vstate), (["stop"], "stopping"), engine)
            self.keys(app.KEY_ENTER)                   # held: after what was said
            a.handle_key(app.KEY_ENTER, UP)
            a.daemon.sent.clear()
            self.worker.push({"ev": "mic_closed"})
            self.tick(app.VOICE_WATCH)
            self.assertEqual(self.worker.sent, ["stop"], engine)     # said once
            self.worker.push({"ev": "final", "text": "hola"}, {"ev": "final", "text": "adiós"},
                             {"ev": "idle", "reason": "stop", "rss_mb": 120, "lost_s": 0})
            self.tick()
            self.typed(index=0)
            self.tick()
            self.typed(index=1)
            self.tick()
            msgs = [m[:1] for m in a.daemon.sent if m[:1] in (b"T", b"K")]
            self.assertEqual(msgs[:2], [b"T", b"T"], engine)
            self.assertIn(keymap.USAGE_ENTER, [r[2] for r in self.keys_sent()], engine)
            self.assertEqual((a.mode, a.toast), ("keyboard", a.t(app.VOICE_LAG_TOASTS[engine])))
            self.assertNotIn("KILL", self.worker.sent, engine)
            self.assertIs(a.worker, self.worker, engine)               # the model stays
            self.hotkey()                               # and listens again at once
            self.assertEqual((a.vstate, self.worker.sent[-1]), ("active", "listen"), engine)

    def test_sentences_back_to_back_catch_up_in_the_pauses(self):
        # The first test on the device: Moonshine at 2-3.5 cores, sentences
        # read one after the other. The lag climbs while one is read (here
        # by 0.5 s per s, to 9 s) and falls in the pause after it; 4 s
        # stopped dictation after 1m45s. Now: said, and never stopped.
        a = self.start("moonshine")
        lags = []
        for _ in range(8):                              # 8 sentences of 15 s, pauses of 4 s
            lags += [1.0 + 0.25 * k for k in range(1, 31)]
            lags += [9.0 - 2.0 * k for k in range(1, 5)]
        infos = self.run_lag(lags)
        self.assertEqual(self.worker.sent, [])
        self.assertEqual((a.mode, a.vstate), ("voice", "active"))
        self.assertIn(a.t("v_i_behind"), infos)
        self.assertIsNone(infos[-1])                    # caught up in the last pause

    def test_the_next_dictation_has_no_backlog_left(self):
        # The load's backlog was the first dictation's: a second one, with
        # the model kept warm, is judged on its own lag at once.
        a = self.start("moonshine", backlog=8.0)
        self.run_lag([7.8, 7.6])
        self.hotkey()                                  # finish
        self.worker.push({"ev": "mic_closed"},
                         {"ev": "idle", "reason": "stop", "rss_mb": 1, "lost_s": 0})
        self.tick()
        self.assertEqual(a.mode, "keyboard")
        self.hotkey()                                  # again, 1.5 s after "ready"
        self.worker.push({"ev": "listening", "recorder": "pw-record"})
        infos = self.run_lag([5.0] * 6)
        self.assertEqual(infos[-1], a.t("v_i_behind"))     # behind at once: no allowance
        self.assertEqual(self.worker.sent, ["stop", "listen"])

    def test_a_stop_while_catching_up(self):
        a = self.make()
        self.hotkey()
        self.ready(backlog=8.0)
        self.run_lag([7.5, 7.1])
        self.hotkey()                                  # finish: the rest is only decoded
        self.worker.push({"ev": "mic_closed"})         # (no audio events from here on)
        for _ in range(30):
            self.tick(0.5)
        self.assertEqual(self.worker.sent, ["stop"])
        self.worker.push({"ev": "final", "text": "hola"},
                         {"ev": "idle", "reason": "stop", "rss_mb": 1, "lost_s": 0})
        self.tick()
        self.typed()
        self.tick()
        self.assertEqual((a.mode, a.toast), ("keyboard", ""))


class VoiceTapOnlyTest(VoiceBase):
    """Ctrl+Alt+V starts a dictation and the next one finishes it, however
    long either is held: there is no push-to-talk. V's release and repeat
    are ours, and a V that reads up and down again is the same press."""

    def test_a_bounce_with_ctrl_alt_still_held(self):
        # The natural grip: Ctrl+Alt+V all held. A held V reads up for up
        # to 289 ms while the device is tilted: that is no second Ctrl+Alt+V.
        a = self.make()
        for code in CTRL_ALT + (app.KEY_V,):
            a.handle_key(code, DOWN)
        self.ready()
        self.tick(0.6)
        a.handle_key(app.KEY_V, UP)
        self.tick(0.2)
        a.handle_key(app.KEY_V, DOWN)                  # Ctrl and Alt are still down
        self.tick(0.29)
        a.handle_key(app.KEY_V, UP)
        self.tick(5)
        self.assertEqual((self.worker.sent, a.vstate), ([], "active"))
        self.assertEqual(self.keys_sent(), [])

    def test_a_bounce_after_ctrl_alt_went_up_types_no_v(self):
        a = self.make()
        self.hotkey(hold=0.8)
        self.ready()
        self.clock.now += app.VOICE_BOUNCE - 0.05
        a.handle_key(app.KEY_V, DOWN)                  # V alone, read down again
        a.handle_key(app.KEY_V, REPEAT)
        a.handle_key(app.KEY_V, UP)
        self.assertEqual((self.worker.sent, a.vstate), ([], "active"))
        self.assertEqual(self.keys_sent(), [])
        # Later, V alone is a v for the PC, as any key while dictating.
        self.clock.now += app.VOICE_BOUNCE + 0.05
        self.keys(app.KEY_V)
        self.assertEqual([r[2] for r in self.keys_sent()], [keymap.USAGES[app.KEY_V]])

    def test_a_new_chord_after_the_bounce_time_is_the_next_press(self):
        a = self.make()
        self.hotkey()
        self.ready()
        self.clock.now += app.VOICE_BOUNCE
        self.hotkey()
        self.assertEqual((self.worker.sent, a.vstate), (["stop"], "stopping"))

    def press_chord(self, gap):
        """Ctrl+Alt+V held, the whole chord read up then down again `gap` s
        later (tilting the device), Ctrl and Alt back before the V."""
        a = self.a
        for code in CTRL_ALT + (app.KEY_V,):
            a.handle_key(code, DOWN)
        self.ready()
        self.clock.now += 0.5
        for code in (app.KEY_V,) + CTRL_ALT:
            a.handle_key(code, UP)
        self.clock.now += gap
        for code in CTRL_ALT + (app.KEY_V,):
            a.handle_key(code, DOWN)

    def test_a_bounce_of_the_whole_chord_is_the_same_press(self):
        # Every held key reads up and down again: Ctrl and Alt coming back
        # first are no new Ctrl+Alt+V, the dictation just started goes on.
        a = self.make()
        self.press_chord(0.1)
        self.assertEqual((self.worker.sent, a.vstate), ([], "active"))
        self.assertEqual(self.keys_sent(), [])
        a.handle_key(app.KEY_V, UP)
        self.tick(5)
        self.assertEqual((self.worker.sent, a.vstate), ([], "active"))
        # Another key in between still makes the next V a new press.
        a.handle_key(app.KEY_LEFTCTRL, UP)
        a.handle_key(app.KEY_LEFTALT, UP)
        self.keys(app.KEY_B)
        self.keys(app.KEY_B, value=UP)
        for code in CTRL_ALT + (app.KEY_V,):
            a.handle_key(code, DOWN)
        self.assertEqual((self.worker.sent, a.vstate), (["stop"], "stopping"))

    def test_another_modifier_then_v_right_after_is_a_v_for_the_pc(self):
        # Only the chord's own Ctrl and Alt read down again with its V: a
        # Shift+V (or Win+V, AltGr+V) right after the hotkey is a key for
        # the PC.
        for mod in (app.KEY_LEFTSHIFT, 125, 100):     # (125 left GUI, 100 right Alt)
            a = self.make()
            self.hotkey()
            self.ready()
            self.hotkey()                              # finished
            self.worker.push({"ev": "mic_closed"},
                             {"ev": "idle", "reason": "stop", "rss_mb": 120, "lost_s": 0})
            self.tick()
            self.assertEqual(a.mode, "keyboard")
            self.clock.now += 0.15                     # well within VOICE_BOUNCE
            a.handle_key(mod, DOWN)
            a.handle_key(app.KEY_V, DOWN)
            a.handle_key(app.KEY_V, UP)
            a.handle_key(mod, UP)
            self.assertEqual([r[2] for r in self.keys_sent()], [keymap.USAGES[app.KEY_V]], mod)
            self.assertNotEqual(self.keys_sent()[0][0], 0, mod)     # with the modifier

    def test_after_the_bounce_time_the_whole_chord_is_the_next_press(self):
        a = self.make()
        self.press_chord(app.VOICE_BOUNCE)
        self.assertEqual((self.worker.sent, a.vstate), (["stop"], "stopping"))

    def test_held_while_the_desktop_pauses(self):
        # Before 0.3.0~test2 letting go of a long press here cancelled the
        # attempt (and the pause, while LightDM was already stopping).
        a = self.make(settings={"voice_mem": "auto"}, view="available", hints=(app.PAUSE_CHOICE,))
        self.hotkey(hold=1.0)
        self.assertEqual((a.mode, a.vstate), ("voice", "pausing"))
        self.tick()
        self.assertEqual(a.desk.calls, [("start", None)])
        a.desk.events.append("paused")
        self.tick()
        self.tick(app.DESK_SETTLE)
        self.assertEqual(a.vstate, "active")
        self.assertTrue(self.worker.listen_arg)
        self.hotkey(hold=1.0)                          # the next press finishes it
        self.assertEqual(self.worker.sent, ["stop"])

    def test_v_still_held_through_a_reconnect(self):
        # The PC drops a phrase, Enter reconnects with V still down:
        # letting go of that V must not abandon the retype.
        a = self.make()
        for code in CTRL_ALT + (app.KEY_V,):
            a.handle_key(code, DOWN)
        for code in CTRL_ALT:
            a.handle_key(code, UP)
        self.ready()
        self.tick(0.6)
        self.worker.push({"ev": "final", "text": "hola"})
        self.tick()
        feed_status(a, **dict(CONNECTED, state="idle", host=None))
        self.typed("lost", sent=0)
        self.tick()
        self.assertEqual(a.vstate, "paused_pc")
        self.assertTrue(a.vuntyped)
        a.handle_key(app.KEY_ENTER, DOWN)              # reconnect, V still held
        a.handle_key(app.KEY_ENTER, UP)
        self.assertEqual(a.vstate, "waitpc")
        self.tick(0.5)
        a.handle_key(app.KEY_V, UP)
        self.assertEqual((a.mode, a.vstate), ("voice", "waitpc"))
        n = len(self.typing_msgs())
        feed_status(a, **CONNECTED)
        self.tick()
        self.assertGreater(len(self.typing_msgs()), n)  # "hola" is typed again
        self.assertEqual(self.keys_sent(), [])

    def test_held_while_the_pc_connects(self):
        a = self.make(status=dict(CONNECTED, state="idle", host=None))
        self.hotkey(hold=1.0)
        self.assertEqual((a.mode, a.vstate), ("voice", "waitpc"))
        feed_status(a, **CONNECTED)
        self.tick()
        self.assertEqual((a.vstate, len(self.workers)), ("active", 1))


class VoiceMemoryTextsTest(VoiceBase):
    def test_a_vnc_or_rdp_viewer_is_not_called_hdmi(self):
        a = self.make(settings={"voice_mem": "auto"}, view="remote", mem="refuse")
        self.hotkey()
        self.assertEqual((a.screen, a.vnomem), ("voice_nomem", "remote"))
        _, _, lines, _ = a.voice_screen_texts()
        self.assertEqual([text for text, _ in lines[1:]], [a.t("v_none_2r"), a.t("v_none_3r")])
        a = self.make(settings={"voice_mem": "auto"}, view="remote", mem="tight")
        self.hotkey()
        self.assertEqual(a.vstate, "active")
        self.assertEqual(a.voice_info(self.clock.now)[0], a.t("v_i_remote"))
        a = self.make(settings={"voice_mem": "auto"}, view="hdmi", mem="refuse")
        self.hotkey()
        self.assertEqual(a.vnomem, "hdmi")

    def test_never_only_advises_a_pause_that_would_help(self):
        a = self.make(settings={"voice_mem": "never"}, view="available")
        a.guard = lambda: dict(voice.test_snapshot([]), avail=40.0)    # short even paused
        self.hotkey()
        self.assertEqual((a.screen, a.vnomem), ("voice_nomem", "paused"))
        a = self.make(settings={"voice_mem": "never"}, view="available", mem="refuse")
        self.hotkey()
        self.assertEqual(a.vnomem, "never")            # a pause would make it work


class VoiceDeskBackTest(VoiceBase):
    """A dictation asked for while our last pause is still ending (the other
    apps starting again one by one, then LightDM) waits for it, then decides
    as usual: never a model loaded without the pause in Always mode, and no
    "low memory" for memory that is only being taken back. The pause lasts
    until AirKeys closes: here "Pause desktop" goes to Never (it ends at
    once) and back to Always, with the model unloaded meanwhile."""

    def paused_then_ended(self, views):
        a = self.make(settings={"voice_mem": "auto", "voice_extra": "on"}, view="available",
                      hints=(app.PAUSE_CHOICE,), desk=FakeDesk(slow_end=True))
        a.desk_view = lambda: views[0]
        self.hotkey()
        a.desk.events.append("paused")
        self.tick()
        self.tick(app.DESK_SETTLE)
        self.ready()
        self.hotkey()
        self.worker.push({"ev": "idle", "reason": "stop", "rss_mb": 1, "lost_s": 0},
                         {"ev": "unloaded", "reason": "idle"}, {"ev": "exit", "code": 0})
        self.tick()
        self.assertEqual((a.desk.state, a.worker), ("paused", None))
        a.open_voice_menu("mem")
        with mock.patch.object(app, "save_settings"):
            a.handle_key(app.KEY_LEFT, DOWN)        # Always -> Never: it ends now
            self.assertEqual((a.desk.state, a.desk.calls[-1]), ("ending", "end"))
            a.handle_key(app.KEY_RIGHT, DOWN)       # and back to Always
        self.assertEqual(a.settings["voice_mem"], "auto")
        a.screen = "main"
        views[0] = "paused"                         # what the helper says meanwhile
        return a

    def test_waits_for_the_pause_to_end_then_pauses_again(self):
        views = ["available"]
        a = self.paused_then_ended(views)
        self.hotkey()
        self.assertEqual((a.mode, a.vstate), ("voice", "pausing"))
        self.assertEqual(len(self.workers), 1)      # no model without the pause
        self.assertEqual(a.voice_status(), (a.t("v_st_back"), app.YELLOW))
        self.assertEqual(a.voice_hint(), "upd_cancel_hint")
        self.tick(2.0)
        self.assertEqual(len(self.workers), 1)
        a.desk.events.append("resumed")             # all started again; LightDM still starting
        views[0] = "inactive"
        self.tick()
        self.tick(app.DESK_BACK_POLL)
        self.assertEqual((a.vstate, len(self.workers)), ("pausing", 1))
        self.assertEqual(a.screen, "main")          # not the low-memory screen
        views[0] = "available"
        self.tick(app.DESK_BACK_POLL)
        self.assertEqual(a.desk.calls[-1], ("start", None, "extra"))     # paused again
        self.assertEqual(a.voice_status()[0], a.t("v_st_pausing"))
        a.desk.events.append("paused")
        self.tick()
        self.tick(app.DESK_SETTLE)
        self.assertEqual((a.vstate, len(self.workers)), ("active", 2))

    def test_the_wait_is_bounded_and_can_be_cancelled(self):
        views = ["available"]
        a = self.paused_then_ended(views)
        self.hotkey()
        self.assertEqual(a.vstate, "pausing")
        self.keys(app.KEY_ESC)                      # Esc: dictation ends, nothing loads
        self.assertEqual(a.mode, "keyboard")
        self.tick(app.DESK_BACK_WAIT)
        self.assertEqual(len(self.workers), 1)
        # A pause that never ends: after DESK_BACK_WAIT, as before (here,
        # enough memory without it).
        self.hotkey()
        self.tick(app.DESK_BACK_WAIT - 1)
        self.assertEqual(len(self.workers), 1)
        self.tick(1)
        self.assertEqual((a.vstate, len(self.workers)), ("active", 2))
        self.assertEqual(a.desk.calls.count("end"), 1)

    def test_waits_after_an_attempt_that_never_paused(self):
        # The helper may have stopped LightDM before the attempt ended
        # (cancelled, timed out, failed): systemd starts it again, and a
        # dictation asked for meanwhile waits for it as after a pause.
        for how in ("never", "timeout", "error"):
            views = ["available"]
            desk = FakeDesk(result=None if how == "never" else how)
            a = self.make(settings={"voice_mem": "auto"}, view="available", mem="tight",
                          hints=(app.PAUSE_CHOICE,), desk=desk)
            a.desk_view = lambda: views[0]
            self.hotkey()
            self.assertEqual(a.vstate, "pausing")
            if how == "never":
                self.keys(app.KEY_ESC)              # left; the pause goes on starting
                self.assertEqual((a.mode, desk.state), ("keyboard", "starting"))
                a.open_voice_menu("mem")
                with mock.patch.object(app, "save_settings"):
                    a.handle_key(app.KEY_LEFT, DOWN)
                a.screen = "main"
                self.assertEqual(desk.calls[-1], "end")
            else:
                desk.events.append("failed")
            views[0] = "inactive"                   # LightDM starting again
            self.tick()
            self.assertEqual((a.mode, desk.state), ("keyboard", "off"), how)
            self.assertEqual(a.vdesk_back_at, self.clock.now, how)
            self.hotkey()
            self.assertEqual((a.vstate, self.workers), ("pausing", []), how)
            self.assertEqual(a.voice_status()[0], a.t("v_st_back"), how)
            self.tick(app.DESK_BACK_POLL)
            self.assertEqual(self.workers, [], how)
            views[0] = "available"
            self.tick(app.DESK_BACK_POLL)
            # Then as usual: without the pause after a failed one (or with
            # Never), slowly with this memory.
            self.assertEqual((a.vstate, len(self.workers)), ("active", 1), how)
            self.assertEqual(desk.calls.count(("start", None)), 1, how)
            self.assertEqual(a.voice_info(self.clock.now)[0], a.t("v_i_tight"), how)

    def test_a_password_failure_does_not_wait(self):
        desk = FakeDesk(start_result=False, result="denied")
        a = self.make(settings={"voice_mem": "auto"}, view="available", mem="tight",
                      hints=(app.PAUSE_CHOICE,), desk=desk)
        started = a.vdesk_back_at                   # (AirKeys' start: see VoiceDeskStartTest)
        self.hotkey()
        self.assertEqual(a.vdesk_back_at, started)
        self.assertEqual((a.vstate, len(self.workers)), ("active", 1))

    def test_sudo_failures_reported_later_do_not_wait(self):
        # The helper's answers come as a "failed" event: only an attempt
        # that may have stopped LightDM (cancelled, timeout, error) waits.
        for result in ("password", "badpass", "denied", "hdmi", "unsupported"):
            desk = FakeDesk()
            views = ["available"]
            a = self.make(settings={"voice_mem": "auto"}, view="available", mem="tight",
                          hints=(app.PAUSE_CHOICE,), desk=desk)
            a.desk_view = lambda: views[0]
            self.tick(app.DESK_BACK_WAIT)           # (AirKeys has been open for a while)
            started = a.vdesk_back_at
            self.hotkey()
            self.assertEqual(a.vstate, "pausing", result)
            desk.result = result
            desk.events.append("failed")
            self.tick()
            self.assertEqual(a.vdesk_back_at, started, result)
            a.screen, a.password = "main", ""
            if a.mode == "voice":
                a.voice_leave_now()
            if self.workers:
                self.worker.push({"ev": "exit", "code": 0})
                self.tick()
            views[0] = "inactive"
            desk.start_result = False
            self.hotkey()
            self.assertIsNone(a.vdesk_wait, result)
            self.assertNotEqual(a.voice_status()[0], a.t("v_st_back"), result)

    def test_a_left_attempt_that_fails_is_remembered(self):
        # Esc while pausing; the helper fails later (its own timeout): the
        # next dictation waits for LightDM, then loads without another try.
        desk = FakeDesk()
        a = self.make(settings={"voice_mem": "auto"}, view="available", mem="tight",
                      hints=(app.PAUSE_CHOICE,), desk=desk)
        self.hotkey()
        self.keys(app.KEY_ESC)
        self.assertEqual((a.mode, desk.state), ("keyboard", "starting"))
        self.tick(desktop.START_TIMEOUT)
        desk.result = "error"
        desk.events.append("failed")
        self.tick()
        self.assertTrue(a.vno_repause)
        self.tick(app.DESK_BACK_WAIT)
        self.hotkey()
        self.assertEqual((a.vstate, len(self.workers)), ("active", 1))
        self.assertEqual(desk.calls, [("start", None)])


class VoiceDeskLifetimeTest(VoiceBase):
    """Once started, the desktop pause lasts until AirKeys closes: not as
    long as the model, nor a dictation. Only an HDMI display, "Pause
    desktop" set to Never, or AirKeys closing end it."""

    def paused(self, **kw):
        settings = dict({"voice_mem": "auto"}, **kw.pop("settings", {}))
        a = self.make(settings=settings, view="available", hints=(app.PAUSE_CHOICE,), **kw)
        self.hotkey()
        a.desk.events.append("paused")
        self.tick()
        self.tick(app.DESK_SETTLE)
        self.ready()
        self.assertEqual((a.vstate, a.desk.state), ("active", "paused"))
        return a

    def still_paused(self, why):
        self.assertEqual((self.a.desk.state, self.a.desk.calls), ("paused", [("start", None)]),
                         why)

    def test_it_outlives_the_dictations_and_the_model(self):
        a = self.paused()
        self.keys(app.KEY_ESC)                      # a dictation cancelled
        self.tick()
        self.still_paused("cancelled")
        self.hotkey()                               # another, finished
        self.assertEqual(self.worker.sent[-1], "listen")
        self.hotkey()
        self.worker.push({"ev": "mic_closed"},
                         {"ev": "idle", "reason": "stop", "rss_mb": 1, "lost_s": 0})
        self.tick()
        self.still_paused("finished")
        self.worker.push({"ev": "unloaded", "reason": "idle"}, {"ev": "exit", "code": 0})
        self.tick(voice.IDLE_S)                     # the model's keep-warm is over
        self.tick()
        self.assertIsNone(a.worker)
        self.still_paused("unloaded")
        # The next dictation loads straight away: the memory as it is, no
        # second pause.
        self.hotkey()
        self.assertEqual((a.vstate, len(self.workers)), ("active", 2))
        self.still_paused("loaded again")
        self.assertEqual(a.voice_info(self.clock.now)[0], a.t("v_i_desk"))

    def test_too_little_memory_while_it_holds_says_even_paused(self):
        a = self.paused()
        a.voice_leave_now()
        self.worker.push({"ev": "exit", "code": 0})
        self.tick()
        a.guard = lambda: voice.test_snapshot(["mem:refuse"])
        self.hotkey()
        self.assertEqual((a.screen, a.vnomem), ("voice_nomem", "paused"))
        _, _, lines, _ = a.voice_screen_texts()
        self.assertEqual(lines[1][0], a.t("v_none_2"))
        self.still_paused("nomem")

    def test_it_outlives_a_lag_stop_and_voice_off(self):
        a = self.paused()
        self.worker.push({"ev": "audio", "level": 3, "lag_s": voice.LAG_HARD + 1})
        self.tick(app.VOICE_WATCH)
        self.assertEqual((a.vstate, self.worker.sent), ("stopping", ["stop"]))
        self.worker.push({"ev": "mic_closed"},
                         {"ev": "idle", "reason": "stop", "rss_mb": 120, "lost_s": 0})
        self.tick()
        self.assertEqual(a.mode, "keyboard")
        self.still_paused("lag")
        self.hotkey()                               # the same model listens again
        self.assertEqual((a.vstate, len(self.workers)), ("active", 1))
        a.voice_leave_now()
        a.settings["voice_engine"] = "vosk"
        a.voice_engine_changed("moonshine")         # another engine: that model goes
        self.assertEqual(self.worker.sent[-1], "quit")
        self.worker.push({"ev": "unloaded", "reason": "quit"}, {"ev": "exit", "code": 0})
        self.tick()
        self.still_paused("engine")
        a.settings["voice_engine"] = "moonshine"
        self.hotkey()
        self.ready()
        a.voice_leave_now()
        with mock.patch.object(app, "save_settings"):
            a.cycle_voice(1)                        # Spanish -> English: that model goes
            self.assertEqual(self.worker.sent[-1], "quit")
            self.worker.push({"ev": "unloaded", "reason": "quit"}, {"ev": "exit", "code": 0})
            self.tick()
            self.still_paused("language")
            a.cycle_voice(1)                        # English -> Off
        self.assertEqual(a.settings["voice"], "off")
        self.tick()
        self.still_paused("voice off")

    def test_esc_while_pausing_lets_it_finish_and_stay(self):
        a = self.make(settings={"voice_mem": "auto"}, view="available", hints=(app.PAUSE_CHOICE,))
        self.hotkey()
        self.keys(app.KEY_ESC)                      # before "paused": the attempt is left
        self.assertEqual((a.mode, a.desk.state), ("keyboard", "starting"))
        self.tick()
        self.assertEqual(a.desk.calls, [("start", None)])   # no stop and start of LightDM
        a.desk.events.append("paused")
        self.tick()
        self.tick(app.DESK_SETTLE)
        self.assertEqual((a.desk.state, self.workers, a.mode), ("paused", [], "keyboard"))
        self.hotkey()                               # later: straight to the model
        self.assertEqual((a.vstate, len(self.workers)), ("active", 1))
        self.assertEqual(a.desk.calls, [("start", None)])

    def test_a_dictation_while_it_still_starts_joins_it(self):
        a = self.make(settings={"voice_mem": "auto"}, view="available", hints=(app.PAUSE_CHOICE,))
        self.hotkey()
        self.hotkey()                               # pressed again: the attempt is left
        self.assertEqual((a.mode, a.desk.state), ("keyboard", "starting"))
        self.hotkey()                               # and asked for again before "paused"
        self.assertEqual((a.mode, a.vstate, self.workers), ("voice", "pausing", []))
        self.assertEqual(a.voice_status()[0], a.t("v_st_pausing"))
        a.desk.events.append("paused")
        self.tick()
        self.tick(app.DESK_SETTLE)
        self.assertEqual((a.vstate, len(self.workers)), ("active", 1))
        self.assertEqual(a.desk.calls, [("start", None)])

    def test_never_ends_it_at_once(self):
        a = self.paused(settings={"voice_extra": "on"})
        a.voice_leave_now()
        a.open_voice_menu("mem")
        self.assertEqual(a.voice_menu_footer(FakeDraw(), "mem"),
                         (a.t("v_f_desk_now"), app.YELLOW))
        with mock.patch.object(app, "save_settings"):
            a.handle_key(app.KEY_RIGHT, DOWN)       # Always -> Ask: it stays
            self.assertEqual(a.desk.state, "paused")
            a.handle_key(app.KEY_RIGHT, DOWN)       # Ask -> Never: it ends now
        self.assertEqual((a.settings["voice_mem"], a.desk.calls[-1]), ("never", "end"))
        self.tick()
        self.assertEqual(a.desk.state, "off")
        self.assertTrue(a.has_notice("v_desk_back"))
        self.assertEqual(len(self.workers), 1)      # the model stays loaded

    def test_the_other_apps_setting_waits_for_the_next_pause(self):
        a = self.paused()
        a.open_voice_menu("extra")
        with mock.patch.object(app, "save_settings"):
            a.handle_key(app.KEY_RIGHT, DOWN)
        self.assertEqual(a.settings["voice_extra"], "on")
        self.still_paused("extra")                  # never redone while it holds

    def test_hdmi_ends_it_and_it_is_not_paused_again_while_connected(self):
        a = self.paused()
        a.desk.hdmi = True
        self.tick()
        self.assertEqual(self.worker.sent, ["stop"])
        self.worker.push({"ev": "mic_closed"},
                         {"ev": "idle", "reason": "stop", "rss_mb": 120, "lost_s": 0})
        self.tick()
        self.assertEqual(self.worker.sent, ["stop", "KILL"])
        self.assertEqual((a.desk.calls[-1], a.toast), ("end", a.t("v_desk_hdmi")))
        self.worker.push({"ev": "exit", "code": -9})
        self.tick()
        a.desk_view = lambda: "hdmi"
        self.hotkey()
        self.assertEqual((a.vstate, len(self.workers)), ("active", 2))
        self.assertEqual(a.desk.calls.count(("start", None)), 1)
        self.assertEqual(a.desk.state, "off")

    def test_hdmi_keeps_what_was_heard(self):
        # A phrase being typed is not cut, and what is being heard is still
        # recognized and typed, all with the desktop paused (the model has
        # its memory); then the worker goes and the desktop comes back.
        a = self.paused()
        self.worker.push({"ev": "final", "text": "hola que tal"},
                         {"ev": "partial", "text": "esto tambien"})
        self.tick()
        self.assertTrue(a.typer.busy)
        a.desk.hdmi = True
        self.tick()
        self.assertNotIn({"cmd": ipc.TYPE_STOP}, a.daemon.commands())
        self.assertEqual((self.worker.sent, a.desk.state), (["stop"], "paused"))
        a.toast = ""
        self.tick(1)
        self.assertEqual((a.desk.calls, a.toast), ([("start", None)], ""))   # (handled once)
        self.worker.push({"ev": "mic_closed"}, {"ev": "final", "text": "esto tambien"},
                         {"ev": "idle", "reason": "stop", "rss_mb": 120, "lost_s": 0})
        self.tick()
        self.assertEqual(len(self.typing_msgs()), 2)             # both phrases
        self.assertEqual((self.worker.sent, a.desk.calls[-1]), (["stop", "KILL"], "end"))
        self.assertNotIn({"cmd": ipc.TYPE_STOP}, a.daemon.commands())
        self.typed(index=0)
        self.typed(index=1)
        self.tick()
        self.assertEqual(a.mode, "keyboard")
        self.assertFalse(a.has_notice("v_desk_back"))            # (the HDMI toast said it)

    def test_hdmi_while_the_model_loads_or_before_listening_ends_it_at_once(self):
        # Loading: finishing would load the whole model first.
        a = self.make(settings={"voice_mem": "auto"}, view="available", hints=(app.PAUSE_CHOICE,))
        self.hotkey()
        a.desk.events.append("paused")
        self.tick()
        self.tick(app.DESK_SETTLE)
        self.assertEqual((a.vstate, self.worker.loaded), ("active", False))
        a.desk.hdmi = True
        self.tick()
        self.assertEqual(self.worker.sent, ["cancel", "KILL"])
        self.assertEqual((a.mode, a.desk.calls[-1], a.toast),
                         ("keyboard", "end", a.t("v_desk_hdmi")))
        # Paging the PC for a new dictation (nothing heard yet): left at once.
        a = self.paused()
        self.finished()
        feed_status(a, **dict(CONNECTED, state="idle", host=None))
        self.hotkey()
        self.assertEqual(a.vstate, "waitpc")
        a.desk.hdmi = True
        self.tick()
        self.assertEqual((a.mode, a.desk.calls[-1]), ("keyboard", "end"))
        self.assertEqual(self.worker.sent[-1], "KILL")

    def test_hdmi_while_the_pc_is_away_keeps_what_it_missed(self):
        a = self.pc_dropped_hola()
        a.desk.hdmi = True
        self.tick()
        self.assertEqual((self.worker.sent, a.desk.calls[-1]), (["cancel", "KILL"], "end"))
        self.assertEqual((a.mode, a.vstate), ("voice", "paused_pc"))
        self.assertEqual([u[0] for u in a.vuntyped], ["hola"])

    def test_hdmi_then_the_pause_ended_otherwise_keeps_the_model(self):
        # The pause ended meanwhile (no sign of life, "resume"): nothing is
        # left for HDMI to end, and the model stays as the memory check says.
        a = self.paused()
        a.desk.hdmi = True
        self.tick()
        a.desk.events.append("ended")
        self.tick()
        self.worker.push({"ev": "mic_closed"},
                         {"ev": "idle", "reason": "stop", "rss_mb": 120, "lost_s": 0})
        self.tick()
        self.assertEqual((a.mode, self.worker.sent), ("keyboard", ["stop"]))
        self.assertFalse(a.vhdmi_due)

    def test_a_dictation_before_the_hdmi_worker_answered_brings_the_desktop_back_first(self):
        # HDMI plugged in, then Esc and Ctrl+Alt+V before the worker answered
        # the cancel: no model is used or loaded under a pause that ends.
        a = self.paused()
        a.desk.hdmi = True
        self.tick()
        self.keys(app.KEY_ESC)
        self.assertEqual((a.mode, self.worker.sent, self.worker.session),
                         ("keyboard", ["stop", "cancel"], True))
        self.hotkey()
        self.assertEqual(self.worker.sent, ["stop", "cancel", "KILL"])
        self.assertEqual(a.desk.calls[-1], "end")
        self.assertEqual((a.vstate, len(self.workers)), ("pausing", 1))     # waits for it

    def test_closing_airkeys_ends_it(self):
        a = self.paused()
        a.voice_close()
        self.assertEqual((a.desk.calls[-1], a.desk.state), ("end", "ending"))

    def test_after_ended_the_next_dictation_pauses_again(self):
        # No sign of life (or "resume"): the desktop is back. The
        # dictation running goes on (after the memory check); the next one
        # pauses again, with the model unloaded or still loaded.
        for warm in (False, True):
            a = self.paused()
            a.desk.events.append("ended")
            self.tick()
            self.assertEqual((a.desk.state, a.vstate, self.worker.sent), ("off", "active", []))
            self.hotkey()
            self.worker.push({"ev": "mic_closed"},
                             {"ev": "idle", "reason": "stop", "rss_mb": 1, "lost_s": 0})
            self.tick()
            if not warm:
                self.worker.push({"ev": "unloaded", "reason": "idle"}, {"ev": "exit", "code": 0})
                self.tick()
            self.hotkey()
            self.assertEqual((a.vstate, a.desk.calls[-1]), ("pausing", ("start", None)), warm)
            a.desk.events.append("paused")
            self.tick()
            self.tick(app.DESK_SETTLE)
            self.assertEqual(a.vstate, "active", warm)
            self.assertEqual(len(self.workers), 1 if warm else 2, warm)
            self.assertEqual(self.worker.sent[-1:], ["listen"] if warm else [], warm)
            # Once: the dictation after it does not pause or read anything.
            self.hotkey()
            self.worker.push({"ev": "mic_closed"},
                             {"ev": "idle", "reason": "stop", "rss_mb": 1, "lost_s": 0})
            self.tick()
            a.desk_view = mock.Mock(side_effect=AssertionError("read"))
            self.hotkey()
            self.assertEqual(a.vstate, "active", warm)

    def test_after_ended_hdmi_or_a_viewer_still_prevent_it(self):
        for view in ("hdmi", "remote"):
            a = self.paused()
            a.desk.events.append("ended")
            self.tick()
            self.hotkey()
            self.worker.push({"ev": "mic_closed"},
                             {"ev": "idle", "reason": "stop", "rss_mb": 1, "lost_s": 0})
            self.tick()
            a.desk_view = lambda: view
            self.hotkey()                           # the model loaded: it listens
            self.assertEqual((a.vstate, self.worker.sent[-1]), ("active", "listen"), view)
            self.assertEqual(a.desk.calls, [("start", None)], view)

    def test_a_repause_that_fails_still_dictates(self):
        a = self.paused()
        a.desk.events.append("ended")
        self.tick()
        self.hotkey()
        self.worker.push({"ev": "mic_closed"},
                         {"ev": "idle", "reason": "stop", "rss_mb": 1, "lost_s": 0})
        self.tick()
        a.desk.start_result, a.desk.result = False, "unsupported"
        self.hotkey()
        self.assertEqual((a.vstate, self.worker.sent[-1]), ("active", "listen"))
        self.assertEqual(len(self.workers), 1)      # the same model, never a second one
        self.assertEqual(a.toast, a.t("e_v_desk"))

    def finished(self):
        """The running dictation finishes (the model stays loaded)."""
        self.hotkey()
        self.worker.push({"ev": "mic_closed"},
                         {"ev": "idle", "reason": "stop", "rss_mb": 120, "lost_s": 0})
        self.tick()
        self.assertEqual(self.a.mode, "keyboard")

    @staticmethod
    def loaded_snapshot(avail):
        """What the guard reads with the model loaded and the desktop
        paused: MemAvailable leaves out the model's own memory."""
        return lambda: dict(voice.test_snapshot([]), avail=float(avail))

    def test_ended_counts_the_memory_the_model_holds(self):
        # The device: 142 MB free paused before the load; the model then
        # holds ~120 of it. Judged as before the load next to the desktop
        # (avail + rss - DESKTOP_FREES), not as a second model to load. Read
        # while LightDM is still starting ("inactive"): it has taken nothing
        # back yet, so all of DESKTOP_FREES counts.
        need = voicemodels.model("es", engine="moonshine")["need_mb"]
        keep = need - voice.FLOOR_MARGIN - 120 + voice.DESKTOP_FREES        # tight: it stays
        for avail, stays in ((keep + 30, True), (keep, True), (keep - 2, False)):
            a = self.paused()
            self.assertGreater(avail, voice.AVAIL_STOP)  # (no emergency stop either way)
            a.guard = self.loaded_snapshot(avail)
            a.desk_view = lambda: "inactive"
            self.assertEqual(voice.verdict(a.guard(), need)[0], "refuse")    # (the old check)
            self.worker.push({"ev": "partial", "text": "hola que"})
            self.tick()
            a.desk.events.append("ended")
            self.tick()
            if stays:
                self.assertEqual((a.vstate, self.worker.sent), ("active", []), avail)
                continue
            # The dictation finishes as with Ctrl+Alt+V: what it heard is
            # typed, then the model goes (no cancel, no kill).
            self.assertEqual((a.vstate, self.worker.sent), ("stopping", ["stop"]), avail)
            self.assertEqual(a.toast, a.t("v_oom_toast"))
            self.worker.push({"ev": "mic_closed"}, {"ev": "final", "text": "hola que tal"},
                             {"ev": "idle", "reason": "stop", "rss_mb": 120, "lost_s": 0})
            self.tick()
            self.assertEqual(self.worker.sent, ["stop", "quit"], avail)
            self.assertEqual(len(self.typing_msgs()), 1)            # "Hola que tal" on its way
            self.typed()
            self.tick()
            self.assertEqual(a.mode, "keyboard")

    def test_ended_after_the_desktop_took_its_memory_back(self):
        # The other order: by "ended" LightDM is up again (the helper starts
        # it without waiting, and with "Also pause other apps" sudo exits
        # only after those started) and already holds its memory. 190 MB
        # free when the pause settled, 120 for the model, 45 back to the
        # desktop: 25 free now. Counting the desktop's 45 out again would
        # refuse (100); what it already took is not counted twice (145).
        need = voicemodels.model("es", engine="moonshine")["need_mb"]
        self.assertEqual(voice.verdict_back(self.loaded_snapshot(25)(), need, 120), "refuse")
        for view, stays in (("available", True), ("inactive", False)):
            a = self.make(settings={"voice_mem": "auto"}, view="available", hints=(app.PAUSE_CHOICE,))
            a.guard = self.loaded_snapshot(190)
            self.hotkey()
            a.desk.events.append("paused")
            self.tick()
            self.tick(app.DESK_SETTLE)
            self.ready()
            self.assertEqual(a.vdesk_base, 190)
            a.guard = self.loaded_snapshot(25)
            a.desk_view = lambda: view
            a.desk.events.append("ended")
            self.tick()
            # (LightDM not running yet: the same reading is memory it will
            # still take, so it counts.)
            self.assertEqual(self.worker.sent, [] if stays else ["stop"], view)
            self.assertIsNone(a.vdesk_base)

    def test_a_repause_with_the_model_loaded_counts_it_in_the_baseline(self):
        # Paused again with the model loaded: MemAvailable (70) leaves out
        # its 120 MB, so the baseline adds them (190), as for a pause that
        # settled before the load. The desktop then takes 45 back: 25 free,
        # and the model stays.
        a = self.paused()
        self.finished()
        a.guard = self.loaded_snapshot(200)
        a.desk.events.append("ended")
        self.tick()
        self.assertEqual(self.worker.sent, ["stop"])               # (it stays)
        self.tick(app.DESK_BACK_WAIT)
        self.hotkey()
        self.assertEqual((a.vstate, a.desk.calls[-1]), ("pausing", ("start", None)))
        a.desk.events.append("paused")
        self.tick()
        a.guard = self.loaded_snapshot(70)
        self.tick(app.DESK_SETTLE)
        self.assertEqual((a.vstate, self.worker.sent[-1]), ("active", "listen"))
        self.assertEqual(a.vdesk_base, 70 + 120)
        a.guard = self.loaded_snapshot(25)
        a.desk.events.append("ended")
        self.tick()
        self.assertEqual((a.vstate, self.worker.sent), ("active", ["stop", "listen"]))

    def test_ended_short_of_memory_already_stops_at_once(self):
        # Below AVAIL_STOP (must_stop's own guard): cancel and kill, as
        # before, without waiting for the dictation to finish.
        a = self.paused()
        a.guard = self.loaded_snapshot(voice.AVAIL_STOP - 1)
        a.desk_view = lambda: "inactive"
        a.desk.events.append("ended")
        self.tick()
        self.assertEqual(self.worker.sent, ["cancel", "KILL"])
        self.assertEqual((a.mode, a.toast), ("keyboard", a.t("v_oom_toast")))

    def test_ended_while_a_dictation_finishes_lets_it_finish(self):
        # Ctrl+Alt+V already pressed, the worker still decoding: the
        # desktop coming back short of memory (nothing critical) cancels
        # nothing; what was heard is typed, then the model goes.
        a = self.paused()
        self.worker.push({"ev": "partial", "text": "hola que"})
        self.tick()
        self.hotkey()
        self.assertEqual((a.vstate, self.worker.sent), ("stopping", ["stop"]))
        a.guard = self.loaded_snapshot(voice.AVAIL_STOP + 4)
        a.desk_view = lambda: "inactive"
        a.desk.events.append("ended")
        self.tick()
        self.assertEqual((a.vstate, self.worker.sent), ("stopping", ["stop"]))
        self.assertEqual(a.toast, a.t("v_oom_toast"))
        self.worker.push({"ev": "mic_closed"}, {"ev": "final", "text": "hola que tal"},
                         {"ev": "idle", "reason": "stop", "rss_mb": 120, "lost_s": 0})
        self.tick()
        self.assertEqual(self.worker.sent, ["stop", "quit"])
        self.assertEqual(len(self.typing_msgs()), 1)                # "Hola que tal" on its way
        self.typed()
        self.tick()
        self.assertEqual(a.mode, "keyboard")

    def test_a_dictation_before_the_doomed_model_went_loads_a_new_one(self):
        # "ended" short of memory: the dictation finishes and the model is
        # due to go. Esc, then Ctrl+Alt+V before the worker answers: that
        # model is never listened with again; the new dictation is decided
        # as any first one, with the memory check.
        a = self.paused()
        a.guard = self.loaded_snapshot(voice.AVAIL_STOP + 4)
        a.desk_view = lambda: "inactive"
        a.desk.events.append("ended")
        self.tick()
        self.assertEqual((a.vstate, a.vunload), ("stopping", True))
        self.keys(app.KEY_ESC)
        old = self.worker
        self.assertEqual((a.mode, old.sent, old.session), ("keyboard", ["stop", "cancel"], True))
        a.settings["voice_mem"] = "never"
        self.tick(app.DESK_BACK_WAIT)
        reads = []
        a.guard = lambda: reads.append(1) or voice.test_snapshot(["mem:ok"])
        self.hotkey()
        self.assertEqual(old.sent, ["stop", "cancel", "KILL"])
        self.assertEqual((a.vstate, len(self.workers), a.vunload), ("active", 2, False))
        self.assertTrue(reads)                                      # the memory check
        self.assertTrue(self.worker.listen_arg)

    def pc_dropped_hola(self):
        """A dictation under our pause whose PC went away before "hola"
        reached it: Enter types it again (vuntyped)."""
        a = self.paused()
        self.worker.push({"ev": "final", "text": "hola"})
        self.tick()
        feed_status(a, **dict(CONNECTED, state="idle", host=None))
        self.typed("lost", sent=0)
        self.tick()
        self.assertEqual((a.vstate, [u[0] for u in a.vuntyped]), ("paused_pc", ["hola"]))
        return a

    def end_short_of_memory(self):
        """The desktop comes back ("ended") with too little memory for the
        model next to it, nothing critical."""
        a = self.a
        a.guard = self.loaded_snapshot(voice.AVAIL_STOP + 4)
        a.desk_view = lambda: "inactive"
        a.desk.events.append("ended")
        self.tick()

    def test_ended_while_the_pc_is_away_keeps_what_it_missed(self):
        # The model goes (nothing heard needs it), the dictation stays: Enter
        # still types "hola" once the PC is back, then decides again.
        for enter_first in (False, True):
            a = self.pc_dropped_hola()
            old = self.worker
            if enter_first:                         # paging the PC to resume
                self.keys(app.KEY_ENTER)
                a.handle_key(app.KEY_ENTER, UP)
                self.assertEqual((a.vstate, a.vresume), ("waitpc", True))
            toast = a.toast
            self.end_short_of_memory()
            self.assertEqual((a.mode, a.vstate), ("voice", "waitpc" if enter_first else "paused_pc"))
            self.assertEqual([u[0] for u in a.vuntyped], ["hola"], enter_first)
            self.assertEqual((a.toast, old.sent), (toast, ["cancel"]), enter_first)
            old.push({"ev": "mic_closed"},
                     {"ev": "idle", "reason": "cancel", "rss_mb": 120, "lost_s": 0})
            self.tick()
            self.assertEqual(old.sent, ["cancel", "quit"], enter_first)    # the model goes
            old.push({"ev": "unloaded", "reason": "quit"}, {"ev": "exit", "code": 0})
            self.tick()
            if not enter_first:
                self.keys(app.KEY_ENTER)
                a.handle_key(app.KEY_ENTER, UP)
            n = len(self.typing_msgs())
            feed_status(a, **CONNECTED)
            self.tick()
            self.assertEqual(len(self.typing_msgs()), n + 1, enter_first)   # "hola" again
            self.assertEqual(a.vuntyped, [], enter_first)

    def test_ended_while_paging_the_pc_for_a_new_dictation_leaves_it(self):
        # Nothing heard yet: that dictation is left, and the model goes.
        a = self.paused()
        self.finished()
        feed_status(a, **dict(CONNECTED, state="idle", host=None))
        self.hotkey()
        self.assertEqual((a.vstate, a.vresume), ("waitpc", False))
        self.end_short_of_memory()
        self.assertEqual((a.mode, a.toast), ("keyboard", a.t("v_oom_toast")))
        self.assertEqual(self.worker.sent, ["stop", "quit"])

    def test_ended_while_the_model_loads_stops_at_once(self):
        # Refused, nothing critical yet, but no "ready": finishing would load
        # the whole model next to the desktop starting again, so it goes now.
        a = self.make(settings={"voice_mem": "auto"}, view="available", hints=(app.PAUSE_CHOICE,))
        self.hotkey()
        a.desk.events.append("paused")
        self.tick()
        self.tick(app.DESK_SETTLE)
        self.worker.push({"ev": "hello", "proto": 1, "version": __version__,
                          "engine": self.worker.engine},
                         {"ev": "listening", "recorder": "pw-record"},
                         {"ev": "loading", "mem_available_mb": 200})
        self.tick()
        self.assertEqual((a.vstate, self.worker.loaded), ("active", False))
        a.guard = self.loaded_snapshot(voice.AVAIL_STOP + 4)
        a.desk_view = lambda: "inactive"
        a.desk.events.append("ended")
        self.tick()
        self.assertEqual(self.worker.sent, ["cancel", "KILL"])
        self.assertEqual((a.mode, a.toast), ("keyboard", a.t("v_oom_toast")))

    def test_never_unloads_a_model_that_needed_the_pause(self):
        # Moonshine es with 120 MB held: it stays from 30 MB free (see
        # above): the desktop is still paused when Never is chosen, so all of
        # DESKTOP_FREES counts, whatever the reading against vdesk_base says.
        for avail, stays in ((80, True), (voice.AVAIL_STOP + 4, False)):
            a = self.paused()
            self.finished()
            a.guard = self.loaded_snapshot(avail)
            a.open_voice_menu("mem")
            with mock.patch.object(app, "save_settings"):
                a.handle_key(app.KEY_LEFT, DOWN)    # Always -> Never
            self.assertEqual((a.settings["voice_mem"], a.desk.calls[-1]), ("never", "end"))
            self.assertEqual("quit" in self.worker.sent, not stays, avail)
            self.assertNotIn("KILL", self.worker.sent)
            if not stays:
                # No dictation open: it goes at once; the next dictation
                # loads it again, with the memory check and no pause.
                self.assertEqual(self.worker.sent[-1], "quit")
                self.worker.push({"ev": "unloaded", "reason": "quit"}, {"ev": "exit", "code": 0})
                self.tick()
                a.screen = "main"
                a.guard = lambda: voice.test_snapshot(["mem:refuse"])
                self.hotkey()
                self.assertEqual((a.screen, len(self.workers)), ("voice_nomem", 1), avail)

    def test_never_during_a_dictation_lets_it_finish(self):
        a = self.paused()
        a.guard = self.loaded_snapshot(voice.AVAIL_STOP + 4)
        with mock.patch.object(app, "save_settings"):
            a.voice_menu_cycle("mem", -1)           # (Always -> Never, as from the menu)
        self.assertEqual((a.vstate, self.worker.sent), ("stopping", ["stop"]))
        self.assertEqual(a.desk.calls[-1], "end")
        self.worker.push({"ev": "mic_closed"},
                         {"ev": "idle", "reason": "stop", "rss_mb": 120, "lost_s": 0})
        self.tick()
        self.assertEqual(self.worker.sent, ["stop", "quit"])
        # Emergency: at once.
        a = self.paused()
        a.guard = self.loaded_snapshot(voice.AVAIL_STOP - 1)
        with mock.patch.object(app, "save_settings"):
            a.voice_menu_cycle("mem", -1)
        self.assertEqual(self.worker.sent, ["cancel", "KILL"])

    def test_repause_only_as_the_setting_says(self):
        # After "ended" with the model loaded: Never, or Ask not answered
        # "pause" in this run, never pause it again.
        for mem in ("never", "ask"):
            a = self.paused()
            a.desk.events.append("ended")
            self.tick()
            self.finished()
            a.settings["voice_mem"] = mem
            a.vask_answer = None
            self.hotkey()
            self.assertEqual(a.desk.calls, [("start", None)], mem)
            self.assertEqual((a.vstate, self.worker.sent[-1]), ("active", "listen"), mem)

    def test_repause_waits_until_the_desktop_is_back(self):
        # Right after "ended" LightDM is still starting ("inactive"): this
        # dictation listens without the pause, and a later one pauses.
        a = self.paused()
        views = ["inactive"]
        a.desk_view = lambda: views[0]
        a.desk.events.append("ended")
        self.tick()
        self.assertEqual(a.vdesk_back_at, self.clock.now)
        self.finished()
        self.hotkey()
        self.assertEqual((a.vstate, self.worker.sent[-1]), ("active", "listen"))
        self.assertEqual(a.desk.calls, [("start", None)])
        self.finished()
        views[0] = "available"
        self.tick(1)
        self.hotkey()
        self.assertEqual((a.vstate, a.desk.calls[-1]), ("pausing", ("start", None)))

    def test_ended_with_the_model_unloaded_waits_for_the_desktop(self):
        a = self.paused()
        self.finished()
        self.worker.push({"ev": "unloaded", "reason": "idle"}, {"ev": "exit", "code": 0})
        self.tick()
        views = ["inactive"]
        a.desk_view = lambda: views[0]
        a.desk.events.append("ended")
        self.tick()
        self.hotkey()
        self.assertEqual((a.vstate, len(self.workers)), ("pausing", 1))     # waiting
        self.assertEqual(a.voice_status()[0], a.t("v_st_back"))
        views[0] = "available"
        self.tick(app.DESK_BACK_POLL)
        self.assertEqual(a.desk.calls[-1], ("start", None))                 # paused again
        self.assertEqual(len(self.workers), 1)

    def test_no_repause_while_the_pc_gets_what_it_missed(self):
        # "ended" during a dictation, then the PC drops a phrase: Enter
        # types it again and listens, never "pausing" (a key would go
        # straight to the PC in the middle of that text). The next
        # Ctrl+Alt+V pauses.
        a = self.paused()
        a.desk.events.append("ended")
        self.tick()
        self.worker.push({"ev": "final", "text": "hola"})
        self.tick()
        feed_status(a, **dict(CONNECTED, state="idle", host=None))
        self.typed("lost", sent=0)
        self.tick()
        self.assertEqual(a.vstate, "paused_pc")
        self.worker.push({"ev": "mic_closed"},
                         {"ev": "idle", "reason": "cancel", "rss_mb": 120, "lost_s": 0})
        self.tick()
        self.keys(app.KEY_ENTER)
        a.handle_key(app.KEY_ENTER, UP)
        feed_status(a, **CONNECTED)
        n = len(self.typing_msgs())
        self.tick()
        self.assertGreater(len(self.typing_msgs()), n)  # "hola" again, in flight
        self.assertEqual((a.vstate, self.worker.sent[-1]), ("active", "listen"))
        self.assertEqual(a.desk.calls, [("start", None)])
        n = len(self.keys_sent())
        self.keys(app.KEY_B)                        # held behind that text
        self.assertEqual(len(self.keys_sent()), n)
        self.typed()
        self.tick()
        self.assertEqual([r[2] for r in self.keys_sent()[n:]], [keymap.USAGES[app.KEY_B]])
        self.finished()
        self.hotkey()
        self.assertEqual((a.vstate, a.desk.calls[-1]), ("pausing", ("start", None)))


class VoiceDeskStartTest(VoiceBase):
    """AirKeys opened again right after it closed, or executed again after
    an in-app update: the last process's pause is still ending (its unit
    stopping, LightDM starting). Its first dictation waits for the desktop
    once, as after our own pause, and pauses it as the setting says."""

    def start_app(self, mem="auto", view="inactive"):
        a = self.make(settings={"voice_mem": mem}, view="available", hints=(app.PAUSE_CHOICE,))
        self.views = [view]
        a.desk_view = lambda: self.views[0]
        return a

    def test_the_first_dictation_waits_for_the_last_pause_then_pauses(self):
        for view in ("paused", "inactive"):
            a = self.start_app(view=view)
            self.hotkey()
            self.assertEqual((a.vstate, self.workers, a.desk.calls), ("pausing", [], []), view)
            self.assertEqual(a.voice_status()[0], a.t("v_st_back"), view)
            self.tick(app.DESK_BACK_POLL)
            self.assertEqual(self.workers, [], view)
            self.views[0] = "available"
            self.tick(app.DESK_BACK_POLL)
            self.assertEqual(a.desk.calls, [("start", None)], view)
            a.desk.events.append("paused")
            self.tick()
            self.tick(app.DESK_SETTLE)
            self.assertEqual((a.vstate, len(self.workers)), ("active", 1), view)

    def test_only_a_dictation_waits(self):
        # Keys, the menu, the main loop: nothing reads the desktop's state
        # or waits; only a dictation asked for does.
        a = self.start_app()
        a.desk_view = mock.Mock(side_effect=AssertionError("read"))
        self.keys(app.KEY_B)
        self.keys(app.KEY_B, value=UP)
        self.assertEqual([r[2] for r in self.keys_sent()], [keymap.USAGES[app.KEY_B]])
        self.tick(1)
        self.assertEqual((a.mode, a.screen), ("keyboard", "main"))

    def test_the_wait_is_once_and_bounded(self):
        # Long after the start (or with LightDM simply off): no wait.
        a = self.start_app(mem="never")
        self.tick(app.DESK_BACK_WAIT)
        self.hotkey()
        self.assertEqual((a.vstate, len(self.workers)), ("active", 1))

    def test_never_does_not_wait_at_start(self):
        # "Never" paused nothing: LightDM off (stopped by hand, or failed) is
        # no pause ending, and the first dictation loads at once.
        for view in ("inactive", "paused"):
            a = self.start_app(mem="never", view=view)
            self.hotkey()
            self.assertEqual((a.vstate, len(self.workers), a.desk.calls), ("active", 1, []), view)

    def test_never_still_waits_for_a_pause_of_this_run(self):
        # Our own pause ended by choosing Never: the desktop is coming back,
        # and a dictation right then waits for it, as before.
        a = self.start_app(view="available")
        self.tick(app.DESK_BACK_WAIT)
        self.hotkey()
        a.desk.events.append("paused")
        self.tick()
        self.tick(app.DESK_SETTLE)
        self.ready()
        a.voice_leave_now()
        self.worker.push({"ev": "exit", "code": 0})
        self.tick()
        with mock.patch.object(app, "save_settings"):
            a.voice_menu_cycle("mem", -1)           # Always -> Never: it ends
        self.views[0] = "inactive"
        self.tick()
        self.assertEqual(a.desk.state, "off")
        self.hotkey()
        self.assertEqual((a.vstate, len(self.workers)), ("pausing", 1))
        self.assertEqual(a.voice_status()[0], a.t("v_st_back"))

    def test_a_model_loaded_without_the_pause_pauses_next_time(self):
        # LightDM slower than DESK_BACK_WAIT: the model loads without the
        # pause, and the next dictation pauses (with the model loaded), as
        # Always says, instead of never until the model unloads. (Never does
        # not wait at start: test_never_does_not_wait_at_start.)
        for mem, answer, pauses in (("auto", None, True), ("ask", "pause", True),
                                    ("ask", None, False)):
            a = self.start_app(mem=mem)
            a.vask_answer = answer
            self.hotkey()
            self.assertEqual(a.vstate, "pausing", mem)
            self.tick(app.DESK_BACK_WAIT)           # LightDM still not running
            self.assertEqual((a.vstate, len(self.workers), a.desk.calls), ("active", 1, []), mem)
            self.assertEqual(a.vrepause, pauses, (mem, answer))
            self.ready()
            self.hotkey()
            self.worker.push({"ev": "mic_closed"},
                             {"ev": "idle", "reason": "stop", "rss_mb": 120, "lost_s": 0})
            self.tick()
            self.views[0] = "available"             # back now
            self.tick(1)
            self.hotkey()
            if not pauses:
                self.assertEqual((a.vstate, a.desk.calls), ("active", []), (mem, answer))
                continue
            self.assertEqual((a.vstate, a.desk.calls), ("pausing", [("start", None)]), mem)
            a.desk.events.append("paused")
            self.tick()
            self.tick(app.DESK_SETTLE)
            self.assertEqual((a.vstate, len(self.workers), self.worker.sent[-1]),
                             ("active", 1, "listen"), mem)
            # Once: the dictation after it does not pause or read anything.
            self.hotkey()
            self.worker.push({"ev": "mic_closed"},
                             {"ev": "idle", "reason": "stop", "rss_mb": 120, "lost_s": 0})
            self.tick()
            a.desk_view = mock.Mock(side_effect=AssertionError("read"))
            self.hotkey()
            self.assertEqual(a.vstate, "active", mem)


class VoiceDeskSettleTest(VoiceBase):
    """The memory is read again DESK_SETTLE s after "paused", once what the
    desktop gave back shows, whoever asks for the dictation then."""

    def test_a_dictation_right_after_a_left_attempt_paused_waits_to_settle(self):
        a = self.make(settings={"voice_mem": "auto"}, view="available", hints=(app.PAUSE_CHOICE,))
        self.hotkey()
        self.keys(app.KEY_ESC)                      # left; the attempt goes on
        reads = []

        def guard():
            reads.append(self.clock.now)
            return voice.test_snapshot(["mem:ok"])
        a.guard = guard
        a.desk.events.append("paused")
        self.tick()
        settle = a.vdesk_settle
        self.tick(0.5)
        self.hotkey()                               # 0.5 s after "paused"
        self.assertEqual((a.vstate, self.workers, reads), ("pausing", [], []))
        self.assertEqual(a.voice_status()[0], a.t("v_st_pausing"))
        self.tick(app.DESK_SETTLE - 0.5)
        self.assertEqual((a.vstate, len(self.workers)), ("active", 1))
        self.assertTrue(reads)
        self.assertTrue(all(t >= settle for t in reads))
        self.assertEqual(a.desk.calls, [("start", None)])

    def test_after_the_settle_time_it_loads_at_once(self):
        a = self.make(settings={"voice_mem": "auto"}, view="available", hints=(app.PAUSE_CHOICE,))
        self.hotkey()
        self.keys(app.KEY_ESC)
        a.desk.events.append("paused")
        self.tick()
        self.tick(app.DESK_SETTLE)
        self.assertIsNone(a.vdesk_settle)
        self.hotkey()
        self.assertEqual((a.vstate, len(self.workers)), ("active", 1))

    def test_ended_before_it_settled_never_leaves_it_pausing(self):
        # "ended" (or "resumed") between "paused" and its settle time: the
        # dictation waiting for the settle is decided again, then waits for
        # the desktop as after any pause, and pauses again (Always).
        a = self.make(settings={"voice_mem": "auto"}, view="available", hints=(app.PAUSE_CHOICE,))
        views = ["available"]
        a.desk_view = lambda: views[0]
        self.hotkey()
        a.desk.events.append("paused")
        self.tick()
        views[0] = "inactive"                       # LightDM starting again
        a.desk.events.append("ended")
        self.tick(0.5)
        self.assertEqual((a.vstate, a.desk.state, a.vdesk_settle), ("pausing", "off", None))
        self.assertEqual(a.voice_status()[0], a.t("v_st_back"))
        views[0] = "available"
        self.tick(app.DESK_BACK_POLL)
        self.assertEqual(a.desk.calls, [("start", None), ("start", None)])
        a.desk.events.append("paused")
        self.tick()
        self.tick(app.DESK_SETTLE)
        self.assertEqual((a.vstate, len(self.workers)), ("active", 1))

    def test_resumed_before_it_settled_loads_as_never_says(self):
        a = self.make(settings={"voice_mem": "auto"}, view="available", hints=(app.PAUSE_CHOICE,))
        self.hotkey()
        a.desk.events.append("paused")
        self.tick()
        a.settings["voice_mem"] = "never"
        a.desk.events.append("resumed")
        self.tick(0.5)
        self.assertEqual((a.vstate, len(self.workers)), ("active", 1))
        self.assertEqual(a.desk.calls, [("start", None)])


class VoiceResumeTest(VoiceBase):
    """"Enter reconnect" goes on with the same dictation (what the PC missed
    typed again, then listening): no pause starts then, and the flag never
    outlives that dictation."""

    def lost_then_gave_up(self, mem):
        """A dictation whose PC went away; Enter; the PC never came back."""
        a = self.make(settings={"voice_mem": mem}, view="available", hints=(app.PAUSE_CHOICE,))
        a.vask_answer = None
        self.tick(app.DESK_BACK_WAIT)               # (AirKeys open for a while)
        a.desk.start_result, a.desk.result = False, "unsupported"
        self.hotkey()
        if mem == "auto":
            self.assertEqual(a.desk.calls, [("start", None)])
            a.desk.calls.clear()
        a.desk.start_result = True
        self.ready()
        feed_status(a, **dict(CONNECTED, state="idle", host=None))
        self.tick()
        self.assertEqual(a.vstate, "paused_pc")
        self.worker.push({"ev": "mic_closed"},
                         {"ev": "idle", "reason": "cancel", "rss_mb": 120, "lost_s": 0})
        self.tick()
        self.keys(app.KEY_ENTER)
        a.handle_key(app.KEY_ENTER, UP)
        self.assertTrue(a.vresume)
        self.tick(app.VOICE_CONNECT_GRACE)          # the PC does not come back
        self.assertEqual((a.mode, a.toast), ("keyboard", a.t("e_v_nopc", "PC")))
        self.assertFalse(a.vresume)
        self.worker.push({"ev": "unloaded", "reason": "idle"}, {"ev": "exit", "code": 0})
        self.tick(voice.IDLE_S)
        return a

    def test_a_resume_that_never_came_does_not_make_the_next_one_a_resume(self):
        # The next new Ctrl+Alt+V, paging the PC, is a new dictation: the
        # pause, the Ask screen, the memory check as usual.
        for mem, want in (("ask", "voice_ask"), ("auto", "main")):
            a = self.lost_then_gave_up(mem)
            a.guard = lambda: voice.test_snapshot(["mem:tight"])
            feed_status(a, **dict(CONNECTED, state="idle", host=None))
            self.hotkey()
            self.assertEqual(a.vstate, "waitpc", mem)
            feed_status(a, **CONNECTED)
            self.tick()
            self.assertEqual(a.screen, want, mem)
            if mem == "auto":
                self.assertEqual((a.vstate, a.desk.calls), ("pausing", [("start", None)]))
            self.assertEqual(len(self.workers), 1, mem)  # (no model without the pause)

    def test_leaving_the_wait_clears_it_too(self):
        a = self.make()
        self.hotkey()
        self.ready()
        feed_status(a, **dict(CONNECTED, state="idle", host=None))
        self.tick()
        self.keys(app.KEY_ENTER)
        a.handle_key(app.KEY_ENTER, UP)
        self.keys(app.KEY_ESC)                      # left while waiting for the PC
        self.assertEqual((a.mode, a.vresume), ("keyboard", False))

    def resume_waiting_for_the_desktop(self):
        """Our pause "ended" during a dictation, the PC dropped a phrase and
        the worker went; Enter: the PC is back while LightDM still starts,
        so the resume waits for the desktop, typing the phrase again."""
        a = self.make(settings={"voice_mem": "auto"}, view="available", hints=(app.PAUSE_CHOICE,))
        self.hotkey()
        a.desk.events.append("paused")
        self.tick()
        self.tick(app.DESK_SETTLE)
        self.ready()
        self.views = ["inactive"]
        a.desk_view = lambda: self.views[0]
        a.desk.events.append("ended")
        self.tick()
        self.worker.push({"ev": "final", "text": "hola"})
        self.tick()
        feed_status(a, **dict(CONNECTED, state="idle", host=None))
        self.typed("lost", sent=0)
        self.tick()
        self.worker.push({"ev": "exit", "code": -9})
        self.tick()
        self.keys(app.KEY_ENTER)
        a.handle_key(app.KEY_ENTER, UP)
        feed_status(a, **CONNECTED)
        self.tick()
        self.assertTrue(a.typer.busy)               # "hola" on its way again
        self.assertEqual((a.vstate, a.vwait_resume), ("pausing", True))
        return a

    def test_a_resume_that_waits_for_the_desktop_stays_a_resume(self):
        a = self.resume_waiting_for_the_desktop()
        self.views[0] = "available"
        self.tick(app.DESK_BACK_POLL)
        # No pause on a resume (a key would land in the middle of the
        # text): the model loads as it is; the next dictation pauses.
        self.assertEqual(a.desk.calls, [("start", None)])
        self.assertEqual((a.vstate, len(self.workers)), ("active", 2))
        self.assertFalse(a.vwait_resume)

    def test_keys_wait_for_the_text_typed_again(self):
        a = self.resume_waiting_for_the_desktop()
        n = len(self.keys_sent())
        self.keys(app.KEY_B)                        # while "pausing", mid-retype
        a.handle_key(app.KEY_B, UP)
        self.keys(app.KEY_SPACE)
        a.handle_key(app.KEY_SPACE, UP)
        self.assertEqual(len(self.keys_sent()), n)  # held behind "hola"
        self.typed()
        self.tick()
        self.assertEqual([r[2] for r in self.keys_sent()[n:]],
                         [keymap.USAGES[app.KEY_B], keymap.USAGES[app.KEY_SPACE]])
        # Nothing being typed: straight to the PC, as before.
        self.keys(app.KEY_D)
        self.assertEqual(self.keys_sent()[-1][2], keymap.USAGES[app.KEY_D])
        self.assertEqual(a.vstate, "pausing")

    def test_keys_held_wait_for_the_text_when_the_wait_ends_in_nomem(self):
        # The desktop is back, the resume cannot pause, and the model does not
        # fit: dictation is left while "hola" is still being typed. B goes
        # after it, never in the middle (any key stops airkeysd's typing).
        a = self.resume_waiting_for_the_desktop()
        n = len(self.keys_sent())
        self.keys(app.KEY_B)
        a.handle_key(app.KEY_B, UP)
        a.guard = lambda: voice.test_snapshot(["mem:refuse"])
        self.views[0] = "available"
        self.tick(app.DESK_BACK_POLL)
        self.assertEqual((a.screen, a.mode), ("voice_nomem", "keyboard"))
        self.assertTrue(a.typer.busy)
        self.tick()
        self.assertEqual(len(self.keys_sent()), n)  # still held behind "hola"
        self.typed()
        self.tick()
        self.assertEqual([r[2] for r in self.keys_sent()[n:]], [keymap.USAGES[app.KEY_B]])
        self.assertEqual(a.vqueue, [])
        self.assertEqual(a.daemon.keyboards()[-1], bytes(8))    # and let go

    def left_in_nomem_while_typing(self, code):
        """The wait ends in nomem while "hola" is typed again, with `code`
        pressed (and still held) during the wait."""
        a = self.resume_waiting_for_the_desktop()
        if code is not None:
            self.keys(code)
        a.guard = lambda: voice.test_snapshot(["mem:refuse"])
        self.views[0] = "available"
        self.tick(app.DESK_BACK_POLL)
        self.assertEqual((a.screen, a.mode, a.typer.busy), ("voice_nomem", "keyboard", True))
        return a

    def test_a_held_key_replayed_under_the_nomem_screen_is_let_go(self):
        # The held key reaches the PC after "hola"; its release then comes
        # on the nomem screen, which sends nothing: the key must not stay
        # down on the PC (repeating, or Shift turning letters into capitals).
        for code in (app.KEY_B, app.KEY_LEFTSHIFT):
            a = self.left_in_nomem_while_typing(code)
            self.typed()
            self.tick()
            self.assertEqual(a.vqueue, [], code)
            self.assertEqual(a.daemon.keyboards()[-1], bytes(8), code)     # let go
            a.handle_key(code, UP)                  # (on the nomem screen: not sent)
            self.assertEqual(a.daemon.keyboards()[-1], bytes(8), code)
            self.keys(app.KEY_ESC)
            a.handle_key(app.KEY_ESC, UP)
            self.assertEqual(a.screen, "main")
            self.keys(app.KEY_D)
            self.assertEqual(a.daemon.keyboards()[-1][:3], bytes([0, 0, keymap.USAGES[app.KEY_D]]),
                             code)                  # a plain d, not a capital

    def test_keys_after_leaving_wait_behind_the_text_and_the_held_ones(self):
        # Back on the main screen while "hola" is still typed again: a new
        # key would cut it (airkeysd stops typing at any key) and pass W,
        # pressed before it. It waits, in order: "hola", W, T. (W, T and Y
        # are no mouse-mode keys: in mouse mode they go to the PC as keys.)
        key_w, key_t, key_y = 17, 20, 21
        for mode in ("keyboard", "mouse"):
            a = self.left_in_nomem_while_typing(key_w)
            a.mode = a.voice_prev = mode
            self.keys(app.KEY_ESC)                  # (nomem screen: back to main)
            a.handle_key(app.KEY_ESC, UP)
            a.handle_key(key_w, UP)
            self.keys(key_t)
            a.handle_key(key_t, UP)
            self.assertEqual(a.screen, "main")
            last_t = max(i for i, m in enumerate(a.daemon.sent) if m[:1] == b"T")
            self.assertFalse([m for m in a.daemon.sent[last_t:] if m[:1] in b"KMC"], mode)
            self.typed()
            self.tick()
            self.assertEqual([r[2:4] for r in self.keys_sent()[-2:]],
                             [bytes([keymap.USAGES[key_w], 0]), bytes([keymap.USAGES[key_t], 0])],
                             mode)
            self.assertEqual((a.vqueue, a.daemon.keyboards()[-1]), ([], bytes(8)), mode)
            # Nothing on its way: straight to the PC, as before.
            self.keys(key_y)
            self.assertEqual(self.keys_sent()[-1][2], keymap.USAGES[key_y], mode)

    def test_a_mouse_key_held_when_left_waits_with_its_release(self):
        # The same back in mouse mode, with B (its middle button there): let
        # go before "hola" is typed, its release waits after its press (no
        # middle click), and B does not stay down on the PC while Shift
        # (the pointer's slow key) is still held.
        a = self.left_in_nomem_while_typing(app.KEY_B)
        a.mode = a.voice_prev = "mouse"
        self.keys(app.KEY_ESC)                      # (nomem screen: back to main)
        a.handle_key(app.KEY_ESC, UP)
        a.handle_key(app.KEY_LEFTSHIFT, DOWN)
        a.handle_key(app.KEY_B, UP)
        self.assertEqual(a.daemon.mice(), [])
        n = len(self.keys_sent())
        self.typed()
        self.tick()
        self.assertEqual([r[2] for r in self.keys_sent()[n:]], [keymap.USAGES[app.KEY_B]])
        self.assertEqual((a.vqueue, a.daemon.keyboards()[-1]), ([], bytes(8)))
        self.assertEqual(a.daemon.mice(), [])

    def test_a_key_after_leaving_waits_for_the_text_with_none_held(self):
        a = self.left_in_nomem_while_typing(None)
        self.assertEqual(a.vqueue, [])
        self.keys(app.KEY_ESC)
        a.handle_key(app.KEY_ESC, UP)
        n = len(self.keys_sent())
        self.keys(app.KEY_D)
        a.handle_key(app.KEY_D, UP)
        self.assertEqual(len(self.keys_sent()), n)  # "hola" is not cut
        self.typed()
        self.tick()
        self.assertEqual([r[2] for r in self.keys_sent()[n:]], [keymap.USAGES[app.KEY_D]])
        self.assertEqual(a.daemon.keyboards()[-1], bytes(8))

    def test_keys_waiting_after_leaving_are_bounded(self):
        a = self.left_in_nomem_while_typing(None)
        self.keys(app.KEY_ESC)
        a.handle_key(app.KEY_ESC, UP)
        for _ in range(app.VOICE_QUEUE_MAX):
            self.keys(app.KEY_D)
            a.handle_key(app.KEY_D, UP)
        self.assertEqual(len(a.vqueue), app.VOICE_QUEUE_MAX)
        self.assertEqual(a.toast, a.t("v_keys_dropped"))

    def test_keys_after_esc_cut_the_text_go_at_once(self):
        # Esc stopped the typing (type_stop): nothing is waited for, a key
        # goes at once, and is not dropped when the cut is answered.
        a = self.resume_waiting_for_the_desktop()
        self.keys(app.KEY_ESC)
        a.handle_key(app.KEY_ESC, UP)
        self.assertEqual((a.mode, a.typer.busy), ("keyboard", True))
        self.keys(app.KEY_D)
        self.assertEqual(self.keys_sent()[-1][2], keymap.USAGES[app.KEY_D])
        self.typed("cancelled", sent=0)
        self.tick()
        self.assertEqual(a.vqueue, [])
        a.handle_key(app.KEY_D, UP)
        # Text sent after that cut is waited for again.
        chars, _ = keymap.text_strokes("x", "es", keymap.DEFAULT_SYSTEM, False)
        a.voice_type(chars, None)
        n = len(self.keys_sent())
        self.keys(app.KEY_D)
        self.assertEqual(len(self.keys_sent()), n)
        self.typed()
        self.tick()
        self.assertEqual([r[2] for r in self.keys_sent()[n:]], [keymap.USAGES[app.KEY_D]])


class VoiceDeskFailTest(VoiceBase):
    def test_no_model_loads_after_a_pause_that_timed_out(self):
        # LightDM's stop may still run, and its restart is queued: never under
        # a model load. The next Ctrl+Alt+V dictates without the pause.
        desk = FakeDesk(result="timeout")
        a = self.make(settings={"voice_mem": "auto"}, view="available", mem="tight",
                      hints=(app.PAUSE_CHOICE,), desk=desk)
        self.hotkey()
        self.assertEqual(a.vstate, "pausing")
        self.tick(desktop.START_TIMEOUT + 10)          # sudo and the helper still running
        self.assertEqual(self.workers, [])
        desk.events.append("failed")
        self.tick()
        self.assertEqual((a.mode, a.toast), ("keyboard", a.t("e_v_desk")))
        self.assertEqual(self.workers, [])
        self.hotkey()
        self.assertEqual(a.vstate, "active")
        self.assertEqual(len(self.workers), 1)
        self.assertEqual(desk.calls, [("start", None)])
        self.assertEqual(a.voice_info(self.clock.now)[0], a.t("v_i_tight"))

    def test_a_refused_pause_still_loads_where_memory_allows(self):
        desk = FakeDesk(result="hdmi")
        a = self.make(settings={"voice_mem": "auto"}, view="available", mem="tight",
                      hints=(app.PAUSE_CHOICE,), desk=desk)
        self.hotkey()
        desk.events.append("failed")
        self.tick()
        self.assertEqual(len(self.workers), 1)
        self.assertEqual(a.voice_info(self.clock.now)[0], a.t("v_i_hdmi"))


class WorkerProc:
    """The worker process as a real voice.WorkerClient sees it (its pipes'
    descriptors are not real ones): the test writes its events."""

    def __init__(self, argv, **kw):
        self.argv, self.out, self.returncode, self.signals, self.pid = argv, [], None, [], 4242
        self.kw = kw
        self.stdin = io.BytesIO()
        self.stdout = types.SimpleNamespace(fileno=lambda: -11, close=lambda: None)
        self.stderr = types.SimpleNamespace(fileno=lambda: -12, close=lambda: None)

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def send_signal(self, sig):
        self.signals.append(sig)
        self.returncode = -9

    def read(self, fd):
        if fd == -11 and self.out:
            return self.out.pop(0)
        return b"" if self.returncode is not None else None

    def push(self, *events):
        self.out.append(b"".join(json.dumps(e).encode() + b"\n" for e in events))


class VoiceMicDeadlineTest(VoiceBase):
    def test_a_worker_killed_for_its_microphone_is_not_silent(self):
        a = self.make()
        procs = []

        def popen(argv, **kw):
            procs.append(WorkerProc(argv, **kw))
            return procs[-1]

        def spawn(lang, model, listen, engine):
            return voice.WorkerClient(lang, model, listen, engine, popen=popen, clock=self.clock,
                                      read=lambda fd: procs[-1].read(fd), environ={})
        a.worker_spawn = spawn
        self.hotkey()
        procs[-1].push({"ev": "hello", "proto": 1, "version": __version__, "engine": "moonshine"},
                       {"ev": "listening", "recorder": "pw-record"},
                       {"ev": "ready", "load_s": 5, "rss_mb": 120, "hwm_mb": 125,
                        "backlog_s": 0, "lost_s": 0})
        self.tick()
        self.hotkey()                                  # finish: the microphone never closes
        with mock.patch.object(voice, "log"):
            # (Moonshine's longest pass, while catching up, comes first.)
            self.tick(voice.STOP_DEADLINE + voice.CATCHUP_MAX_S - voice.STEP_DEFAULT + 0.1)
            self.tick()
        self.assertTrue(procs[-1].signals)             # killed
        self.assertEqual((a.mode, a.toast), ("keyboard", a.t("e_v_engine")))


class VoiceOrderTest(VoiceBase):
    """Keys pressed while dictated text is on its way reach the PC in the
    order they belong with the phrases: what was said before a key is typed
    before it, what was said after it, after it."""

    ENTER = keymap.USAGE_ENTER

    def start(self, **kw):
        a = self.make(**kw)
        self.hotkey()
        self.ready()
        a.daemon.sent.clear()
        return a

    def order(self):
        """"T" for each typing batch, (mods, usage) for each keyboard report
        with a key in it, in the order they were sent."""
        out = []
        for m in self.a.daemon.sent:
            if m[:1] == b"T":
                out.append("T")
            elif m[:1] == b"K" and any(m[3:]):
                out.append((m[1], m[3]))
        return out

    def test_a_held_enter_goes_before_the_next_phrase(self):
        a = self.start()
        self.worker.push({"ev": "partial", "text": "nos vemos mañana"})
        self.tick()
        self.keys(app.KEY_ENTER)                       # "say it, then press Enter"
        a.handle_key(app.KEY_ENTER, UP)
        self.assertEqual(self.worker.sent, ["flush"])
        self.worker.push({"ev": "final", "text": "nos vemos mañana", "flush": True})
        self.tick()
        self.worker.push({"ev": "final", "text": "un saludo"})     # said after the Enter
        self.tick()
        self.assertEqual(self.order(), ["T"])
        self.typed(index=0)
        self.tick()
        self.assertEqual(self.order(), ["T", (0, self.ENTER), "T"])
        expected, _, _ = keymap.type_text(("Un saludo",), "es")   # a new line: a capital
        self.assertEqual(self.typing_msgs()[1][1], expected)

    def test_enter_while_typing_goes_before_a_later_phrase(self):
        a = self.start()
        self.worker.push({"ev": "final", "text": "hola"})
        self.tick()
        self.keys(app.KEY_ENTER)                       # nothing being heard: held for the typing
        a.handle_key(app.KEY_ENTER, UP)
        self.worker.push({"ev": "final", "text": "adiós"})
        self.tick()
        self.assertEqual(self.order(), ["T"])
        self.typed(index=0)
        self.tick()
        self.assertEqual(self.order(), ["T", (0, self.ENTER), "T"])

    def test_enter_after_a_stop_goes_after_its_phrase(self):
        a = self.start()
        self.worker.push({"ev": "partial", "text": "hola"})
        self.tick()
        self.hotkey()                                  # finish
        self.assertEqual(self.worker.sent, ["stop"])
        self.keys(app.KEY_ENTER)
        a.handle_key(app.KEY_ENTER, UP)
        self.worker.push({"ev": "mic_closed"}, {"ev": "final", "text": "hola"},
                         {"ev": "idle", "reason": "stop", "rss_mb": 1, "lost_s": 0})
        self.tick()
        self.typed()
        self.tick()
        self.assertEqual(self.order(), ["T", (0, self.ENTER)])
        self.assertEqual(a.mode, "keyboard")

    def test_shift_pressed_while_words_show_stays_on_enter(self):
        a = self.start()
        self.worker.push({"ev": "partial", "text": "hola"})
        self.tick()
        a.handle_key(app.KEY_LEFTSHIFT, DOWN)          # held: "hola" goes first
        self.assertEqual(self.worker.sent, [])          # (a modifier asks no flush)
        self.worker.push({"ev": "final", "text": "hola"})
        self.tick()
        self.keys(app.KEY_ENTER)
        a.handle_key(app.KEY_ENTER, UP)
        a.handle_key(app.KEY_LEFTSHIFT, UP)
        self.assertEqual(self.order(), ["T"])
        self.typed()
        self.tick()
        self.assertEqual(self.order(), ["T", (keymap.MOD_LSHIFT, self.ENTER)])

    def test_keys_held_for_words_that_came_to_nothing(self):
        a = self.start()
        self.worker.push({"ev": "partial", "text": "eh"})
        self.tick()
        a.handle_key(app.KEY_LEFTSHIFT, DOWN)
        self.assertEqual(a.daemon.keyboards(), [])
        self.worker.push({"ev": "partial", "text": ""})   # the phrase ended with no words
        self.tick()
        self.assertEqual(a.vpartial, "")
        self.assertEqual([r[0] for r in a.daemon.keyboards()], [keymap.MOD_LSHIFT])

    def test_held_phrases_are_typed_again_after_the_pc_comes_back(self):
        a = self.start()
        self.worker.push({"ev": "final", "text": "hola"})
        self.tick()
        self.keys(app.KEY_ENTER)
        self.worker.push({"ev": "final", "text": "adiós"})     # held behind the Enter
        self.tick()
        self.typed("lost", sent=0)
        self.assertEqual(a.vstate, "paused_pc")
        self.assertEqual(a.voice_info(self.clock.now)[0], a.t("v_i_untyped", "Hola adiós"))
        a.handle_key(app.KEY_ENTER, UP)
        self.keys(app.KEY_ENTER)
        feed_status(a, **CONNECTED)
        self.tick()
        self.assertEqual(len(self.typing_msgs()), 3)     # both typed again, in order
        expected, _, _ = keymap.type_text(("Hola adiós",), "es")
        self.assertEqual(self.typing_msgs()[1][1] + self.typing_msgs()[2][1], expected)

    # -- a modifier held while a phrase is typed (typing-5)
    def test_ctrl_held_through_a_phrase_still_makes_ctrl_c(self):
        # Pressed at once after the start's Ctrl+Alt+V was let go, Ctrl reads
        # as that one again (handle_key): held back, it goes ahead of the C.
        # Later, it is a new press, and nothing pending: to the PC.
        for wait in (0.0, app.VOICE_BOUNCE):
            with self.subTest(wait=wait):
                a = self.start()
                self.clock.now += wait
                a.handle_key(app.KEY_LEFTCTRL, DOWN)
                self.worker.push({"ev": "final", "text": "hola"})  # (no partial before it)
                self.tick()
                self.typed()
                self.tick()
                self.keys(46)                          # C
                self.assertEqual(self.order(), ["T", (keymap.MOD_LCTRL, keymap.USAGES[46])])

    def test_shift_held_before_the_words_stays_on_enter(self):
        a = self.start()
        a.handle_key(app.KEY_LEFTSHIFT, DOWN)          # before anything was heard: to the PC
        self.worker.push({"ev": "partial", "text": "hola"})
        self.tick()
        self.keys(app.KEY_ENTER)
        a.handle_key(app.KEY_ENTER, UP)
        self.assertEqual(self.worker.sent, ["flush"])
        self.worker.push({"ev": "final", "text": "hola", "flush": True})
        self.tick()
        self.typed()
        self.tick()
        self.assertEqual(self.order(), ["T", (keymap.MOD_LSHIFT, self.ENTER)])

    def test_a_key_already_down_is_let_go_at_once(self):
        # Held back behind words that are still coming, the release would
        # leave the PC repeating the arrow until the next phrase.
        a = self.start()
        a.handle_key(app.KEY_RIGHT, DOWN)              # nothing pending: to the PC
        self.worker.push({"ev": "partial", "text": "hola que tal"})
        self.tick()
        a.handle_key(app.KEY_LEFTSHIFT, DOWN)          # words showing: held, after them
        a.handle_key(app.KEY_RIGHT, UP)
        self.assertEqual(a.daemon.keyboards()[-1][2], 0, "Right is still down on the PC")
        for k in range(4):                             # the user keeps talking
            self.worker.push({"ev": "audio", "level": 4, "lag_s": 0.3},
                             {"ev": "partial", "text": "hola que tal %d" % k})
            self.tick(0.5)
        self.assertEqual(a.daemon.keyboards()[-1][2], 0)
        a.daemon.sent.clear()
        self.worker.push({"ev": "final", "text": "hola que tal"})
        self.tick()
        self.typed()
        self.tick()
        a.handle_key(app.KEY_LEFTSHIFT, UP)
        self.tick()
        self.assertEqual(self.order()[0], "T")         # the phrase, then Shift (no Right)
        self.assertNotIn((0, keymap.USAGES[app.KEY_RIGHT]), self.order())

    def test_a_release_whose_press_is_held_stays_in_order(self):
        a = self.start()
        self.worker.push({"ev": "partial", "text": "hola"})
        self.tick()
        a.handle_key(app.KEY_RIGHT, DOWN)              # held: the words go first
        a.handle_key(app.KEY_RIGHT, UP)
        self.assertEqual(self.order(), [])
        self.worker.push({"ev": "final", "text": "hola", "flush": True})
        self.tick()
        self.typed()
        self.tick()
        self.assertEqual(self.order(), ["T", (0, keymap.USAGES[app.KEY_RIGHT])])
        self.assertEqual(a.daemon.keyboards()[-1][2], 0)


def report(mods, usage=0):
    """A keyboard report as the PC gets it."""
    return bytes([mods, 0, usage, 0, 0, 0, 0, 0])


class VoiceStopChordTest(VoiceBase):
    """Ctrl+Alt+V finishing a dictation while words still show: its Ctrl
    and Alt, held behind those words, never reach the PC, neither pressed
    nor let go, and every phrase the stop brings is typed before the other
    keys held. Before, the PC got the text, Ctrl, Ctrl+Alt, all up, ".",
    Alt alone, all up: that lone Alt opens the menu bar of the app in front
    on Windows, and what is typed next goes there."""

    LCTRL, LALT = keymap.MOD_LCTRL, keymap.MOD_LALT
    C, Z, KEY_2, RIGHT_CTRL, RIGHT_ALT = 46, 44, 3, 97, 100
    F, FN, LEFT_GUI = 33, 464, 125

    def start(self, **kw):
        a = self.make(**kw)
        self.hotkey()
        self.ready()
        a.daemon.sent.clear()
        self.done = 0
        return a

    def showing(self, text="nos vemos"):
        self.worker.push({"ev": "partial", "text": text})
        self.tick()

    def chord(self):
        """Ctrl+Alt+V, with only V let go."""
        a = self.a
        if a.vup_at is not None:
            self.clock.now = max(self.clock.now, a.vup_at + app.VOICE_BOUNCE)
        for code in CTRL_ALT + (app.KEY_V,):
            a.handle_key(code, DOWN)
        a.handle_key(app.KEY_V, UP)

    def finish(self, *finals):
        """The stop's phrases come, and airkeysd types each batch."""
        self.worker.push({"ev": "mic_closed"}, *[{"ev": "final", "text": t} for t in finals],
                         {"ev": "idle", "reason": "stop", "rss_mb": 1, "lost_s": 0})
        self.tick()
        while self.done < len(self.typing_msgs()):
            self.typed(index=self.done)
            self.done += 1
            self.tick()

    def to_pc(self):
        """What reached the PC, in order: "T" for each typing batch, and
        every keyboard report."""
        return ["T" if m[:1] == b"T" else m[1:] for m in self.a.daemon.sent
                if m[:1] in (b"T", b"K")]

    def texts(self):
        return [reports for _, reports in self.typing_msgs()]

    def typed_as(self, *texts):
        return [keymap.type_text((t,), "es")[0] for t in texts]

    def test_two_phrases_at_the_stop(self):
        a = self.start()
        self.showing()
        self.hotkey()                                  # Ctrl and Alt let go right away
        self.assertEqual(self.worker.sent, ["stop"])
        self.assertEqual((a.vqueue, a.chord_mods), ([("mark", "stop")], []))   # nothing of theirs
        self.finish("nos vemos mañana", "punto")
        self.assertEqual(self.to_pc(), ["T", "T"])
        self.assertEqual(self.texts(), self.typed_as("Nos vemos mañana", "."))
        self.assertEqual((a.mode, a.vqueue, a.chord_mods), ("keyboard", [], []))
        # Still held as the phrases come, let go once the dictation is over
        # (Ctrl first, then Alt): nothing either.
        a = self.start()
        self.showing()
        self.chord()
        self.finish("nos vemos mañana", "punto")
        self.assertEqual(a.mode, "keyboard")
        a.handle_key(app.KEY_LEFTCTRL, UP)
        a.handle_key(app.KEY_LEFTALT, UP)
        self.assertEqual(self.to_pc(), ["T", "T"])
        self.assertEqual(a.kb.last, bytes(8))
        self.assertNotIn(report(self.LALT), self.to_pc())

    def test_one_phrase_at_the_stop(self):
        a = self.start()
        self.showing()
        self.hotkey()
        self.finish("nos vemos mañana punto")
        self.assertEqual(self.to_pc(), ["T"])
        self.assertEqual(self.texts(), self.typed_as("Nos vemos mañana."))
        self.assertEqual((a.mode, a.vqueue), ("keyboard", []))

    def test_no_words_showing(self):
        # Ctrl and Alt reached the PC as they went down: nothing was held.
        # With nothing to type, the PC sees them let go as they were (Alt
        # went down with Ctrl held: no lone Alt).
        a = self.start()
        self.hotkey()
        self.finish()
        self.assertEqual(self.to_pc(), [report(self.LCTRL), report(self.LCTRL | self.LALT),
                                        report(self.LALT), bytes(8)])
        # A phrase at the stop: the text's all-up lets them go first, and
        # Ctrl's release after it presses nothing (it used to press Alt
        # alone there, then let it go).
        a = self.start()
        self.hotkey()
        self.finish("hola")
        self.assertEqual(self.to_pc(), [report(self.LCTRL), report(self.LCTRL | self.LALT),
                                        bytes(8), "T"])
        # The same with both still held until the dictation is over.
        a = self.start()
        self.chord()
        self.finish("hola")
        a.handle_key(app.KEY_LEFTCTRL, UP)
        a.handle_key(app.KEY_LEFTALT, UP)
        self.assertEqual(self.to_pc(), [report(self.LCTRL), report(self.LCTRL | self.LALT),
                                        bytes(8), "T"])
        self.assertEqual((a.mode, a.kb.last), ("keyboard", bytes(8)))

    def test_ctrl_still_held_after_the_stop_makes_ctrl_c(self):
        ctrl_c = [report(self.LCTRL), report(self.LCTRL, keymap.USAGES[self.C]),
                  report(self.LCTRL), bytes(8)]
        # C while the phrases are still to come: after them.
        a = self.start()
        self.showing()
        self.chord()
        a.handle_key(app.KEY_LEFTALT, UP)              # Ctrl stays down
        self.keys(self.C)
        a.handle_key(self.C, UP)
        a.handle_key(app.KEY_LEFTCTRL, UP)
        self.assertEqual(self.to_pc(), [])
        self.finish("nos vemos mañana", "punto")
        self.assertEqual(self.to_pc(), ["T", "T"] + ctrl_c)
        # C once the dictation is over.
        a = self.start()
        self.showing()
        self.chord()
        a.handle_key(app.KEY_LEFTALT, UP)
        self.finish("nos vemos mañana", "punto")
        self.assertEqual(a.mode, "keyboard")
        self.keys(self.C)
        a.handle_key(self.C, UP)
        a.handle_key(app.KEY_LEFTCTRL, UP)
        self.assertEqual(self.to_pc(), ["T", "T"] + ctrl_c)
        # Ctrl let go, then pressed again for it: as any Ctrl+C.
        a = self.start()
        self.showing()
        self.hotkey()
        self.finish("nos vemos mañana", "punto")
        a.handle_key(app.KEY_LEFTCTRL, DOWN)
        self.keys(self.C)
        a.handle_key(self.C, UP)
        a.handle_key(app.KEY_LEFTCTRL, UP)
        self.assertEqual(self.to_pc(), ["T", "T"] + ctrl_c)

    def test_ctrl_alt_still_held_for_a_spanish_character(self):
        # On a Spanish layout Ctrl+Alt is AltGr: Ctrl+Alt+E right after the
        # stop is a €, on Windows as Ctrl+Alt+E, on Linux as AltGr+E
        # (keymap.ALTGR_KEYS).
        e = keymap.USAGES[app.KEY_E]
        for system, euro in ((None, [report(self.LCTRL | self.LALT, e),
                                     report(self.LCTRL | self.LALT)]),
                             ("linux", [report(keymap.MOD_RALT, e), bytes(8)])):
            a = self.start(status=dict(CONNECTED, system=system) if system else None)
            self.showing()
            self.chord()
            self.keys(app.KEY_E)
            a.handle_key(app.KEY_E, UP)
            a.handle_key(app.KEY_LEFTALT, UP)
            a.handle_key(app.KEY_LEFTCTRL, UP)
            self.finish("nos vemos mañana", "punto")
            rest = [report(self.LCTRL), bytes(8)] if system is None else []
            self.assertEqual(self.to_pc(), ["T", "T", report(self.LCTRL),
                                            report(self.LCTRL | self.LALT)] + euro + rest, system)

    def test_a_key_held_back_with_ctrl_or_alt_before_the_hotkey_keeps_them(self):
        # Ctrl (or Ctrl+Alt) went down for a key that waits behind the text,
        # and the hotkey's V came with them still held: that key was a
        # shortcut of the user's (Ctrl+C, Ctrl+Alt+2, @ on a Spanish layout),
        # and the PC gets it as one. Only a press with no key after it is
        # the hotkey's alone (Alt here), and only that one is held back.
        lctrl, both = report(self.LCTRL), report(self.LCTRL | self.LALT)
        # Ctrl+C while the words show, then Alt+V.
        a = self.start()
        self.showing()
        a.handle_key(app.KEY_LEFTCTRL, DOWN)
        self.keys(self.C)
        a.handle_key(self.C, UP)
        self.keys(app.KEY_LEFTALT, app.KEY_V)
        self.assertEqual(a.chord_mods, [app.KEY_LEFTALT])
        for code in (app.KEY_V, app.KEY_LEFTALT, app.KEY_LEFTCTRL):
            a.handle_key(code, UP)
        self.worker.push({"ev": "final", "text": "nos vemos", "flush": True})
        self.finish("mañana")
        self.assertEqual(self.to_pc(), ["T", lctrl, report(self.LCTRL, keymap.USAGES[self.C]),
                                        lctrl, bytes(8), "T"])
        # Ctrl+C while the words show, Ctrl let go, then the hotkey (held
        # until the dictation is over): that release goes with the Ctrl+C.
        a = self.start()
        self.showing()
        a.handle_key(app.KEY_LEFTCTRL, DOWN)
        self.keys(self.C)
        a.handle_key(self.C, UP)
        a.handle_key(app.KEY_LEFTCTRL, UP)
        self.keys(app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_V)
        self.assertEqual(a.chord_mods, list(CTRL_ALT))
        a.handle_key(app.KEY_V, UP)
        self.worker.push({"ev": "final", "text": "nos vemos", "flush": True})
        self.finish()
        for code in CTRL_ALT:
            a.handle_key(code, UP)
        self.assertEqual(self.to_pc(), ["T", lctrl, report(self.LCTRL, keymap.USAGES[self.C]),
                                        lctrl, bytes(8)])
        self.assertEqual((a.mode, a.kb.last), ("keyboard", bytes(8)))
        # Ctrl+Alt+2 while the words show, then V.
        a = self.start()
        self.showing("escribe a juan")
        self.keys(app.KEY_LEFTCTRL, app.KEY_LEFTALT, self.KEY_2)
        a.handle_key(self.KEY_2, UP)
        self.keys(app.KEY_V)
        self.assertEqual(a.chord_mods, [])
        for code in (app.KEY_V, app.KEY_LEFTALT, app.KEY_LEFTCTRL):
            a.handle_key(code, UP)
        self.worker.push({"ev": "final", "text": "escribe a juan", "flush": True})
        self.finish()
        self.assertEqual(self.to_pc(), ["T", lctrl, both,
                                        report(self.LCTRL | self.LALT, keymap.USAGES[self.KEY_2]),
                                        both, lctrl, bytes(8)])
        # Ctrl+Backspace (a word deleted) while a phrase is typed, then Alt+V.
        a = self.start()
        self.worker.push({"ev": "final", "text": "hola que tal"})
        self.tick()
        self.assertTrue(a.typer.busy)
        a.handle_key(app.KEY_LEFTCTRL, DOWN)
        self.keys(app.KEY_BACKSPACE)
        a.handle_key(app.KEY_BACKSPACE, UP)
        self.keys(app.KEY_LEFTALT, app.KEY_V)
        self.assertEqual(a.chord_mods, [app.KEY_LEFTALT])
        for code in (app.KEY_V, app.KEY_LEFTALT, app.KEY_LEFTCTRL):
            a.handle_key(code, UP)
        self.finish()
        self.assertEqual(self.to_pc(), ["T", lctrl,
                                        report(self.LCTRL, keymap.USAGES[app.KEY_BACKSPACE]),
                                        lctrl, bytes(8)])
        # Ctrl+Z (undo) behind the last dictation's text, then Alt+M.
        a = self.make()
        chars, _ = keymap.text_strokes("x", "es", keymap.DEFAULT_SYSTEM, False)
        a.voice_type(chars, None)
        a.handle_key(app.KEY_LEFTCTRL, DOWN)
        self.keys(self.Z)
        a.handle_key(self.Z, UP)
        self.keys(app.KEY_LEFTALT, app.KEY_M)
        self.assertEqual(a.mode, "mouse")
        for code in (app.KEY_M, app.KEY_LEFTALT, app.KEY_LEFTCTRL):
            a.handle_key(code, UP)
        self.typed()
        self.tick()
        self.assertEqual(self.to_pc(), ["T", lctrl, report(self.LCTRL, keymap.USAGES[self.Z]),
                                        lctrl, bytes(8)])

    def test_ctrl_still_held_and_alt_pressed_again_for_the_next_hotkey(self):
        # Stopped with Alt let go and Ctrl still held (its press held back),
        # then Alt+V (the next dictation) or Alt+Esc (the menu): Ctrl goes to
        # the PC ahead of that Alt, so the hotkey's all-up lets go of
        # Ctrl+Alt, not of a lone Alt (the menu bar of the app in front on
        # Windows, where the next dictation's text would go).
        for key, state in ((app.KEY_V, ("voice", "main")), (app.KEY_ESC, ("keyboard", "menu"))):
            a = self.start()
            self.showing()
            self.chord()
            a.handle_key(app.KEY_LEFTALT, UP)
            self.finish("nos vemos mañana", "punto")
            self.assertEqual((a.mode, a.chord_mods), ("keyboard", [app.KEY_LEFTCTRL]), key)
            self.clock.now = max(self.clock.now, a.vup_at + app.VOICE_BOUNCE)
            self.keys(app.KEY_LEFTALT, key)
            self.assertEqual((a.mode, a.screen), state, key)
            self.assertEqual(self.to_pc(), ["T", "T", report(self.LCTRL),
                                            report(self.LCTRL | self.LALT), bytes(8)], key)

    def test_right_ctrl_and_altgr_are_never_the_hotkeys(self):
        # Only the left Ctrl and Alt make the hotkey: AltGr (Right Alt) held
        # while the words show is the user's, and so is what it types.
        a = self.start()
        self.showing("escribe a juan")
        a.handle_key(self.RIGHT_ALT, DOWN)             # AltGr+2: @ on a Spanish layout
        self.keys(self.KEY_2)
        a.handle_key(self.KEY_2, UP)
        a.handle_key(self.RIGHT_ALT, UP)
        self.assertEqual(self.worker.sent, ["flush"])
        self.hotkey()
        self.assertEqual(self.worker.sent, ["flush", "stop"])
        self.worker.push({"ev": "final", "text": "escribe a juan", "flush": True})
        self.finish()
        altgr, two = keymap.MOD_RALT, keymap.USAGES[self.KEY_2]
        self.assertEqual(self.to_pc(), ["T", report(altgr), report(altgr, two), report(altgr),
                                        bytes(8)])
        # Right Ctrl with the left Alt is no hotkey: that V is the PC's.
        a = self.start()
        self.showing()
        for code in (self.RIGHT_CTRL, app.KEY_LEFTALT, app.KEY_V):
            a.handle_key(code, DOWN)
        self.assertNotIn("stop", self.worker.sent)
        self.assertEqual((a.vstate, a.chord_mods), ("active", []))
        self.assertEqual([item[1] for item in a.vqueue if item[0] == "key"],
                         [self.RIGHT_CTRL, app.KEY_LEFTALT, app.KEY_V])

    def test_a_dictation_started_behind_typed_text(self):
        # Ctrl+Alt+V starting a dictation while the last one's text is still
        # being typed: its Ctrl and Alt wait behind it, and are held back
        # too. Then, as with any start, they are let go for the dictation
        # (voice_enter): a key pressed with them still held is no shortcut.
        a = self.make()
        chars, _ = keymap.text_strokes("x", "es", keymap.DEFAULT_SYSTEM, False)
        a.voice_type(chars, None)
        self.assertTrue(a.voice_keys_wait())
        for code in CTRL_ALT + (app.KEY_V,):
            a.handle_key(code, DOWN)
        a.handle_key(app.KEY_V, UP)
        self.ready()
        self.assertEqual((a.mode, a.vstate, a.vqueue, a.chord_mods), ("voice", "active", [], []))
        self.keys(app.KEY_B)                           # Ctrl and Alt still held
        a.handle_key(app.KEY_B, UP)
        a.handle_key(app.KEY_LEFTCTRL, UP)
        a.handle_key(app.KEY_LEFTALT, UP)
        self.typed()                                   # "x" typed: B goes now
        self.tick()
        self.assertEqual(a.daemon.keyboards(), [report(0, keymap.USAGES[app.KEY_B]), bytes(8)])

    def test_back_in_mouse_mode(self):
        # A dictation started in mouse mode ends there: the hotkey's Ctrl
        # and Alt let go then are no keys and no clicks. Ctrl still held
        # for a click is Ctrl+click.
        a = self.make()
        a.set_mode("mouse")
        self.hotkey()
        self.ready()
        a.daemon.sent.clear()
        self.done = 0
        self.showing()
        self.chord()
        self.finish("nos vemos mañana", "punto")
        self.assertEqual(a.mode, "mouse")
        a.handle_key(app.KEY_LEFTALT, UP)
        self.assertEqual((self.to_pc(), a.daemon.mice()), (["T", "T"], []))
        self.keys(app.KEY_SPACE)                       # a click, Ctrl still held
        a.handle_key(app.KEY_SPACE, UP)
        a.handle_key(app.KEY_LEFTCTRL, UP)
        self.assertEqual(self.to_pc(), ["T", "T", report(self.LCTRL), bytes(8)])
        self.assertEqual(a.daemon.mice(), [ipc.mouse(1), ipc.mouse(0)])
        self.assertLess(a.daemon.sent.index(ipc.keyboard(report(self.LCTRL))),
                        a.daemon.sent.index(ipc.mouse(1)))

    def test_the_other_hotkeys_finishing_a_dictation(self):
        # Ctrl+Alt+Esc (to the menu) and Ctrl+Alt+M (to mouse mode) finish
        # it the same way.
        for key, screen, mode in ((app.KEY_ESC, "menu", "keyboard"), (app.KEY_M, "main", "mouse")):
            a = self.start()
            self.showing()
            for code in CTRL_ALT + (key,):
                a.handle_key(code, DOWN)
            for code in CTRL_ALT + (key,):
                a.handle_key(code, UP)
            self.finish("nos vemos mañana", "punto")
            self.assertEqual((a.screen, a.mode), (screen, mode), key)
            self.assertEqual(self.to_pc(), ["T", "T"], key)

    def test_the_chord_read_up_and_down_again(self):
        # Tilted, every held key reads up and down again: the Ctrl and Alt
        # back with the same V are still the hotkey's.
        a = self.start()
        self.showing()
        self.clock.now = max(self.clock.now, a.vup_at + app.VOICE_BOUNCE)
        for code in CTRL_ALT + (app.KEY_V,):
            a.handle_key(code, DOWN)
        self.assertEqual(self.worker.sent, ["stop"])
        for code in (app.KEY_V,) + CTRL_ALT:
            a.handle_key(code, UP)
        self.clock.now += 0.1
        for code in CTRL_ALT + (app.KEY_V,):           # Ctrl and Alt back first
            a.handle_key(code, DOWN)
        self.assertEqual(self.worker.sent, ["stop"])   # the same press
        for code in (app.KEY_V,) + CTRL_ALT:
            a.handle_key(code, UP)
        self.finish("nos vemos mañana", "punto")
        self.assertEqual(self.to_pc(), ["T", "T"])
        # Alt first, then Ctrl (as often): the same, and they are held back
        # in the order they went down.
        a = self.start()
        self.showing()
        self.clock.now = max(self.clock.now, a.vup_at + app.VOICE_BOUNCE)
        self.keys(app.KEY_LEFTALT, app.KEY_LEFTCTRL, app.KEY_V)
        self.assertEqual((a.vqueue, a.chord_mods),
                         ([("mark", "stop")], [app.KEY_LEFTALT, app.KEY_LEFTCTRL]))
        for code in (app.KEY_V, app.KEY_LEFTCTRL, app.KEY_LEFTALT):
            a.handle_key(code, UP)
        self.clock.now += 0.1
        self.keys(app.KEY_LEFTALT, app.KEY_LEFTCTRL, app.KEY_V)    # read down again
        self.assertEqual((a.vqueue, a.chord_mods),
                         ([("mark", "stop")], [app.KEY_LEFTALT, app.KEY_LEFTCTRL]))
        for code in (app.KEY_V, app.KEY_LEFTCTRL, app.KEY_LEFTALT):
            a.handle_key(code, UP)
        self.finish("nos vemos mañana", "punto")
        self.assertEqual(self.to_pc(), ["T", "T"])

    def test_win_or_shift_held_with_the_hotkey(self):
        # Win (or Shift) held with Ctrl+Alt+V while the words show is the
        # hotkey's too: left in the queue alone, Win pressed and let go
        # after the text opened the Start menu.
        for extra in (self.LEFT_GUI, app.KEY_LEFTSHIFT):
            with self.subTest(extra=extra):
                a = self.start()
                self.showing()
                self.clock.now = max(self.clock.now, a.vup_at + app.VOICE_BOUNCE)
                self.keys(extra, app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_V)
                self.assertEqual((a.vqueue, a.chord_mods), ([("mark", "stop")],
                                 [extra, app.KEY_LEFTCTRL, app.KEY_LEFTALT]))
                for code in (app.KEY_V, extra, app.KEY_LEFTCTRL, app.KEY_LEFTALT):
                    a.handle_key(code, UP)
                self.finish("nos vemos mañana", "punto")
                self.assertEqual(self.to_pc(), ["T", "T"])
        # Still held as a key goes down: they go first, Win too (Win+Ctrl+Alt+E).
        a = self.start()
        self.showing()
        self.clock.now = max(self.clock.now, a.vup_at + app.VOICE_BOUNCE)
        self.keys(self.LEFT_GUI, app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_V)
        a.handle_key(app.KEY_V, UP)
        self.finish("nos vemos mañana")
        a.daemon.sent.clear()
        self.keys(18)                                  # E
        self.assertEqual(self.to_pc()[:3], [report(keymap.MOD_LGUI),
                                            report(keymap.MOD_LGUI | self.LCTRL),
                                            report(keymap.MOD_LGUI | self.LCTRL | self.LALT)])

    def test_ctrl_or_alt_read_up_and_down_while_the_chord_is_made(self):
        # Tilted while the chord is made, Alt reads up and down again before
        # the V: every press and release of it there is the hotkey's. Left
        # behind, they were an Alt pressed and let go alone after the text.
        both = (app.KEY_LEFTCTRL, app.KEY_LEFTALT)
        # With the words showing.
        a = self.start()
        self.showing()
        self.clock.now = max(self.clock.now, a.vup_at + app.VOICE_BOUNCE)
        a.handle_key(app.KEY_LEFTCTRL, DOWN)
        for value in (DOWN, UP, DOWN):
            a.handle_key(app.KEY_LEFTALT, value)
        a.handle_key(app.KEY_V, DOWN)
        self.assertEqual((a.vqueue, a.chord_mods), ([("mark", "stop")], list(both)))
        for code in (app.KEY_V,) + both:
            a.handle_key(code, UP)
        self.finish("nos vemos mañana", "punto")
        self.assertEqual(self.to_pc(), ["T", "T"])
        # With a phrase being typed and nothing showing.
        a = self.start()
        self.clock.now = max(self.clock.now, a.vup_at + app.VOICE_BOUNCE)
        self.worker.push({"ev": "final", "text": "hola que tal"})
        self.tick()
        self.assertTrue(a.typer.busy)
        a.handle_key(app.KEY_LEFTCTRL, DOWN)
        for value in (DOWN, UP, DOWN):
            a.handle_key(app.KEY_LEFTALT, value)
        a.handle_key(app.KEY_V, DOWN)
        self.assertEqual((a.vqueue, a.chord_mods), ([("mark", "stop")], list(both)))
        for code in (app.KEY_V,) + both:
            a.handle_key(code, UP)
        self.finish()
        self.assertEqual(self.to_pc(), ["T"])
        # After the V, Ctrl reads up and down (Alt's press, still held, is
        # put back ahead of it), then Alt, then the V: all the same press.
        a = self.start()
        self.showing()
        self.chord()
        self.clock.now += 0.05
        for code in both:
            a.handle_key(code, UP)
            a.handle_key(code, DOWN)
        a.handle_key(app.KEY_V, DOWN)
        self.assertEqual(self.worker.sent, ["stop"])
        self.assertEqual((a.vqueue, a.chord_mods), ([("mark", "stop")], list(both)))
        for code in (app.KEY_V,) + both:
            a.handle_key(code, UP)
        self.finish("nos vemos mañana", "punto")
        self.assertEqual(self.to_pc(), ["T", "T"])

    def test_keys_that_never_reach_the_pc_leave_them_held_back(self):
        # The hotkey's Alt still held (Ctrl let go) as a key goes down that
        # reaches the PC as no key and no click: Alt's press does not go
        # either. Pressed alone and let go there, it would open the menu bar.
        left = report(0, keymap.USAGES[app.KEY_LEFT])
        # Fn for an arrow, Alt let go before the arrow: after the dictation,
        # and while its phrases are still to come.
        for after in (True, False):
            a = self.start()
            self.showing()
            self.chord()
            a.handle_key(app.KEY_LEFTCTRL, UP)
            if after:
                self.finish("nos vemos mañana", "punto")
                self.assertEqual(a.mode, "keyboard")
            a.handle_key(self.FN, DOWN)
            a.handle_key(app.KEY_LEFTALT, UP)
            self.keys(app.KEY_LEFT)
            a.handle_key(app.KEY_LEFT, UP)
            a.handle_key(self.FN, UP)
            if not after:
                self.finish("nos vemos mañana", "punto")
            self.assertEqual(self.to_pc(), ["T", "T", left, bytes(8)], after)
        # Back in mouse mode: the pointer, Shift, the wheel, R or Esc.
        for key in (self.F, app.KEY_LEFTSHIFT, app.KEY_E, app.KEY_R, app.KEY_ESC):
            a = self.make()
            a.set_mode("mouse")
            self.hotkey()
            self.ready()
            a.daemon.sent.clear()
            self.done = 0
            self.showing()
            self.chord()
            self.finish("nos vemos mañana", "punto")
            self.assertEqual(a.mode, "mouse", key)
            a.handle_key(app.KEY_LEFTCTRL, UP)
            a.handle_key(key, DOWN)
            a.handle_key(app.KEY_LEFTALT, UP)
            a.handle_key(key, UP)
            self.assertEqual(self.to_pc(), ["T", "T"], key)
        # Enter to page the PC again after it went away mid-stop.
        a = self.start()
        self.showing()
        self.chord()
        self.worker.push({"ev": "final", "text": "nos vemos mañana"})
        self.tick()
        self.typed(result=ipc.TYPED_LOST)
        self.assertEqual((a.mode, a.vstate, a.chord_mods),
                         ("voice", "paused_pc", list(CTRL_ALT)))
        a.handle_key(app.KEY_LEFTCTRL, UP)
        self.keys(app.KEY_ENTER)
        self.assertEqual(a.vstate, "waitpc")
        a.handle_key(app.KEY_LEFTALT, UP)
        a.handle_key(app.KEY_ENTER, UP)
        self.assertEqual(self.to_pc(), ["T"])

    def test_alt_alone_on_the_pc_as_text_is_typed(self):
        # Alt went to the PC with nothing showing (pressed first for the
        # hotkey), then text is typed: everything goes up first, and Ctrl
        # inside that Alt keeps it from opening the menu bar.
        lalt, both = report(self.LALT), report(self.LCTRL | self.LALT)
        # Words came before the rest of the hotkey.
        a = self.start()
        self.clock.now = max(self.clock.now, a.vup_at + app.VOICE_BOUNCE)
        a.handle_key(app.KEY_LEFTALT, DOWN)
        self.showing()
        self.keys(app.KEY_LEFTCTRL, app.KEY_V)
        for code in (app.KEY_V, app.KEY_LEFTCTRL, app.KEY_LEFTALT):
            a.handle_key(code, UP)
        self.finish("nos vemos mañana", "punto")
        self.assertEqual(self.to_pc(), [lalt, both, bytes(8), "T", "T"])
        # A phrase ended as it went down.
        a = self.start()
        self.clock.now = max(self.clock.now, a.vup_at + app.VOICE_BOUNCE)
        a.handle_key(app.KEY_LEFTALT, DOWN)
        self.worker.push({"ev": "final", "text": "hola"})
        self.tick()
        self.keys(app.KEY_LEFTCTRL, app.KEY_V)
        for code in (app.KEY_V, app.KEY_LEFTCTRL, app.KEY_LEFTALT):
            a.handle_key(code, UP)
        self.finish()
        self.assertEqual(self.to_pc(), [lalt, both, bytes(8), "T"])

    def test_alt_alone_on_the_pc_and_nothing_typed(self):
        # The same, but the stop types nothing (the words showing ended as
        # no phrase): Ctrl, held back, goes into that Alt as the hotkey is
        # made, not with the text, so letting Alt go is no lone Alt. Also
        # with Esc (the menu) as the hotkey, and in mouse mode.
        lalt, both = report(self.LALT), report(self.LCTRL | self.LALT)
        for key, mode in ((app.KEY_V, "keyboard"), (app.KEY_ESC, "keyboard"),
                          (app.KEY_V, "mouse")):
            a = self.make()
            a.set_mode(mode)
            self.hotkey()
            self.ready()
            a.daemon.sent.clear()
            self.done = 0
            self.clock.now = max(self.clock.now, a.vup_at + app.VOICE_BOUNCE)
            a.handle_key(app.KEY_LEFTALT, DOWN)
            self.showing()
            self.keys(app.KEY_LEFTCTRL, key)
            self.assertEqual(self.to_pc(), [lalt, both], (key, mode))
            for code in (key, app.KEY_LEFTCTRL, app.KEY_LEFTALT):
                a.handle_key(code, UP)
            self.worker.push({"ev": "partial", "text": ""})
            self.finish()
            self.assertEqual(a.mode, mode, (key, mode))
            self.assertEqual(self.to_pc(), [lalt, both, bytes(8)], (key, mode))

    def test_ctrl_or_alt_read_up_and_down_as_they_are_let_go(self):
        # Tilted as the hotkey is let go, Alt (or both) reads up and down
        # again after Ctrl went up: the same press, still held back, as V's
        # is. Taken as a new one, Alt went to the PC alone after the text,
        # and let go, it was a lone Alt. While the phrases are still to
        # come, and after the dictation.
        for ended in (False, True):
            for bouncing in ((app.KEY_LEFTALT,), CTRL_ALT):
                a = self.start()
                self.showing()
                self.chord()
                if bouncing == (app.KEY_LEFTALT,):
                    a.handle_key(app.KEY_LEFTCTRL, UP)
                if ended:
                    self.finish("nos vemos mañana", "punto")
                for dt, value in ((0.05, UP), (0.03, DOWN), (0.2, UP)):
                    self.clock.now += dt
                    for code in bouncing:
                        a.handle_key(code, value)
                if not ended:
                    self.finish("nos vemos mañana", "punto")
                self.assertEqual((self.to_pc(), a.chord_mods), (["T", "T"], []),
                                 (ended, bouncing))
        # Down again later than that, Alt is a new press: the user's, alone.
        a = self.start()
        self.showing()
        self.chord()
        a.handle_key(app.KEY_LEFTCTRL, UP)
        a.handle_key(app.KEY_LEFTALT, UP)
        self.finish("nos vemos mañana", "punto")
        self.clock.now += app.VOICE_BOUNCE
        self.keys(app.KEY_LEFTALT)
        a.handle_key(app.KEY_LEFTALT, UP)
        self.assertEqual(self.to_pc(), ["T", "T", report(self.LALT), bytes(8)])

    def test_alt_read_up_and_down_with_ctrl_held_after_a_mode_change(self):
        # Ctrl+Alt held as a hotkey changes the mode (a dictation starts,
        # Ctrl+Alt+M from keyboard mode, or a dictation it finished ends in
        # mouse mode): everything went up on the PC. Alt reading up and
        # down (tilted) with Ctrl still held is the same press, let go
        # there (it used to go back with Ctrl ahead of it): nothing reaches
        # the PC, so letting them go is no lone Alt. (Ctrl let go first,
        # and Alt pressed again later: HotkeyModsLetGoTest.)
        ctrl, both = report(self.LCTRL), report(self.LCTRL | self.LALT)
        tilt = ((app.KEY_LEFTALT, UP), (app.KEY_LEFTALT, DOWN),
                (app.KEY_LEFTCTRL, UP), (app.KEY_LEFTALT, UP))
        for key, mode in ((app.KEY_V, "voice"), (app.KEY_M, "mouse")):
            a = self.make()
            self.keys(app.KEY_LEFTCTRL, app.KEY_LEFTALT, key)
            a.handle_key(key, UP)
            if key == app.KEY_V:
                self.ready()
            self.assertEqual(a.mode, mode)
            for code, value in tilt:
                a.handle_key(code, value)
            self.assertEqual(self.to_pc(), [ctrl, both, bytes(8)], key)
            self.assertEqual(a.kb.last, bytes(8), key)
        a = self.start()
        self.showing()
        self.clock.now = max(self.clock.now, a.vup_at + app.VOICE_BOUNCE)
        self.keys(app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_M)
        a.handle_key(app.KEY_M, UP)
        self.finish("nos vemos")
        self.assertEqual(a.mode, "mouse")
        for code, value in tilt:
            a.handle_key(code, value)
        self.assertEqual(self.to_pc(), ["T"])

    def test_other_keys_held_while_the_words_showed_go_after_every_phrase(self):
        # Shift pressed while the words showed, then the hotkey: Shift is
        # the hotkey's (test_win_or_shift_held_with_the_hotkey), so nothing
        # of it goes between the phrases (where it used to go) or after
        # them, and still held, it goes with the next key: a capital.
        a = self.start()
        self.showing()
        a.handle_key(app.KEY_LEFTSHIFT, DOWN)
        self.hotkey()
        self.finish("nos vemos mañana", "punto")
        self.assertEqual(self.to_pc(), ["T", "T"])
        a.handle_key(30, DOWN)                         # A
        self.assertEqual(self.to_pc()[2:], [report(keymap.MOD_LSHIFT),
                                            report(keymap.MOD_LSHIFT, 0x04)])
        a.handle_key(30, UP)
        a.handle_key(app.KEY_LEFTSHIFT, UP)
        self.assertEqual(self.to_pc()[-1], bytes(8))


class HotkeyModsLetGoTest(VoiceBase):
    """A hotkey that lets everything go on the PC (release_to_pc) while its
    Ctrl and Alt are still held: Ctrl+Alt+M switching modes, Ctrl+Alt+V
    starting a dictation, Ctrl+Alt+Esc opening the menu, Ctrl+Alt+M ending
    a dictation; or Ctrl and Alt pressed on the menu (Ctrl+Alt+Esc again
    closes it). Tilted, a held key reads up and down within VOICE_BOUNCE:
    with Ctrl let go first, Alt reading up and down went to the PC alone,
    pressed and let go ([C] [C+A] [] [A] []), which opens the menu bar of
    the app in front on Windows, and the next keys went there. The same
    after a dictation ended with no words showing (its Ctrl and Alt went to
    the PC). Pressed again at once on purpose (Ctrl+V right after), Ctrl or
    Alt must still reach the PC with its key."""

    LCTRL, LALT = keymap.MOD_LCTRL, keymap.MOD_LALT
    TAB, T, Z, C, LEFT_GUI = 15, 20, 44, 46, 125
    # Ctrl let go first, then Alt reads up and down and is let go.
    CTRL_FIRST = ((app.KEY_LEFTCTRL, UP), (app.KEY_LEFTALT, UP), (app.KEY_LEFTALT, DOWN),
                  (app.KEY_LEFTALT, UP))
    # Both read up and down, Ctrl back (and up again) before Alt.
    BOTH = ((app.KEY_LEFTCTRL, UP), (app.KEY_LEFTALT, UP), (app.KEY_LEFTCTRL, DOWN),
            (app.KEY_LEFTCTRL, UP), (app.KEY_LEFTALT, DOWN), (app.KEY_LEFTALT, UP))
    # Alt reads up and down with Ctrl still held, then Ctrl and Alt let go.
    CTRL_HELD = ((app.KEY_LEFTALT, UP), (app.KEY_LEFTALT, DOWN), (app.KEY_LEFTCTRL, UP),
                 (app.KEY_LEFTALT, UP))
    # The same, Alt reading up and down twice: the second time is the same
    # press too (taken as a new one, Ctrl went in first, and once Ctrl was
    # let go, the PC had Alt alone to let go).
    CTRL_HELD_TWICE = ((app.KEY_LEFTALT, UP), (app.KEY_LEFTALT, DOWN)) + CTRL_HELD

    def tilt(self, steps, dt=0.05):
        """Each step dt s after the last: all of them within VOICE_BOUNCE."""
        for code, value in steps:
            self.clock.now += dt
            self.a.handle_key(code, value)

    def to_pc(self):
        """What reached the PC, in order: "T" for each typing batch, and
        every keyboard report."""
        return ["T" if m[:1] == b"T" else m[1:] for m in self.a.daemon.sent
                if m[:1] in (b"T", b"K")]

    def made(self):
        """Ctrl and Alt reached the PC as they went down, and the hotkey let
        everything go there."""
        return [report(self.LCTRL), report(self.LCTRL | self.LALT), bytes(8)]

    def test_ctrl_alt_m_from_keyboard_and_from_mouse_mode(self):
        for start, mode in (("keyboard", "mouse"), ("mouse", "keyboard")):
            for steps in (self.CTRL_FIRST, self.BOTH, self.CTRL_HELD, self.CTRL_HELD_TWICE):
                with self.subTest(start=start, steps=steps):
                    a = self.make()
                    a.set_mode(start)
                    self.keys(app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_M)
                    a.handle_key(app.KEY_M, UP)
                    self.assertEqual(a.mode, mode)
                    self.tilt(steps)
                    self.assertEqual(self.to_pc(), self.made())
                    self.assertEqual((a.daemon.mice(), a.kb.last), ([], bytes(8)))
        # Win held with them (Win+Ctrl+Alt+M): reading up and down after
        # them, it is no lone Win either (the Start menu).
        gui = keymap.MOD_LGUI
        a = self.make()
        self.keys(self.LEFT_GUI, app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_M)
        a.handle_key(app.KEY_M, UP)
        self.tilt(self.CTRL_FIRST + ((self.LEFT_GUI, UP), (self.LEFT_GUI, DOWN),
                                     (self.LEFT_GUI, UP)))
        self.assertEqual(self.to_pc(), [report(gui), report(gui | self.LCTRL),
                                        report(gui | self.LCTRL | self.LALT), bytes(8)])

    def test_a_modifier_waiting_behind_typed_text_is_not_let_go(self):
        # Ctrl+Z behind the last dictation's text, then Alt+M with Ctrl
        # still held: Ctrl's press reaches the PC after the text, so its
        # release must too (it would stay down there), while Alt, the
        # hotkey's, is let go.
        a = self.make()
        chars, _ = keymap.text_strokes("x", "es", keymap.DEFAULT_SYSTEM, False)
        a.voice_type(chars, None)
        a.handle_key(app.KEY_LEFTCTRL, DOWN)
        self.keys(self.Z)
        a.handle_key(self.Z, UP)
        self.keys(app.KEY_LEFTALT, app.KEY_M)
        a.handle_key(app.KEY_M, UP)
        self.assertEqual((a.mode, a.mods_let_go), ("mouse", [app.KEY_LEFTALT]))
        self.tilt(((app.KEY_LEFTALT, UP), (app.KEY_LEFTALT, DOWN), (app.KEY_LEFTALT, UP)))
        self.typed()
        self.tick()
        a.handle_key(app.KEY_LEFTCTRL, UP)
        ctrl_z = report(self.LCTRL, keymap.USAGES[self.Z])
        self.assertEqual(self.to_pc(), ["T", report(self.LCTRL), ctrl_z, report(self.LCTRL),
                                        bytes(8)])
        self.assertEqual((a.daemon.mice(), a.kb.last), ([], bytes(8)))

    def test_ctrl_alt_v_starting_a_dictation(self):
        # Also with words showing as Alt reads down again: that press is not
        # held behind them, to go to the PC alone after their text.
        for showing in (False, True):
            with self.subTest(showing=showing):
                a = self.make()
                self.keys(app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_V)
                a.handle_key(app.KEY_V, UP)
                self.ready()
                self.assertEqual((a.mode, a.vstate), ("voice", "active"))
                if showing:
                    self.worker.push({"ev": "partial", "text": "hola"})
                    self.tick()
                self.tilt(self.CTRL_FIRST)
                self.assertEqual(a.vqueue, [])
                if showing:
                    self.worker.push({"ev": "final", "text": "hola"})
                    self.tick()
                    self.typed()
                    self.tick()
                self.assertEqual(self.to_pc(), self.made() + ["T"] * showing)

    def test_ctrl_alt_m_ending_a_dictation_with_words_showing(self):
        # Its Ctrl and Alt are held back behind the words (chord_hold_back),
        # and the mode changes once their phrase is typed. Ctrl let go then,
        # or while the phrase is still to come.
        for early in (False, True):
            with self.subTest(early=early):
                a = self.make()
                self.hotkey()
                self.ready()
                a.daemon.sent.clear()
                self.worker.push({"ev": "partial", "text": "nos vemos"})
                self.tick()
                self.clock.now = max(self.clock.now, a.vup_at + app.VOICE_BOUNCE)
                self.keys(app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_M)
                a.handle_key(app.KEY_M, UP)
                if early:
                    a.handle_key(app.KEY_LEFTCTRL, UP)
                self.worker.push({"ev": "mic_closed"}, {"ev": "final", "text": "nos vemos"},
                                 {"ev": "idle", "reason": "stop", "rss_mb": 1, "lost_s": 0})
                self.tick()
                self.typed()
                self.tick()
                self.assertEqual(a.mode, "mouse")
                self.tilt(self.CTRL_FIRST[1:] if early else self.CTRL_FIRST)
                self.assertEqual(self.to_pc(), ["T"])
                self.assertEqual((a.daemon.mice(), a.kb.last), ([], bytes(8)))

    def test_the_menu_closed_with_ctrl_alt_still_held(self):
        # Ctrl+Alt+Esc opens the menu and an Esc tap closes it, Ctrl and Alt
        # still held from the hotkey.
        a = self.make()
        self.keys(app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_ESC)
        a.handle_key(app.KEY_ESC, UP)
        self.assertEqual(a.screen, "menu")
        self.keys(app.KEY_ESC)
        a.handle_key(app.KEY_ESC, UP)
        self.assertEqual(a.screen, "main")
        self.tilt(self.CTRL_FIRST)
        self.assertEqual(self.to_pc(), self.made())
        # Closed with Ctrl+Alt+Esc again: those Ctrl and Alt, pressed on the
        # menu, never reached the PC, and reading up and down they do not.
        a = self.make()
        self.keys(app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_ESC)
        for code in (app.KEY_ESC, app.KEY_LEFTCTRL, app.KEY_LEFTALT):
            a.handle_key(code, UP)
        self.clock.now += 1
        self.keys(app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_ESC)
        a.handle_key(app.KEY_ESC, UP)
        self.assertEqual(a.screen, "main")
        self.tilt(self.CTRL_FIRST)
        self.assertEqual(self.to_pc(), self.made())
        # Still held back on the main screen, they are not the next key's
        # (as before: they never reached the PC).
        a = self.make()
        self.keys(app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_ESC)
        for code in (app.KEY_ESC, app.KEY_LEFTCTRL, app.KEY_LEFTALT):
            a.handle_key(code, UP)
        self.clock.now += 1
        self.keys(app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_ESC)
        a.handle_key(app.KEY_ESC, UP)
        self.keys(app.KEY_B)
        for code in (app.KEY_B, app.KEY_LEFTCTRL, app.KEY_LEFTALT):
            a.handle_key(code, UP)
        self.assertEqual(self.to_pc(), self.made() + [report(0, keymap.USAGES[app.KEY_B]),
                                                      bytes(8)])

    def test_alt_pressed_again_later_reaches_the_pc(self):
        # Only a press within VOICE_BOUNCE of the release, with no other key
        # between, is the same one: Alt+Tab right after works.
        lalt, tab = report(self.LALT), report(self.LALT, keymap.USAGES[self.TAB])
        alt_tab = [lalt, tab, lalt, bytes(8)]
        # Later than VOICE_BOUNCE, from either mode.
        for start in ("mouse", "keyboard"):
            a = self.make()
            a.set_mode(start)
            self.keys(app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_M)
            a.handle_key(app.KEY_M, UP)
            self.tilt(self.CTRL_FIRST[:2])
            self.clock.now += app.VOICE_BOUNCE
            for code, value in ((app.KEY_LEFTALT, DOWN), (self.TAB, DOWN), (self.TAB, UP),
                                (app.KEY_LEFTALT, UP)):
                a.handle_key(code, value)
            self.assertEqual(self.to_pc(), self.made() + alt_tab, start)
        # Sooner, but after another key (Tab alone, then Alt+Tab).
        a = self.make()
        a.set_mode("mouse")
        self.keys(app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_M)
        a.handle_key(app.KEY_M, UP)
        self.tilt(self.CTRL_FIRST[:2])
        for code, value in ((self.TAB, DOWN), (self.TAB, UP), (app.KEY_LEFTALT, DOWN),
                            (self.TAB, DOWN), (self.TAB, UP), (app.KEY_LEFTALT, UP)):
            a.handle_key(code, value)
        self.assertEqual(self.to_pc(), self.made() + [report(0, keymap.USAGES[self.TAB]),
                                                      bytes(8)] + alt_tab)
        # With Ctrl still held: Ctrl goes in first (no Alt alone to let go),
        # and its release reaches the PC too (nothing stays down there).
        a = self.make()
        self.keys(app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_M)
        a.handle_key(app.KEY_M, UP)
        a.handle_key(app.KEY_LEFTALT, UP)
        self.clock.now += app.VOICE_BOUNCE
        a.handle_key(app.KEY_LEFTALT, DOWN)
        a.handle_key(app.KEY_LEFTCTRL, UP)
        a.handle_key(app.KEY_LEFTALT, UP)
        self.assertEqual(self.to_pc(), self.made() + [report(self.LCTRL),
                                                      report(self.LCTRL | self.LALT),
                                                      lalt, bytes(8)])
        self.assertEqual(a.kb.last, bytes(8))

    def shortcut(self, mod, code, gap=0.15):
        """mod pressed gap s after the last key went up, code pressed and
        let go with it, then mod let go."""
        self.clock.now += gap
        for key, value in ((mod, DOWN), (code, DOWN), (code, UP), (mod, UP)):
            self.clock.now += 0.05
            self.a.handle_key(key, value)

    def test_ctrl_or_alt_pressed_again_at_once_still_reach_the_pc(self):
        # Let go and pressed again within VOICE_BOUNCE with no other key
        # between, as tilted, but meant: the next key gets it first. It was
        # dropped as a tilt: Ctrl+V right after Ctrl+Alt+M typed a plain "v"
        # into the document, and Alt+Tab was a Tab.
        lctrl = report(self.LCTRL)
        ctrl_c =[lctrl, report(self.LCTRL, keymap.USAGES[self.C]), lctrl, bytes(8)]
        let_go = ((app.KEY_LEFTALT, UP), (app.KEY_LEFTCTRL, UP))
        # (Ctrl+V back in keyboard mode; Ctrl+T in mouse mode, where V clicks.)
        for start, code in (("mouse", app.KEY_V), ("keyboard", self.T)):
            for mod, bit, key in ((app.KEY_LEFTCTRL, self.LCTRL, code),
                                  (app.KEY_LEFTALT, self.LALT, self.TAB)):
                with self.subTest(start=start, mod=mod):
                    a = self.make()
                    a.set_mode(start)
                    self.keys(app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_M)
                    a.handle_key(app.KEY_M, UP)
                    self.tilt(let_go if mod == app.KEY_LEFTCTRL else let_go[::-1])
                    self.shortcut(mod, key)
                    # Still the hotkey's once let go: reading up and down
                    # again (tilted) after Alt+Tab is no lone Alt.
                    self.tilt(((mod, DOWN), (mod, UP)))
                    self.assertEqual(self.to_pc(), self.made() + [
                        report(bit), report(bit, keymap.USAGES[key]), report(bit), bytes(8)])
        # The menu opened and closed by an Esc tap, or by Ctrl+Alt+Esc again
        # (those Ctrl and Alt pressed on the menu), then Ctrl+C.
        for again in (False, True):
            with self.subTest(again=again):
                a = self.make()
                self.keys(app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_ESC)
                if again:
                    for code in (app.KEY_ESC, app.KEY_LEFTALT, app.KEY_LEFTCTRL):
                        a.handle_key(code, UP)
                    self.clock.now += 1
                    self.keys(app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_ESC)
                    a.handle_key(app.KEY_ESC, UP)
                else:
                    a.handle_key(app.KEY_ESC, UP)
                    self.keys(app.KEY_ESC)
                    a.handle_key(app.KEY_ESC, UP)
                self.assertEqual(a.screen, "main")
                self.tilt(let_go)
                self.shortcut(app.KEY_LEFTCTRL, self.C)
                self.assertEqual(self.to_pc(), self.made() + ctrl_c)
        # Win next: Ctrl goes first, so Win is no lone Win (the Start menu).
        a = self.make()
        self.keys(app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_M)
        a.handle_key(app.KEY_M, UP)
        self.tilt(let_go)
        self.shortcut(app.KEY_LEFTCTRL, self.LEFT_GUI)
        gui = keymap.MOD_LGUI
        self.assertEqual(self.to_pc(), self.made() + [lctrl, report(self.LCTRL | gui), lctrl,
                                                      bytes(8)])
        # Ctrl+wheel (zoom) in mouse mode: Ctrl goes first too, as before (it
        # went nowhere and the PC scrolled), and with a pointer key. Alt
        # stays held back there: before no key at all, it is a lone Alt.
        for mod, code, sent in ((app.KEY_LEFTCTRL, app.KEY_E, [lctrl, bytes(8)]),
                                (app.KEY_LEFTCTRL, app.KEY_UP, [lctrl, bytes(8)]),
                                (app.KEY_LEFTALT, app.KEY_E, [])):
            with self.subTest(mod=mod, code=code):
                a = self.make()
                self.keys(app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_M)
                a.handle_key(app.KEY_M, UP)
                self.assertEqual(a.mode, "mouse")
                self.tilt(let_go if mod == app.KEY_LEFTCTRL else let_go[::-1])
                self.shortcut(mod, code)
                self.assertEqual(self.to_pc(), self.made() + sent)
                self.assertEqual(a.daemon.mice(),
                                 [ipc.mouse(0, wheel=1)] if code == app.KEY_E else [])
        # With the hotkey's Ctrl still held (let go on the PC), Alt reading
        # up and down stays let go there, as Ctrl: a click in mouse mode
        # goes alone, never with Alt and without Ctrl.
        a = self.make()
        self.keys(app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_M)
        a.handle_key(app.KEY_M, UP)
        self.tilt(((app.KEY_LEFTALT, UP), (app.KEY_LEFTALT, DOWN)))
        self.keys(app.KEY_ENTER)
        a.handle_key(app.KEY_ENTER, UP)
        self.tilt(let_go)
        self.assertEqual(self.to_pc(), self.made())
        self.assertEqual(a.daemon.mice(), [ipc.mouse(1), ipc.mouse(0)])
        # Pressed again on the menu, it stays let go there, as any modifier
        # pressed on the menu: closed, the next key goes alone (as before).
        a = self.make()
        self.keys(app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_ESC)
        a.handle_key(app.KEY_ESC, UP)
        self.tilt(let_go + ((app.KEY_LEFTCTRL, DOWN),))
        self.clock.now += 1
        self.keys(app.KEY_ESC)                      # a tap closes the menu
        a.handle_key(app.KEY_ESC, UP)
        self.assertEqual(a.screen, "main")
        self.keys(self.C)
        for code in (self.C, app.KEY_LEFTCTRL):
            a.handle_key(code, UP)
        self.assertEqual(self.to_pc(), self.made() + [report(0, keymap.USAGES[self.C]),
                                                      bytes(8)])

    def test_a_dictation_ended_with_no_words_showing(self):
        # Ctrl+Alt+V, M or Esc ends a dictation with no words showing: its
        # Ctrl and Alt reached the PC as they went down (nothing to hold them
        # behind), and the hotkey only starts the stop. Ctrl let go first,
        # then Alt reading up and down, while the stop finishes or after it,
        # went to the PC alone, a lone Alt.
        lctrl, lalt = report(self.LCTRL), report(self.LALT)
        made = [lctrl, report(self.LCTRL | self.LALT)]
        for key, mode, screen in ((app.KEY_V, "keyboard", "main"), (app.KEY_M, "mouse", "main"),
                                  (app.KEY_ESC, "keyboard", "menu")):
            for steps in (self.CTRL_FIRST, self.BOTH, self.CTRL_HELD, self.CTRL_HELD_TWICE):
                for during in (True, False):
                    with self.subTest(key=key, steps=steps, during=during):
                        a = self.make()
                        self.hotkey()
                        self.ready()
                        self.clock.now += app.VOICE_BOUNCE
                        a.daemon.sent.clear()
                        self.keys(app.KEY_LEFTCTRL, app.KEY_LEFTALT, key)
                        a.handle_key(key, UP)
                        self.assertEqual(a.vstate, "stopping")
                        if during:
                            self.tilt(steps)
                        self.worker.push({"ev": "mic_closed"},
                                         {"ev": "idle", "reason": "stop", "rss_mb": 1,
                                          "lost_s": 0})
                        self.tick()
                        if not during:
                            self.tilt(steps)
                        self.tick(1)
                        self.assertEqual((a.mode, a.screen), (mode, screen))
                        sent = self.to_pc()
                        self.assertEqual(sent[:2], made)
                        # Then only let go: never Alt alone pressed from nothing.
                        for before, now in zip(sent, sent[1:]):
                            self.assertFalse(before == bytes(8) and now == lalt, sent)
                        self.assertEqual(a.kb.last, bytes(8))
        # Pressed again at once for a shortcut, Ctrl still goes with it,
        # after the stop's text.
        a = self.make()
        self.hotkey()
        self.ready()
        self.clock.now += app.VOICE_BOUNCE
        a.daemon.sent.clear()
        self.keys(app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_V)
        a.handle_key(app.KEY_V, UP)
        self.tilt(((app.KEY_LEFTALT, UP), (app.KEY_LEFTCTRL, UP)))
        self.shortcut(app.KEY_LEFTCTRL, self.C)
        self.worker.push({"ev": "mic_closed"},
                         {"ev": "idle", "reason": "stop", "rss_mb": 1, "lost_s": 0})
        self.tick()
        self.assertEqual(self.to_pc(), made + [lctrl, bytes(8), lctrl,
                                               report(self.LCTRL, keymap.USAGES[self.C]), lctrl,
                                               bytes(8)])

    def test_a_release_made_on_the_menu_follows_its_waiting_press(self):
        # Ctrl+Z behind the last dictation's text, then Alt+Esc with Ctrl
        # still held opens the menu: Ctrl's press waits for the text, so the
        # menu leaves it down (release_to_pc), and its release, made on the
        # menu, goes after it. It was ignored there: with the menu closed
        # before the text was typed, Ctrl stayed down on the PC, and every
        # key after it reached the PC as a shortcut (Ctrl+A, Ctrl+W).
        A, W = 30, 17
        ctrl_z = [report(self.LCTRL), report(self.LCTRL, keymap.USAGES[self.Z]),
                  report(self.LCTRL), bytes(8)]
        for close in (True, False):
            with self.subTest(close=close):
                a = self.make()
                chars, _ = keymap.text_strokes("x", "es", keymap.DEFAULT_SYSTEM, False)
                a.voice_type(chars, None)
                a.handle_key(app.KEY_LEFTCTRL, DOWN)
                self.keys(self.Z)
                a.handle_key(self.Z, UP)
                self.keys(app.KEY_LEFTALT, app.KEY_ESC)
                self.assertEqual(a.screen, "menu")
                for code in (app.KEY_ESC, app.KEY_LEFTCTRL, app.KEY_LEFTALT):
                    a.handle_key(code, UP)
                if close:
                    self.clock.now += 1
                    self.keys(app.KEY_ESC)          # a tap closes the menu
                    a.handle_key(app.KEY_ESC, UP)
                    self.assertEqual(a.screen, "main")
                    self.keys(A)                    # held while the text is typed
                self.typed()
                self.tick()
                if not close:
                    self.assertEqual(self.to_pc(), ["T"] + ctrl_z)
                    continue
                a.handle_key(A, UP)
                self.keys(W)
                a.handle_key(W, UP)
                self.assertEqual(self.to_pc(), ["T"] + ctrl_z + [
                    report(0, keymap.USAGES[A]), bytes(8), report(0, keymap.USAGES[W]), bytes(8)])

    def test_an_esc_tap_on_the_voice_page_rolled_into_a_modifier(self):
        # Esc tapped on the voice dictation page and a modifier pressed
        # before Esc is let go (fast typing): the tap goes back to the main
        # menu, whose release_to_pc counts the modifier (held) as let go on
        # the PC, and it was counted a second time as pressed on the menu.
        # Ctrl held on, the menu closed, then Ctrl+Alt+T: Alt put Ctrl back
        # on the PC, the copy left swallowed Ctrl's release, Ctrl stayed
        # down there, and every later key was a shortcut ("a": Ctrl+A).
        A = 30
        for mod in (app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_LEFTSHIFT):
            with self.subTest(mod=mod):
                a = self.make()
                a.open_menu("voice")
                self.keys(app.KEY_ENTER)
                a.handle_key(app.KEY_ENTER, UP)
                self.assertEqual(a.screen, "voice_menu")
                self.clock.now += 1
                self.keys(app.KEY_ESC)
                self.tilt(((mod, DOWN),), dt=0.03)
                self.assertEqual((a.screen, a.menu_key, a.mods_let_go), ("menu", "voice", [mod]))
        ctrl_alt_t = [report(self.LCTRL), report(self.LCTRL | self.LALT),
                      report(self.LCTRL | self.LALT, keymap.USAGES[self.T]),
                      report(self.LCTRL | self.LALT)]
        for first, left in ((app.KEY_LEFTALT, self.LCTRL), (app.KEY_LEFTCTRL, self.LALT)):
            with self.subTest(first=first):
                a = self.make()
                a.open_menu("voice")
                self.keys(app.KEY_ENTER)
                a.handle_key(app.KEY_ENTER, UP)
                self.clock.now += 1
                self.keys(app.KEY_ESC)
                self.tilt(((app.KEY_LEFTCTRL, DOWN), (app.KEY_ESC, UP)), dt=0.03)
                self.clock.now += 1
                self.keys(app.KEY_ESC)              # Ctrl still held: a tap closes the menu
                a.handle_key(app.KEY_ESC, UP)
                self.assertEqual(a.screen, "main")
                self.clock.now += 1
                self.keys(app.KEY_LEFTALT, self.T)
                a.handle_key(self.T, UP)
                a.handle_key(first, UP)
                a.handle_key(app.KEY_LEFTALT if first == app.KEY_LEFTCTRL else app.KEY_LEFTCTRL,
                             UP)
                self.assertEqual(self.to_pc(), ctrl_alt_t + [report(left), bytes(8)])
                self.assertEqual((a.kb.last, a.mods_let_go), (bytes(8), []))
                self.keys(A)
                a.handle_key(A, UP)
                self.assertEqual(self.to_pc()[-2:], [report(0, keymap.USAGES[A]), bytes(8)])

    def test_a_held_back_alt_read_up_and_down_with_ctrl_let_go(self):
        # Ctrl held since Ctrl+Alt+V started the dictation (let go on the
        # PC), Alt pressed again while words show (it waits behind them),
        # then V: Ctrl+Alt+V ends the dictation, and that Alt is held back
        # (chord_mods) while Ctrl stays let go (mods_let_go). Alt reading up
        # and down (tilted) is the same press, still held back: a key after
        # it gets Ctrl and Alt first, as with no tilt (Ctrl+Alt+C, not "c").
        sent = []
        for tilted in (False, True):
            with self.subTest(tilted=tilted):
                a = self.make()
                self.keys(app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_V)
                a.handle_key(app.KEY_V, UP)
                a.handle_key(app.KEY_LEFTALT, UP)
                self.ready()
                self.clock.now += 1
                self.worker.push({"ev": "partial", "text": "hola"})
                self.tick()
                self.keys(app.KEY_LEFTALT)
                self.clock.now += 0.1
                self.keys(app.KEY_V)
                a.handle_key(app.KEY_V, UP)
                self.assertEqual((a.vstate, a.chord_mods, a.mods_let_go),
                                 ("stopping", [app.KEY_LEFTALT], [app.KEY_LEFTCTRL]))
                if tilted:
                    self.tilt(((app.KEY_LEFTALT, UP), (app.KEY_LEFTALT, DOWN)))
                self.worker.push({"ev": "mic_closed"}, {"ev": "final", "text": "hola"},
                                 {"ev": "idle", "reason": "stop", "rss_mb": 1, "lost_s": 0})
                self.tick()
                self.typed()
                self.tick()
                self.assertEqual(a.mode, "keyboard")
                self.tilt(((self.C, DOWN), (self.C, UP), (app.KEY_LEFTCTRL, UP),
                           (app.KEY_LEFTALT, UP)))
                sent.append(self.to_pc())
                self.assertEqual(sent[-1][-6:], [
                    report(self.LCTRL), report(self.LCTRL | self.LALT),
                    report(self.LCTRL | self.LALT, keymap.USAGES[self.C]),
                    report(self.LCTRL | self.LALT), report(self.LALT), bytes(8)])
        self.assertEqual(sent[0], sent[1])

    def test_alt_let_go_before_a_stop_ends_and_read_down_after_it(self):
        # Ctrl+Alt+M ends a dictation with no words showing: its Ctrl and
        # Alt reached the PC. Alt reads up before the stop ends (its release
        # reaches the PC) and down again once it has ended, Ctrl still held
        # and let go on the PC as the mode changed: that Alt stays let go
        # there too, and a click goes alone. Held back instead, Alt went to
        # the PC with the click (Ctrl in first), and with Ctrl let go first
        # the PC had Alt alone to let go.
        a = self.make()
        self.hotkey()
        self.ready()
        self.clock.now += app.VOICE_BOUNCE
        a.daemon.sent.clear()
        self.keys(app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_M)
        a.handle_key(app.KEY_M, UP)
        self.tilt(((app.KEY_LEFTALT, UP),))
        self.worker.push({"ev": "mic_closed"},
                         {"ev": "idle", "reason": "stop", "rss_mb": 1, "lost_s": 0})
        self.tick()
        self.assertEqual(a.mode, "mouse")
        self.tilt(((app.KEY_LEFTALT, DOWN), (app.KEY_SPACE, DOWN), (app.KEY_SPACE, UP),
                   (app.KEY_LEFTCTRL, UP), (app.KEY_LEFTALT, UP)))
        self.assertEqual(self.to_pc(), [report(self.LCTRL), report(self.LCTRL | self.LALT),
                                        report(self.LCTRL), bytes(8)])
        self.assertEqual(a.daemon.mice(), [ipc.mouse(1), ipc.mouse(0)])

    def steps(self, *steps):
        """(code, value, dt): each dt s after the last."""
        for code, value, dt in steps:
            self.clock.now += dt
            self.a.handle_key(code, value)

    def words_showing(self, text="hola"):
        """Dictating (started with Ctrl+Alt+V, let go), with words showing."""
        a = self.make()
        self.hotkey()
        self.ready()
        self.clock.now += 1
        self.worker.push({"ev": "partial", "text": text})
        self.tick()
        a.daemon.sent.clear()
        return a

    def test_win_added_to_the_hotkeys_ctrl_alt_still_held(self):
        # Ctrl+Alt+M with Ctrl and Alt kept held (let go on the PC), Win a
        # moment later, then M or Esc again: Win went to the PC alone and
        # the next hotkey let it go, a lone Win ([] [G] []), which opens the
        # Start menu. Ctrl goes in first, as for Alt (send_key).
        ctrl, alt, gui = app.KEY_LEFTCTRL, app.KEY_LEFTALT, keymap.MOD_LGUI
        ctrl_win = [report(self.LCTRL), report(self.LCTRL | gui)]
        for key in (app.KEY_M, app.KEY_ESC):
            with self.subTest(key=key):
                a = self.make(settings={"voice": "off"})
                self.steps((ctrl, DOWN, .05), (alt, DOWN, .05), (app.KEY_M, DOWN, .05),
                           (app.KEY_M, UP, .1), (self.LEFT_GUI, DOWN, .5), (key, DOWN, .05),
                           (key, UP, .1), (self.LEFT_GUI, UP, .5), (alt, UP, .5), (ctrl, UP, .5))
                self.assertEqual(self.to_pc(), self.made() + ctrl_win + [bytes(8)])
                self.assertEqual(a.kb.last, bytes(8))
        # Only Ctrl kept held: Win, then Alt, then M.
        a = self.make(settings={"voice": "off"})
        self.steps((ctrl, DOWN, .05), (alt, DOWN, .05), (app.KEY_M, DOWN, .05), (app.KEY_M, UP, .1),
                   (alt, UP, .5), (self.LEFT_GUI, DOWN, .5), (alt, DOWN, .1), (app.KEY_M, DOWN, .05),
                   (app.KEY_M, UP, .1), (self.LEFT_GUI, UP, .5), (alt, UP, .5), (ctrl, UP, .5))
        self.assertEqual(self.to_pc(), self.made() + ctrl_win + [
            report(self.LCTRL | self.LALT | gui), bytes(8)])
        self.assertEqual(a.kb.last, bytes(8))

    def test_alt_back_behind_the_words_and_tilted_before_the_next_hotkey(self):
        # Words showing, Ctrl+Alt+V stops the dictation (its Ctrl and Alt held
        # back) and both are let go; Alt goes down again at once (still held
        # back) and Ctrl a moment later (a new press: Alt goes in first, both
        # behind the words). Alt then reads up and down (tilted): its release
        # waits behind the words and its press is held back again. Then M,
        # Ctrl+Alt+M: Ctrl's press left the queue but Alt's press and release
        # stayed, and after the text the PC had Alt pressed and let go alone
        # ([] [A] []), which opens the menu bar of the app in front on Windows.
        ctrl, alt = app.KEY_LEFTCTRL, app.KEY_LEFTALT
        for tilted in (False, True):
            with self.subTest(tilted=tilted):
                a = self.words_showing("hola que tal")
                self.steps((ctrl, DOWN, .05), (alt, DOWN, .05), (app.KEY_V, DOWN, .05),
                           (app.KEY_V, UP, .1))
                self.assertEqual((a.vstate, a.chord_mods), ("stopping", [ctrl, alt]))
                self.steps((ctrl, UP, .1), (alt, UP, 0), (alt, DOWN, .1), (ctrl, DOWN, .4))
                self.assertEqual(a.chord_on_pc, [alt])
                if tilted:
                    self.steps((alt, UP, .05), (alt, DOWN, .05))
                    self.assertEqual(a.chord_mods, [alt])
                self.steps((app.KEY_M, DOWN, .1), (app.KEY_M, UP, .1), (ctrl, UP, .1),
                           (alt, UP, .1))
                self.assertFalse([i for i in a.vqueue if i[0] == "key" and i[2] == 1])
                self.worker.push({"ev": "mic_closed"}, {"ev": "final", "text": "hola que tal"},
                                 {"ev": "idle", "reason": "stop", "rss_mb": 1, "lost_s": 0})
                self.tick(0.1)
                self.typed()
                self.tick(0.1)
                self.tick(0.5)
                self.assertEqual(a.mode, "mouse")
                self.assertEqual(self.to_pc(), ["T"])
                self.assertEqual((a.kb.last, a.vqueue), (bytes(8), []))

    def test_alt_shortcut_behind_the_words_then_a_stop_with_ctrl_held_back(self):
        # Alt+Tab (or Alt+X, Alt still held) waits behind the words; Ctrl and
        # V then stop the dictation, and that Ctrl, the hotkey's, is held back
        # (chord_mods). Replayed after the text, Alt pulled that Ctrl in
        # first (send_key) while it stayed held back: Alt+Tab reached the PC
        # as Ctrl+Alt+Tab, Ctrl's release was dropped, and Ctrl stayed down
        # there, so "a" and "t" typed next were Ctrl+A and Ctrl+T.
        ctrl, alt, X, A = app.KEY_LEFTCTRL, app.KEY_LEFTALT, 45, 30
        lalt = report(self.LALT)
        # Alt+Tab, all let go; the flush's final comes and its text is on its
        # way as Alt, Ctrl and V (stop) go down, held until it is typed.
        a = self.words_showing()
        self.steps((alt, DOWN, .5), (self.TAB, DOWN, .1), (self.TAB, UP, .05), (alt, UP, .05))
        self.worker.push({"ev": "final", "text": "hola", "flush": True})
        self.tick()
        self.assertTrue(a.typer.busy)
        self.steps((alt, DOWN, .1), (ctrl, DOWN, .05), (app.KEY_V, DOWN, .05),
                   (app.KEY_V, UP, .1))
        self.assertEqual(a.chord_mods, [alt, ctrl])
        self.worker.push({"ev": "mic_closed"},
                         {"ev": "idle", "reason": "stop", "rss_mb": 1, "lost_s": 0})
        self.tick(0.1)
        self.typed()
        self.tick(0.1)
        self.assertEqual(a.mode, "keyboard")
        self.assertEqual(self.to_pc(), ["T", lalt, report(self.LALT, keymap.USAGES[self.TAB]),
                                        lalt, bytes(8)])
        self.steps((ctrl, UP, .4), (alt, UP, .1))
        self.tick(1)
        self.assertEqual(a.kb.last, bytes(8))
        a.daemon.sent.clear()
        self.steps((A, DOWN, 1), (A, UP, .1))
        self.assertEqual(self.to_pc(), [report(0, keymap.USAGES[A]), bytes(8)])
        # Alt+X with Alt kept held, then Ctrl and V (stop).
        a = self.words_showing()
        self.steps((alt, DOWN, .5), (X, DOWN, .1), (X, UP, .1))
        self.worker.push({"ev": "final", "text": "hola", "flush": True})
        self.tick()
        self.steps((ctrl, DOWN, .3), (app.KEY_V, DOWN, .1), (app.KEY_V, UP, .1))
        self.assertEqual((a.chord_mods, a.chord_on_pc), ([ctrl], [alt]))
        self.worker.push({"ev": "mic_closed"},
                         {"ev": "idle", "reason": "stop", "rss_mb": 1, "lost_s": 0})
        self.tick(0.1)
        self.typed()
        self.tick(0.1)
        self.assertEqual(self.to_pc(), ["T", lalt, report(self.LALT, keymap.USAGES[X]), lalt])
        self.steps((ctrl, UP, .5), (alt, UP, .5))
        self.assertEqual(self.to_pc()[-1:], [bytes(8)])
        self.assertEqual(a.kb.last, bytes(8))
        a.daemon.sent.clear()
        self.steps((A, DOWN, 1), (A, UP, .1))
        self.assertEqual(self.to_pc(), [report(0, keymap.USAGES[A]), bytes(8)])


class SymKeyTest(VoiceBase):
    """The Sym key (keymap.SYM_KEYS) is the CardputerZero's own layer switch:
    nothing of it reaches the PC, it shows no "Unmapped key" toast (it did),
    and while dictating it does not finish the words showing: the symbol's
    own key does, as any key."""

    QUESTION = 93                               # Sym+M: "?"

    def test_keyboard_and_mouse_modes(self):
        for mode in ("keyboard", "mouse"):
            for code in keymap.SYM_KEYS:
                with self.subTest(mode=mode, code=code):
                    a = self.make(settings={"voice": "off"})
                    a.mode = mode
                    a.handle_key(code, DOWN)
                    a.handle_key(code, UP)
                    self.assertEqual((a.daemon.sent, a.toast), ([], ""))
                    if mode == "keyboard":
                        self.keys(self.QUESTION)
                        self.assertEqual(a.daemon.keyboards(),
                                         [report(keymap.MOD_LSHIFT, 0x2D)])   # "?" on es

    def test_while_the_words_show(self):
        a = self.make()
        self.hotkey()
        self.ready()
        self.worker.push({"ev": "partial", "text": "qué hora es"})
        self.tick()
        a.daemon.sent.clear()
        self.worker.sent.clear()
        a.handle_key(383, DOWN)
        self.assertEqual((self.worker.sent, a.vqueue, a.toast), ([], [], ""))
        self.keys(self.QUESTION)                # the symbol finishes them first
        self.assertEqual(self.worker.sent, ["flush"])
        self.assertEqual(a.vqueue, [("mark", "flush"), ("key", self.QUESTION, 1)])
        a.handle_key(383, UP)
        self.assertEqual(len(a.vqueue), 2)


class HeldKeyModeChangeTest(VoiceBase):
    """A key held as the mode changes: its press reached the PC as a
    keyboard key, so its release does too, in whatever mode it comes, and
    is never the mouse binding the key has in mouse mode."""

    # Mouse-mode keys (46: C, the pointer's right; Shift: its slow key).
    MOUSE_KEYS = (app.KEY_B, app.KEY_SPACE, app.KEY_ENTER, app.KEY_E, app.KEY_D, app.KEY_R,
                  app.KEY_UP, 46, app.KEY_LEFTSHIFT)
    # What some of them do in mouse mode, pressed there.
    MOUSE_PRESS = {app.KEY_B: ipc.mouse(4), app.KEY_SPACE: ipc.mouse(1),
                   app.KEY_ENTER: ipc.mouse(1), app.KEY_E: ipc.mouse(0, wheel=1),
                   app.KEY_D: ipc.mouse(0, wheel=-1)}

    def dictate_from(self, mode):
        a = self.make()
        a.set_mode(mode)
        self.hotkey()
        self.ready()
        a.daemon.sent.clear()
        return a

    def finish(self):
        """Ctrl+Alt+V, and the dictation ends (nothing left to type)."""
        self.hotkey()
        self.worker.push({"ev": "mic_closed"},
                         {"ev": "idle", "reason": "stop", "rss_mb": 1, "lost_s": 0})
        self.tick()

    def test_a_key_held_as_a_dictation_ends_in_mouse_mode_is_let_go_on_the_pc(self):
        for code in self.MOUSE_KEYS:
            a = self.dictate_from("mouse")
            a.handle_key(code, DOWN)                    # dictating: a keyboard key
            self.assertNotEqual(a.daemon.keyboards()[-1], bytes(8), code)
            self.finish()                               # with the key still held
            self.assertEqual(a.mode, "mouse", code)
            a.handle_key(code, UP)
            self.assertEqual(a.daemon.keyboards()[-1], bytes(8), code)  # not left repeating
            self.assertEqual(a.daemon.mice(), [], code)                 # no click, no wheel
            # Pressed now, after the dictation: the mouse's key again.
            n = len(a.daemon.keyboards())
            a.handle_key(code, DOWN)
            a.handle_key(code, UP)
            self.assertEqual(len(a.daemon.keyboards()), n, code)
            if code in self.MOUSE_PRESS:
                self.assertEqual(a.daemon.mice()[0], self.MOUSE_PRESS[code], code)

    def test_other_mode_changes_with_a_key_held(self):
        # Back in keyboard mode: B stays down on the PC until it is let go.
        a = self.dictate_from("keyboard")
        a.handle_key(app.KEY_B, DOWN)
        self.finish()
        self.assertEqual(a.mode, "keyboard")
        self.assertEqual(a.daemon.keyboards()[-1][2], keymap.USAGES[app.KEY_B])
        a.handle_key(app.KEY_B, UP)
        self.assertEqual(a.daemon.keyboards()[-1], bytes(8))
        # Ctrl+Alt+M from keyboard mode, and from a dictation started there:
        # everything goes up at the switch; the release is no middle click.
        for dictating in (False, True):
            a = self.dictate_from("keyboard") if dictating else self.make()
            a.handle_key(app.KEY_B, DOWN)
            for code in CTRL_ALT + (app.KEY_M,):
                a.handle_key(code, DOWN)
            if dictating:
                self.worker.push({"ev": "mic_closed"},
                                 {"ev": "idle", "reason": "stop", "rss_mb": 1, "lost_s": 0})
                self.tick()
            self.assertEqual(a.mode, "mouse", dictating)
            self.assertEqual(a.daemon.keyboards()[-1], bytes(8), dictating)
            for code in CTRL_ALT + (app.KEY_M, app.KEY_B):
                a.handle_key(code, UP)
            self.assertEqual(a.daemon.keyboards()[-1], bytes(8), dictating)
            self.assertEqual(a.daemon.mice(), [], dictating)
            self.keys(app.KEY_B)
            self.assertEqual(a.daemon.mice(), [ipc.mouse(4)], dictating)

    def test_a_key_waiting_behind_the_text_through_ctrl_alt_m(self):
        # Dictated text still being typed: keys wait behind it
        # (voice_keys_wait). B, pressed then and let go after Ctrl+Alt+M, in
        # mouse mode: its release waits after its press (no middle click),
        # and B does not stay down on the PC while Shift is still held.
        a = self.make()
        chars, _ = keymap.text_strokes("x", "es", keymap.DEFAULT_SYSTEM, False)
        a.voice_type(chars, None)
        self.assertTrue(a.voice_keys_wait())
        a.handle_key(app.KEY_B, DOWN)
        for code in CTRL_ALT + (app.KEY_M,):
            a.handle_key(code, DOWN)
        for code in CTRL_ALT + (app.KEY_M,):
            a.handle_key(code, UP)
        self.assertEqual(a.mode, "mouse")
        a.handle_key(app.KEY_LEFTSHIFT, DOWN)           # the pointer's slow key
        a.handle_key(app.KEY_B, UP)
        self.assertEqual((a.daemon.mice(), a.daemon.keyboards()), ([], []))  # "x" is not cut
        self.typed()
        self.tick()
        self.assertIn(keymap.USAGES[app.KEY_B], [r[2] for r in self.keys_sent()])
        self.assertEqual((a.vqueue, a.daemon.keyboards()[-1]), ([], bytes(8)))
        self.assertEqual(a.daemon.mice(), [])


class VoiceDeadKeyTest(VoiceBase):
    def test_typing_stopped_between_a_dead_key_and_its_vowel(self):
        # 'í' on the Spanish layout: dead acute, all up, 'i', all up. Stopped
        # after the dead key, the PC would put the accent on the next key.
        chars, _ = keymap.text_strokes("Sí", "es")
        vowel = chars[1][2]
        for sent, after in ((3, [vowel, bytes(8)]), (4, [vowel, bytes(8)]), (5, []), (2, []),
                            (1, [])):
            a = self.make()
            self.hotkey()
            self.ready()
            self.worker.push({"ev": "final", "text": "sí"})
            self.tick()
            self.keys(app.KEY_ESC)                     # stop the typing
            self.assertIn({"cmd": ipc.TYPE_STOP}, a.daemon.commands())
            before = len(a.daemon.keyboards())
            self.typed("cancelled", sent=sent)
            self.assertEqual(a.daemon.keyboards()[before:], after, sent)

    def test_not_after_a_lost_link(self):
        a = self.make()
        self.hotkey()
        self.ready()
        self.worker.push({"ev": "final", "text": "sí"})
        self.tick()
        before = len(a.daemon.keyboards())
        self.typed("lost", sent=3)
        self.assertEqual(a.daemon.keyboards()[before:], [])


class DictationDraw(RecordingDraw):
    """The dictation screen as drawn: its texts, and the level meter's bars
    (lit or not)."""

    def __init__(self):
        RecordingDraw.__init__(self)
        self.bars = []

    def ellipse(self, *args, **kw):
        pass

    def rectangle(self, box, fill=None):
        if box[3] == 49 and 248 <= box[0] < 248 + 8 * 8:      # the meter's bars
            self.bars.append(fill != app.ROW)


class VoiceEngineTest(VoiceBase):
    """The speech engine is a setting ('Motor de voz'): Moonshine by default.
    Everything about a model is per engine and language: whether it is
    installed, its download, row and delete screen, its memory need, and the
    worker started for it."""

    def no_fonts(self, a):
        a.f_text = a.f_bold = a.f_small = None      # (FakeDraw measures 6 px a character)

    def test_the_default_is_one_constant(self):
        self.assertEqual(app.VOICE_ENGINE, "moonshine")
        self.assertEqual(app.DEFAULTS["voice_engine"], app.VOICE_ENGINE)
        self.assertEqual(app.CHOICES["voice_engine"], ["moonshine", "vosk"])   # menu order
        for raw, kept in (("vosk", "vosk"), ("moonshine", "moonshine"), ("whisper", "moonshine"),
                          (None, "moonshine"), (1, "moonshine"), ("Vosk", "moonshine")):
            self.assertEqual(app.clean_settings({"voice_engine": raw})["voice_engine"], kept, raw)
        self.assertEqual(make_app({"voice_engine": "vosk"}).voice_engine(), "vosk")
        self.assertEqual(make_app({}).voice_engine(), "moonshine")
        with mock.patch.object(app, "VOICE_ENGINE", "vosk"):
            a = make_app({})
            a.settings["voice_engine"] = "nonsense"     # (never from the file: clean_settings)
            self.assertEqual(a.voice_engine(), "vosk")

    def test_the_row_cycles_and_is_saved(self):
        a = self.make(installed=("es", "vosk:es"))
        a.open_voice_menu()
        a.vmenu_key = "engine"
        values = dict((k, v) for k, _, v in a.voice_menu_items())
        self.assertEqual(values["engine"], "Preciso")
        self.assertEqual(a.voice_menu_footer(FakeDraw(), "engine"),
                         (a.t("v_f_engine_moonshine"), app.MUTED))
        with mock.patch.object(app, "save_settings") as save:
            a.handle_key(app.KEY_RIGHT, DOWN)
        self.assertEqual(a.settings["voice_engine"], "vosk")
        self.assertEqual(save.call_args[0][0]["voice_engine"], "vosk")
        self.assertEqual(dict((k, v) for k, _, v in a.voice_menu_items())["engine"], "Ligero")
        self.assertEqual(a.voice_menu_footer(FakeDraw(), "engine")[0], a.t("v_f_engine_vosk"))
        self.assertEqual(app.clean_settings(save.call_args[0][0])["voice_engine"], "vosk")
        with mock.patch.object(app, "save_settings"):
            a.handle_key(app.KEY_ENTER, DOWN)          # Enter changes it too
            self.assertEqual(a.settings["voice_engine"], "moonshine")
            a.handle_key(app.KEY_LEFT, DOWN)
            self.assertEqual(a.settings["voice_engine"], "vosk")
        self.assertEqual(a.screen, "voice_menu")

    def test_switching_unloads_the_loaded_model(self):
        a = self.make(installed=("es", "vosk:es"))
        self.hotkey()
        self.ready()
        self.hotkey()                                  # finish; the model stays warm
        self.worker.push({"ev": "mic_closed"}, {"ev": "idle", "reason": "stop", "rss_mb": 1,
                                                 "lost_s": 0})
        self.tick()
        first = self.worker
        a.open_voice_menu("engine")
        with mock.patch.object(app, "save_settings"):
            a.handle_key(app.KEY_RIGHT, DOWN)          # Preciso -> Ligero
        self.assertEqual(first.sent[-1], "quit")
        first.push({"ev": "unloaded", "reason": "quit"}, {"ev": "exit", "code": 0})
        self.tick()
        self.assertIsNone(a.worker)
        a.handle_key(app.KEY_ESC, DOWN)
        a.screen = "main"
        self.hotkey()                                  # the next dictation: the other engine
        self.assertEqual(self.spawned[-1], ("es", a.models.path("es", engine="vosk"), "vosk"))
        self.assertEqual(self.worker.engine, "vosk")
        self.assertIsNot(self.worker, first)

    def test_a_hotkey_before_the_old_model_is_gone(self):
        # Never two models at once: one still quitting is killed first.
        a = self.make(installed=("es", "vosk:es"))
        self.hotkey()
        self.ready()
        a.voice_leave_now()
        first = self.worker
        a.open_voice_menu("engine")
        with mock.patch.object(app, "save_settings"):
            a.handle_key(app.KEY_RIGHT, DOWN)
        a.screen = "main"
        self.hotkey()
        self.assertEqual(first.sent[-2:], ["quit", "KILL"])
        self.assertEqual(self.worker.engine, "vosk")

    def test_only_the_chosen_model_is_ever_used(self):
        # However the settings changed, a loaded model of another engine is
        # not dictated with: it goes, and the chosen one loads.
        a = self.make(installed=("es", "vosk:es"))
        self.hotkey()
        self.ready()
        a.voice_leave_now()
        first = self.worker
        a.settings["voice_engine"] = "vosk"            # (not through the menu)
        self.hotkey()
        self.assertEqual(first.sent, ["cancel", "KILL"])
        self.assertEqual((self.worker.engine, a.vstate), ("vosk", "active"))

    def test_the_same_engine_keeps_the_model(self):
        a = self.make()
        self.hotkey()
        self.ready()
        a.voice_leave_now()
        a.open_voice_menu("engine")
        with mock.patch.object(app, "save_settings"):
            a.voice_engine_changed("moonshine")        # (nothing changed)
        self.assertEqual(self.worker.sent, ["cancel"])

    def test_the_worker_is_started_for_the_chosen_engine(self):
        for engine in voicemodels.ENGINES:
            a = self.make(settings={"voice_engine": engine})
            self.hotkey()
            self.assertEqual(self.spawned, [("es", a.models.path("es", engine=engine), engine)])

    def test_the_worker_command_line(self):
        # The app's own command line: the engine, its own library, the
        # installed model's folder.
        procs = []

        def popen(argv, **kw):
            procs.append(WorkerProc(argv, **kw))
            return procs[-1]
        for engine, lib in (("moonshine", "/usr/lib/airkeys-zero/moonshine/libmoonshine.so"),
                            ("vosk", "/usr/lib/airkeys-zero/libvosk.so")):
            a = self.make(settings={"voice_engine": engine})
            a.worker_spawn = lambda lang, model, listen, engine: voice.spawn(
                lang, model, listen, engine, environ={}, clock=self.clock, popen=popen)
            self.hotkey()
            model = os.path.abspath(a.models.path("es", engine=engine))
            self.assertEqual(procs[-1].argv, [voice.WORKER, "--model", model, "--lib", lib,
                                              "--listen", "--idle", "300", "--proto", "1",
                                              "--engine", engine])
            self.assertIsInstance(a.worker, voice.WorkerClient)
            a.voice_close()

    def test_the_trial_file_is_read_at_each_dictation(self):
        # A warm worker started with other trial settings is replaced; with
        # the same ones it is used again. The log says what the file gave.
        a = self.make()
        path = a.voice_tuning_file
        lines = []

        def write(text):
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)

        def stop():
            self.hotkey()
            self.worker.push({"ev": "mic_closed"}, {"ev": "idle", "reason": "stop", "rss_mb": 1,
                                                     "lost_s": 0})
            self.tick()
            self.assertEqual(a.mode, "keyboard")

        with mock.patch.object(app, "log", lambda *args: lines.append(" ".join(map(str, args)))):
            write('{"moonshine_step_s": 2}')
            self.hotkey()
            self.ready()
            self.assertEqual((len(self.workers), self.worker.step), (1, 2.0))
            self.assertIn("voice: trial settings voice-tuning.json: Moonshine pass 2.0 s", lines)
            stop()
            self.hotkey()                                  # same file: the same worker
            self.assertEqual((len(self.workers), self.worker.sent[-1]), (1, "listen"))
            stop()
            write('{"moonshine_step_s": 3}')
            first = self.worker
            self.hotkey()
            self.assertIn("KILL", first.sent)
            self.assertEqual((len(self.workers), self.worker.step), (2, 3.0))
            self.ready()
            stop()
            write('{"moonshine_step_s": 9}')
            self.hotkey()
            self.assertEqual((len(self.workers), self.worker.step), (3, 1.0))
            self.assertIn("voice: trial settings voice-tuning.json: "
                          "moonshine_step_s ignored (outside 1-3 s)", lines)
            self.ready()
            stop()
            # Each of the other trial settings replaces a warm worker too.
            for n, text in enumerate(('{"moonshine_vad_max_s": 10}',
                                      '{"moonshine_vad_max_s": 10, "moonshine_ort_single": true}',
                                      '{"moonshine_ort_single": true}',
                                      '{"moonshine_ort_single": true, "worker_sched": "other"}',
                                      '{"worker_sched": "other", "malloc_arena_2": true}'), 4):
                write(text)
                self.hotkey()
                self.assertEqual(len(self.workers), n, text)
                self.assertEqual(self.worker.tuning, voice.read_tuning(path)[0], text)
                self.ready()
                stop()
            self.hotkey()                                  # unchanged: the same worker
            self.assertEqual(len(self.workers), 8)
        self.assertIn("voice: trial settings voice-tuning.json: scheduling other; "
                      "malloc_arena_2 true", lines)

    def test_vosk_ignores_the_moonshine_trial_settings(self):
        a = self.make(settings={"voice_engine": "vosk"})
        with open(a.voice_tuning_file, "w", encoding="utf-8") as f:
            f.write('{"moonshine_step_s": 2, "moonshine_vad_max_s": 8, "moonshine_ort_single": true,'
                    ' "worker_sched": "other"}')
        lines = []
        with mock.patch.object(app, "log", lambda *args: lines.append(" ".join(map(str, args)))):
            self.hotkey()
        self.assertEqual((len(self.workers), self.worker.step), (1, 1.0))
        self.assertEqual(self.worker.tuning, voice.TUNING_DEFAULT._replace(sched="other"))
        said = [x for x in lines if "voice-tuning" in x]
        self.assertEqual(said, ["voice: trial settings voice-tuning.json: scheduling other"])

    def test_a_trial_pass_reaches_the_worker(self):
        # voice-tuning.json, for trials on the device only: a longer
        # Moonshine pass on the worker's command line and in its lag rules;
        # never for Vosk, nothing without the file or with a bad value.
        procs = []

        def popen(argv, **kw):
            procs.append(WorkerProc(argv, **kw))
            return procs[-1]
        for engine, text, tail, step in (
                ("moonshine", '{"moonshine_step_s": 2}', ["--step", "2.0"], 2.0),
                ("vosk", '{"moonshine_step_s": 2}', ["--engine", "vosk"], 1.0),
                ("moonshine", None, ["--engine", "moonshine"], 1.0),
                ("moonshine", '{"moonshine_step_s": 9}', ["--engine", "moonshine"], 1.0),
                ("moonshine", '{"moonshine_vad_max_s": 10}', ["--vad-max", "10"], 1.0),
                ("moonshine", '{"moonshine_ort_single": true}', ["moonshine", "--ort-single"],
                 1.0),
                ("vosk", '{"worker_sched": "other"}', ["--sched", "other"], 1.0)):
            a = self.make(settings={"voice_engine": engine})
            self.assertEqual(os.path.basename(a.voice_tuning_file), "voice-tuning.json")
            self.assertNotEqual(a.voice_tuning_file, app.VOICE_TUNING_FILE)   # the test's own
            if text is not None:
                with open(a.voice_tuning_file, "w", encoding="utf-8") as f:
                    f.write(text)
            a.worker_spawn = lambda lang, model, listen, engine, **kw: voice.spawn(
                lang, model, listen, engine, environ={}, clock=self.clock, popen=popen, **kw)
            self.hotkey()
            self.assertEqual(procs[-1].argv[-2:], tail, (engine, text))
            self.assertEqual(a.worker.step, step, (engine, text))
            self.assertNotIn("MALLOC_ARENA_MAX", procs[-1].kw["env"], (engine, text))
            a.voice_close()
        # malloc_arena_2: in the worker's environment, for both engines.
        for engine in voicemodels.ENGINES:
            a = self.make(settings={"voice_engine": engine})
            with open(a.voice_tuning_file, "w", encoding="utf-8") as f:
                f.write('{"malloc_arena_2": true}')
            a.worker_spawn = lambda lang, model, listen, engine, **kw: voice.spawn(
                lang, model, listen, engine, environ={}, clock=self.clock, popen=popen, **kw)
            self.hotkey()
            self.assertEqual(procs[-1].kw["env"]["MALLOC_ARENA_MAX"], "2", engine)
            self.assertEqual(procs[-1].argv[-1], engine)
            a.voice_close()

    def test_a_worker_of_another_engine_is_a_version_error(self):
        a = self.make()
        procs = []

        def popen(argv, **kw):
            procs.append(WorkerProc(argv, **kw))
            return procs[-1]

        def spawn(lang, model, listen, engine):
            return voice.WorkerClient(lang, model, listen, engine, popen=popen, clock=self.clock,
                                      read=lambda fd: procs[-1].read(fd), environ={})
        a.worker_spawn = spawn
        self.hotkey()
        procs[-1].push({"ev": "hello", "proto": 1, "version": __version__, "engine": "vosk"},
                       {"ev": "listening", "recorder": "pw-record"})
        with mock.patch.object(voice, "log"):
            self.tick()
            self.tick()
        self.assertTrue(procs[-1].signals)             # killed
        self.assertTrue(a.vversion_bad)
        self.assertEqual((a.mode, a.toast), ("keyboard", a.t("e_v_restart")))

    def test_another_engines_model_is_not_this_ones(self):
        a = self.make(installed=("vosk:es",))
        a.open_menu("voice")                           # (read for the first time here)
        self.assertEqual(a.menu_footer(FakeDraw(), "voice")[0], a.t("v_row_nomodel"))
        self.assertEqual((a.voice_have("es"), a.voice_have("es", "vosk")), (False, True))
        a.screen = "main"
        self.hotkey()
        self.assertEqual((a.screen, a.vlang, a.vengine), ("voice_intro", "es", "moonshine"))
        self.assertEqual(self.workers, [])
        a.open_menu("voice")
        self.assertEqual(a.menu_footer(FakeDraw(), "voice")[0], a.t("v_row_nomodel"))
        a = self.make(settings={"voice_engine": "vosk"}, installed=("vosk:es",))
        a.open_menu("voice")
        self.assertEqual(a.menu_footer(FakeDraw(), "voice")[0], a.t("v_row_hint"))
        a.screen = "main"
        self.hotkey()
        self.assertEqual(self.spawned[-1][2], "vosk")

    def test_model_rows(self):
        a = self.make(installed=("es", "vosk:en"))
        a.open_voice_menu()
        rows = [row for row in a.voice_menu_items() if row[0].startswith("model_")]
        self.assertEqual(rows, [("model_moonshine_es", "Modelo español (Preciso)", "31 MB"),
                                ("model_moonshine_en", "Modelo inglés (Preciso)", "—"),
                                ("model_vosk_en", "Modelo inglés (Ligero)", "68 MB")])
        footer = lambda key: a.voice_menu_footer(FakeDraw(), key)[0]  # noqa: E731
        self.assertEqual(footer("model_moonshine_en"), a.t("v_f_model_get", 39))
        self.assertEqual(footer("model_moonshine_es"), a.t("v_f_model_del", 31))
        self.assertEqual(footer("model_vosk_en"), a.t("v_f_model_del", 68))
        # Light chosen: its rows, and Moonshine's installed one (to delete it).
        a.settings["voice_engine"] = "vosk"
        self.assertEqual([row[0] for row in a.voice_menu_items() if row[0].startswith("model_")],
                         ["model_moonshine_es", "model_vosk_es", "model_vosk_en"])
        self.assertEqual(footer("model_vosk_es"), a.t("v_f_model_get", 40))
        for key in ("model_es", "model_whisper_es", "model_vosk_fr", "engine", "model_vosk_es_x"):
            self.assertIsNone(a.voice_model_key(key), key)

    def test_enter_on_a_row_opens_that_models_screen(self):
        a = self.make(installed=("vosk:es",), settings={"voice_engine": "vosk"})
        a.open_voice_menu()
        for key, screen, engine, lang in (("model_vosk_es", "voice_del", "vosk", "es"),
                                          ("model_vosk_en", "voice_intro", "vosk", "en")):
            a.open_voice_menu(key)
            a.handle_key(app.KEY_ENTER, DOWN)
            self.assertEqual((a.screen, a.vengine, a.vlang), (screen, engine, lang), key)

    def test_deleting_another_engines_model(self):
        a = self.make(installed=("es", "vosk:es"))
        self.hotkey()
        self.ready()
        self.hotkey()
        self.worker.push({"ev": "mic_closed"}, {"ev": "idle", "reason": "stop", "rss_mb": 1,
                                                 "lost_s": 0})
        self.tick()
        a.open_voice_menu("model_vosk_es")
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual((a.screen, a.vlang, a.vengine), ("voice_del", "es", "vosk"))
        title, _, lines, _ = a.voice_screen_texts()
        self.assertEqual(title, a.t("v_del_title", "español (Ligero)"))
        self.assertEqual(lines[0][0], a.t("v_del_1", 58))
        self.clock.now += app.VOICE_SCREEN_PAUSE
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertNotIn("KILL", self.worker.sent)     # the loaded model is Moonshine's
        self.assertFalse(a.models.installed("es", engine="vosk"))
        self.assertTrue(a.models.installed("es", engine="moonshine"))
        self.assertEqual(a.toast, a.t("v_deleted", "español (Ligero)"))
        # Its row is gone: the chosen engine's one for that language is selected.
        self.assertEqual((a.screen, a.vmenu_key), ("voice_menu", "model_moonshine_es"))
        # The loaded model goes with its worker.
        a.handle_key(app.KEY_ENTER, DOWN)
        self.clock.now += app.VOICE_SCREEN_PAUSE
        a.handle_key(app.KEY_ENTER, DOWN)
        self.assertEqual(self.worker.sent[-1], "KILL")
        self.assertFalse(a.models.installed("es", engine="moonshine"))

    def test_download_names_the_engine_size_and_licence(self):
        for engine, other, size, licence in (("moonshine", "vosk", 27, "MIT"),
                                             ("vosk", "moonshine", 40, "Apache-2.0")):
            a = self.make(settings={"voice_engine": engine}, installed=())
            self.no_fonts(a)
            self.hotkey()                              # no model of this engine: its intro
            self.assertEqual((a.screen, a.vlang, a.vengine), ("voice_intro", "es", engine))
            _, _, lines, _ = a.voice_screen_texts()
            texts = [line for line, _ in lines]
            self.assertIn(a.t("v_intro_4", a.model_title("es", engine), size), texts)
            self.assertIn(a.t("v_intro_5", licence), texts)
            self.assertIn(licence, texts[-1])
            self.clock.now += app.VOICE_SCREEN_PAUSE
            a.handle_key(app.KEY_ENTER, DOWN)
            self.assertEqual((a.screen, a.vdl.engine, a.vdl.lang), ("voice_dl", engine, "es"))
            d = RecordingDraw()
            a.render_voice_dl(d)
            self.assertIn(a.t("v_dl_source", licence), d.texts)
            a.vdl.join(5)
            self.tick()
            self.assertTrue(a.models.installed("es", engine=engine))
            self.assertFalse(a.models.installed("es", engine=other))
            a.vdl_err = "bad"                          # (the error screen names it too)
            d = RecordingDraw()
            a.screen = "voice_dl"
            a.render_voice_dl(d)
            self.assertIn(a.t("v_dl_source", licence), d.texts)

    def test_a_download_of_another_model_ends_quietly(self):
        a = self.make(installed=())
        a.voice_download("es", "moonshine")
        job = a.vdl
        job.join(5)
        a.vengine = "vosk"                             # the screen is about another model
        self.tick()
        self.assertEqual(a.screen, "voice_dl")         # (no help screen, no toast for it)
        self.assertIsNone(a.vdl)
        self.assertTrue(a.models.installed("es", engine="moonshine"))

    def test_memory_need_is_the_models(self):
        # 150 MB free: Vosk's Spanish model (125) is fine, Moonshine's (140)
        # works, slowly.
        for engine, tight in (("moonshine", "tight"), ("vosk", None)):
            a = self.make(settings={"voice_engine": engine})
            a.guard = lambda: dict(voice.test_snapshot([]), avail=150.0)
            self.hotkey()
            self.assertEqual((a.vstate, a.vtight), ("active", tight), engine)
        # 60 MB: refused for both, each saying its own need.
        for engine, need in (("moonshine", 140), ("vosk", 125)):
            a = self.make(settings={"voice_engine": engine}, mem="refuse")
            self.hotkey()
            self.assertEqual(a.screen, "voice_nomem")
            _, _, lines, _ = a.voice_screen_texts()
            self.assertEqual(lines[0][0], a.t("v_none_1", 60, need))
        # The ask screen too.
        a = self.make(settings={"voice_engine": "moonshine", "voice_mem": "ask"}, mem="tight",
                      view="available")
        self.hotkey()
        self.assertEqual(a.screen, "voice_ask")
        _, _, lines, _ = a.voice_screen_texts()
        self.assertEqual(lines[0][0], a.t("v_ask_1", 120, 140))

    def test_low_memory_names_the_engine_that_would_load(self):
        # 96 MB free with an HDMI screen: Accurate's Spanish model (140) is
        # refused, Light's (125) would load. The screen says so (it never
        # switches by itself); where both are refused, it says nothing.
        for view, mem in (("hdmi", "auto"), ("remote", "auto"), ("available", "never"),
                          ("missing", "auto")):
            a = self.make(settings={"voice_mem": mem}, view=view)
            a.guard = lambda: dict(voice.test_snapshot([]), avail=96.0)
            self.hotkey()
            self.assertEqual((a.screen, a.valt), ("voice_nomem", "vosk"), view)
            _, _, lines, _ = a.voice_screen_texts()
            self.assertEqual(lines[-1], (a.t("v_none_alt", "Ligero"), app.YELLOW), view)
            self.assertEqual(len(lines), 4)
        a = self.make(view="hdmi")
        a.guard = lambda: dict(voice.test_snapshot([]), avail=80.0)
        self.hotkey()
        self.assertEqual((a.screen, a.valt), ("voice_nomem", None))
        _, _, lines, _ = a.voice_screen_texts()
        self.assertEqual(len(lines), 3)
        self.assertNotIn(a.t("v_none_alt", "Ligero"), [line for line, _ in lines])
        # From the catalog, not a fixed answer: Light refused, Accurate fits.
        a = self.make(settings={"voice_engine": "vosk"}, view="hdmi")
        with mock.patch.dict(voicemodels.model("es", engine="moonshine"), need_mb=100):
            a.guard = lambda: dict(voice.test_snapshot([]), avail=80.0)
            self.hotkey()
            self.assertEqual(a.valt, "moonshine")
            self.assertEqual(a.voice_screen_texts()[2][-1][0], a.t("v_none_alt", "Preciso"))
        # Also after a pause that did not free enough.
        a = self.make(settings={"voice_mem": "auto"}, view="available", hints=(app.PAUSE_CHOICE,))
        a.guard = lambda: dict(voice.test_snapshot([]), avail=60.0)
        self.hotkey()
        self.assertEqual(a.vstate, "pausing")
        a.desk.events.append("paused")
        self.tick()
        a.guard = lambda: dict(voice.test_snapshot([]), avail=96.0)
        self.tick(app.DESK_SETTLE)
        self.assertEqual((a.screen, a.vnomem, a.valt), ("voice_nomem", "paused", "vosk"))

    def test_the_recheck_uses_the_loaded_models_need(self):
        # The desktop came back by itself: 25 MB free with the model's
        # 120 MB held is 100 MB once the desktop is back, too little for
        # Moonshine's Spanish model, enough (slowly) for Vosk's. (Above
        # AVAIL_STOP: the dictation finishes, then the model goes.)
        for engine, stopped in (("moonshine", True), ("vosk", False)):
            a = self.make(settings={"voice_engine": engine})
            self.hotkey()
            self.ready()
            a.guard = lambda: dict(voice.test_snapshot([]), avail=25.0)
            a.voice_recheck()
            self.assertEqual(self.worker.sent, ["stop"] if stopped else [], engine)
            self.worker.push({"ev": "mic_closed"},
                             {"ev": "idle", "reason": "stop", "rss_mb": 120, "lost_s": 0})
            self.tick()
            self.assertEqual(self.worker.sent, ["stop", "quit"] if stopped else [], engine)


class VoiceExtraPauseTest(VoiceBase):
    """'Pausar también otras apps': on by default, but chosen once before
    the first pause (the pause choice: its own screen, or the ask screen
    with Ask); on, the desktop pause is "pause extra" (the helper also stops
    the other packages' services it knows, and restores what it stopped)."""

    NAMES = ("RaspyJack", "Desk Mode", "caddy", "lldpd")

    def test_no_app_named(self):
        # The screens say "other apps' services" and point to the README's
        # list (the README and TROUBLESHOOTING name them): no app's name in
        # any on-screen text, in either language.
        for lang, table in i18n.TEXTS.items():
            for key, text in table.items():
                for name in self.NAMES + ("raspyjack", "cz-desk-mode"):
                    self.assertNotIn(name.lower(), str(text).lower(), (lang, key))
        for lang in i18n.TEXTS:
            table = i18n.TEXTS[lang]
            for key in ("v_f_extra", "v_ask_5c", "v_choice_5"):
                self.assertIn("README", table[key], (lang, key))

    def test_the_setting(self):
        self.assertEqual(app.DEFAULTS["voice_extra"], "on")
        for raw, kept in (("on", "on"), ("off", "off"), ("yes", "on"), (True, "on")):
            self.assertEqual(app.clean_settings({"voice_extra": raw})["voice_extra"], kept, raw)
        a = self.make(settings={"voice_mem": "auto", "voice_extra": "off"})
        a.open_voice_menu("extra")
        values = dict((k, v) for k, _, v in a.voice_menu_items())
        self.assertEqual(values["extra"], a.t("off"))
        footer = a.voice_menu_footer(FakeDraw(), "extra")[0]
        self.assertEqual(footer, a.t("v_f_extra"))
        self.assertIn("README", footer)         # where the list is (test_no_app_named)
        with mock.patch.object(app, "save_settings") as save:
            a.handle_key(app.KEY_RIGHT, DOWN)
        self.assertEqual(save.call_args[0][0]["voice_extra"], "on")
        self.assertEqual(dict((k, v) for k, _, v in a.voice_menu_items())["extra"], a.t("on"))
        # (The units it pauses are the helper's; the README names them.)
        self.assertEqual(desktop.EXTRA_UNITS, ("raspyjack-webui.service",
                                               "raspyjack-device.service", "caddy.service",
                                               "cz-desk-mode.service", "lldpd.service"))

    def test_off_pauses_only_the_desktop(self):
        a = self.make(settings={"voice_mem": "auto"}, view="available", hints=(app.PAUSE_CHOICE,))
        self.hotkey()
        self.assertEqual(a.desk.calls, [("start", None)])
        a.desk.events.append("paused")
        self.tick()
        self.assertEqual(a.toast, a.t("v_desk_paused"))
        self.tick(app.DESK_SETTLE)
        self.assertEqual(a.voice_info(self.clock.now)[0], a.t("v_i_desk"))

    def test_on_pauses_the_other_apps_too(self):
        a = self.make(settings={"voice_mem": "auto", "voice_extra": "on"}, view="available",
                      hints=(app.PAUSE_CHOICE,))
        self.hotkey()
        self.assertEqual(a.desk.calls, [("start", None, "extra")])
        a.desk.events.append("paused")
        self.tick()
        self.assertEqual(a.toast, a.t("v_desk_paused_x"))
        self.tick(app.DESK_SETTLE)
        self.assertEqual(a.vstate, "active")
        self.assertEqual(a.voice_info(self.clock.now)[0], a.t("v_i_desk_x"))
        # The model unloads: all stays paused. "Pause desktop" to Never:
        # everything comes back, and the notice says so.
        self.hotkey()
        self.worker.push({"ev": "idle", "reason": "stop", "rss_mb": 1, "lost_s": 0},
                         {"ev": "unloaded", "reason": "idle"}, {"ev": "exit", "code": 0})
        self.tick()
        self.tick()
        self.assertEqual(a.desk.state, "paused")
        a.settings["voice_mem"] = "ask"
        with mock.patch.object(app, "save_settings"):
            a.voice_menu_cycle("mem", 1)
        self.tick()
        self.assertEqual(a.desk.calls[-1], "end")
        self.assertTrue(a.has_notice("v_desk_back"))
        self.assertIn("v_desk_back_x", [n[1] for n in a.notices]
                      + ([a.notice[0][1]] if a.notice else []))

    def test_the_password_retry_keeps_it(self):
        desk = FakeDesk(start_result=False, result="password")
        a = self.make(settings={"voice_mem": "auto", "voice_extra": "on"}, view="available",
                      hints=(app.PAUSE_CHOICE,), desk=desk)
        self.hotkey()
        self.assertEqual(a.screen, "voice_pw")
        desk.start_result = True
        for code in (30, 31, app.KEY_ENTER):              # "as", Enter
            a.handle_key(code, DOWN)
        self.assertEqual(desk.calls, [("start", None, "extra"), ("start", "as", "extra")])

    def test_the_footer_says_it_needs_the_desktop_pause(self):
        # With Pause desktop on Never nothing pauses, so the row says so.
        a = self.make(settings={"voice_mem": "never", "voice_extra": "on"})
        a.open_voice_menu("extra")
        self.assertEqual(a.voice_menu_footer(FakeDraw(), "extra"),
                         (a.t("v_f_extra_never"), app.MUTED))
        for mem in ("auto", "ask"):
            a.settings["voice_mem"] = mem
            self.assertEqual(a.voice_menu_footer(FakeDraw(), "extra")[0], a.t("v_f_extra"), mem)

    def test_other_apps_named_only_when_some_were_stopped(self):
        # None of them installed or running: the helper stops only LightDM,
        # and the texts say only that.
        a = self.make(settings={"voice_mem": "auto", "voice_extra": "on"}, view="available",
                      hints=(app.PAUSE_CHOICE,), desk=FakeDesk(extra_running=False))
        self.hotkey()
        self.assertEqual(a.desk.calls, [("start", None, "extra")])
        a.desk.events.append("paused")
        self.tick()
        self.assertEqual(a.toast, a.t("v_desk_paused"))
        self.tick(app.DESK_SETTLE)
        self.assertEqual(a.voice_info(self.clock.now)[0], a.t("v_i_desk"))
        self.hotkey()
        self.worker.push({"ev": "idle", "reason": "stop", "rss_mb": 1, "lost_s": 0},
                         {"ev": "unloaded", "reason": "idle"}, {"ev": "exit", "code": 0})
        self.tick()
        a.settings["voice_mem"] = "ask"
        with mock.patch.object(app, "save_settings"):
            a.voice_menu_cycle("mem", 1)                  # Never: it all comes back
        self.tick()
        keys = [n[1] for n in a.notices] + ([a.notice[0][1]] if a.notice else [])
        self.assertIn("v_desk_back", keys)
        self.assertNotIn("v_desk_back_x", keys)

    def test_nothing_pauses_without_the_desktop_pause(self):
        # The other apps only ever pause with the desktop: never with
        # "Never", never with HDMI or VNC/RDP in use.
        for settings, view in (({"voice_mem": "never"}, "available"),
                               ({"voice_mem": "auto"}, "hdmi"),
                               ({"voice_mem": "auto"}, "remote"),
                               ({"voice_mem": "auto"}, "missing")):
            settings = dict(settings, voice_extra="on")
            a = self.make(settings=settings, view=view, hints=(app.PAUSE_CHOICE,))
            self.hotkey()
            self.assertEqual(a.desk.calls, [], (settings, view))
            self.assertEqual(a.vstate, "active", (settings, view))

    def choose(self, code):
        """The pause choice's key, once it has been up long enough; the
        settings it saves."""
        self.clock.now += app.VOICE_SCREEN_PAUSE
        with mock.patch.object(app, "save_settings") as save:
            self.a.handle_key(code, DOWN)
        return [call[0][0]["voice_extra"] for call in save.call_args_list]

    def test_the_choice_says_so_and_enter_pauses_them_too(self):
        # Always, the first pause: its own screen, whatever the setting
        # was (on by default).
        for extra in ("on", "off"):
            a = self.make(settings={"voice_mem": "auto", "voice_extra": extra}, view="available")
            self.hotkey()
            self.assertEqual((a.screen, a.desk.calls), ("voice_choice", []), extra)
            title, _, lines, hint = a.voice_screen_texts()
            self.assertEqual((title, hint), (a.t("v_choice_title"), a.t("v_choice_hint")))
            self.assertEqual([line for line, _ in lines], [a.t("v_choice_%d" % i)
                                                          for i in range(1, 6)])
            # "Other apps' services", with where the list is (no names).
            self.assertIn("README", " ".join(line for line, _ in lines), extra)
            self.assertEqual(self.choose(app.KEY_ENTER), ["on"], extra)
            self.assertIn(app.PAUSE_CHOICE, a.hints_shown)
            self.assertEqual((a.settings["voice_extra"], a.screen, a.vstate),
                             ("on", "main", "pausing"), extra)
            self.assertEqual(a.desk.calls, [("start", None, "extra")], extra)

    def test_esc_on_the_choice_records_nothing(self):
        a = self.make(settings={"voice_mem": "auto", "voice_extra": "on"}, view="available")
        self.hotkey()
        self.assertEqual(a.screen, "voice_choice")
        with mock.patch.object(app, "save_settings") as save:
            a.handle_key(app.KEY_ESC, DOWN)
        save.assert_not_called()
        self.assertNotIn(app.PAUSE_CHOICE, a.hints_shown)
        self.assertEqual((a.screen, a.mode, a.desk.calls), ("main", "keyboard", []))
        self.assertEqual(self.workers, [])
        self.hotkey()                                      # asked again
        self.assertEqual(a.screen, "voice_choice")

    def test_asked_once_also_where_the_old_info_was_seen(self):
        # A 0.3.0 test build saw only the info ("desk_info") and saved
        # "Also pause other apps" Off: the choice comes once there too.
        a = self.make(settings={"voice_mem": "auto", "voice_extra": "off"}, view="available",
                      hints=("desk_info",))
        self.hotkey()
        self.assertEqual(a.screen, "voice_choice")
        self.assertEqual(self.choose(app.KEY_D), ["off"])
        self.assertEqual(a.desk.calls, [("start", None)])
        a.desk.events.append("paused")
        self.tick()
        self.tick(app.DESK_SETTLE)
        self.ready()
        self.hotkey()
        self.worker.push({"ev": "mic_closed"}, {"ev": "idle", "reason": "stop", "rss_mb": 1,
                                                 "lost_s": 0})
        self.tick()
        self.hotkey()                                      # never asked again
        self.assertEqual((a.screen, a.vstate), ("main", "active"))
        # Nor in another run of AirKeys (the hint is kept in hints.json).
        b = make_app({"voice": "es"}, hints_file=a.hints_file)
        self.assertIn(app.PAUSE_CHOICE, b.hints_shown)

    def test_no_choice_where_no_pause_starts(self):
        # Never, an HDMI display, a VNC/RDP viewer, no desktop: no pause,
        # so no choice either (it waits for a pause that really starts).
        for settings, view in (({"voice_mem": "never"}, "available"),
                               ({"voice_mem": "auto"}, "hdmi"),
                               ({"voice_mem": "auto"}, "remote"),
                               ({"voice_mem": "auto"}, "missing"),
                               ({"voice_mem": "ask"}, "available")):    # memory enough: no ask
            a = self.make(settings=dict(settings, voice_extra="on"), view=view)
            self.hotkey()
            self.assertEqual((a.screen, a.vstate, a.desk.calls), ("main", "active", []),
                             (settings, view))
            self.assertNotIn(app.PAUSE_CHOICE, a.hints_shown)

    def test_a_pause_that_cannot_start_keeps_the_choice(self):
        desk = FakeDesk(start_result=False, result="error")
        a = self.make(settings={"voice_mem": "auto"}, view="available", desk=desk)
        self.hotkey()
        with mock.patch.object(app, "log"):
            self.assertEqual(self.choose(app.KEY_ENTER), ["on"])
        self.assertEqual(desk.calls, [("start", None, "extra")])
        self.assertEqual((a.mode, a.toast), ("keyboard", a.t("e_v_desk")))
        self.assertIn(app.PAUSE_CHOICE, a.hints_shown)     # not asked again
        self.hotkey()
        self.assertNotEqual(a.screen, "voice_choice")

    def test_a_repause_for_a_loaded_model_asks_first(self):
        # A model loaded without the pause (the desktop was not back yet),
        # the next dictation pauses for it: the choice first, then the
        # pause, with the same model.
        a = self.make(settings={"voice_mem": "auto"}, view="missing")
        self.hotkey()
        self.ready()
        self.hotkey()
        self.worker.push({"ev": "mic_closed"}, {"ev": "idle", "reason": "stop", "rss_mb": 1,
                                                 "lost_s": 0})
        self.tick()
        a.vrepause = True
        a.desk_view = lambda: "available"
        self.hotkey()
        self.assertEqual(a.screen, "voice_choice")
        self.assertEqual(self.choose(app.KEY_ENTER), ["on"])
        self.assertEqual((a.vstate, a.desk.calls), ("pausing", [("start", None, "extra")]))
        self.assertEqual(len(self.workers), 1)
        self.assertNotIn("KILL", self.worker.sent)

    def test_the_ask_screen_is_the_choice_the_first_time(self):
        # Ask, memory short: one screen, never two. Enter pauses the other
        # apps too, D the desktop alone; Esc records nothing.
        for code, extra, call in ((app.KEY_ENTER, "on", ("start", None, "extra")),
                                  (app.KEY_D, "off", ("start", None))):
            a = self.make(settings={"voice_mem": "ask", "voice_extra": "on"}, view="available",
                          mem="tight")
            self.hotkey()
            self.assertEqual(a.screen, "voice_ask")
            _, _, lines, hint = a.voice_screen_texts()
            self.assertEqual([line for line, _ in lines][-2:], [a.t("v_ask_4c"), a.t("v_ask_5c")])
            self.assertEqual(hint, a.t("v_ask_hint_ct"))
            # Too soon: a key meant for the PC, a "d" typed on after
            # Ctrl+Alt+V. Nothing saved, nothing paused.
            with mock.patch.object(app, "save_settings") as save:
                a.handle_key(code, DOWN)
            save.assert_not_called()
            self.assertEqual((a.screen, a.desk.calls), ("voice_ask", []), code)
            self.assertNotIn(app.PAUSE_CHOICE, a.hints_shown)
            self.assertEqual(self.choose(code), [extra])
            self.assertEqual((a.screen, a.vstate, a.desk.calls), ("main", "pausing", [call]))
            self.assertIn(app.PAUSE_CHOICE, a.hints_shown)
        a = self.make(settings={"voice_mem": "ask"}, view="available", mem="refuse")
        self.hotkey()
        self.assertEqual(a.voice_screen_texts()[3], a.t("v_ask_hint_cr"))
        for mem, after in (("refuse", ("main", "keyboard", [])),
                           ("tight", ("main", "voice", []))):    # goes on without the pause
            a = self.make(settings={"voice_mem": "ask"}, view="available", mem=mem)
            self.hotkey()
            with mock.patch.object(app, "save_settings") as save:
                a.handle_key(app.KEY_ESC, DOWN)
            save.assert_not_called()
            self.assertNotIn(app.PAUSE_CHOICE, a.hints_shown)
            self.assertEqual((a.screen, a.mode, a.desk.calls), after, mem)

    def test_the_ask_screen_says_so_only_when_on(self):
        for extra in ("off", "on"):
            a = self.make(settings={"voice_mem": "ask", "voice_extra": extra}, view="available",
                          mem="tight", hints=(app.PAUSE_CHOICE,))
            self.hotkey()
            self.assertEqual(a.screen, "voice_ask")
            _, _, lines, hint = a.voice_screen_texts()
            said = [line for line, _ in lines][3:]
            self.assertEqual(said, [a.t("v_ask_4x"), a.t("v_ask_5x")] if extra == "on"
                             else [a.t("v_ask_4")], extra)
            self.assertEqual(hint, a.t("v_ask_hint_t"))


class VoiceJournalTest(VoiceBase):
    """What the app's log says about memory and the model, so that a slow
    start or a refusal can be explained from the journal: numbers and fixed
    words only, never text from the worker."""

    def logged(self, fn):
        lines = []
        with mock.patch.object(app, "log", lambda *args: lines.append(" ".join(map(str, args)))):
            fn()
        return [line for line in lines if line.startswith("voice:")]

    def test_the_guards_numbers_at_each_start_and_a_refusal(self):
        a = self.make(mem="refuse")
        lines = self.logged(self.hotkey)
        self.assertEqual(a.screen, "voice_nomem")
        self.assertEqual(lines, ["voice: memory guard: 60 MB available, zram 300 MB free, "
                                 "disk swap 0 MB, pressure 0.0, need 140 MB (missing): refuse",
                                 "voice: not loaded, short of memory (g)"])
        a = self.make(settings={"voice_mem": "ask"}, view="available", mem="tight")
        a.guard = lambda: dict(voice.test_snapshot(["mem:tight"]), psi_full=None,
                               has_zram=False, zram_free=0.0)
        lines = self.logged(self.hotkey)
        self.assertEqual(lines, ["voice: memory guard: 120 MB available, zram 0 MB free (none), "
                                 "disk swap 0 MB, pressure -, need 140 MB (available): refuse, "
                                 "pausing helps"])
        # After a pause that did not free enough, as read then.
        a = self.make(settings={"voice_mem": "auto"}, view="available", hints=(app.PAUSE_CHOICE,),
                      mem="refuse")
        self.hotkey()
        a.desk.events.append("paused")
        self.tick()
        lines = self.logged(lambda: self.tick(app.DESK_SETTLE))
        self.assertEqual(lines, ["voice: memory guard: 60 MB available, zram 300 MB free, "
                                 "disk swap 0 MB, pressure 0.0, need 140 MB (paused): refuse",
                                 "voice: not loaded, short of memory (paused)"])
        a = self.make()
        a.guard = lambda: None
        self.assertEqual(self.logged(self.hotkey),
                         ["voice: memory guard: nothing to read, need 140 MB: ok"])

    def test_the_models_numbers_when_ready_and_after_each_dictation(self):
        a = self.make()
        self.hotkey()
        lines = self.logged(lambda: self.ready(backlog=4.25))
        self.assertEqual(lines, ["voice: model ready: load 5.0 s, rss 120.0 MB, peak 125.0 MB, "
                                 "backlog 4.2 s, lost 0.0 s; at load start 200.0 MB available, "
                                 "zram 300.0 MB free"])
        self.hotkey()
        self.worker.push({"ev": "mic_closed"},
                         {"ev": "idle", "reason": "stop", "rss_mb": 131.5, "hwm_mb": 140.25,
                          "lost_s": 0.5})
        self.assertEqual(self.logged(self.tick),
                         ["voice: dictation over (stop): rss 131.5 MB, peak 140.2 MB, lost 0.5 s"])
        # Anything but a number (or a known reason) is never written out.
        self.hotkey()
        self.worker.push({"ev": "idle", "reason": "frase secreta", "rss_mb": "frase secreta",
                          "hwm_mb": True, "lost_s": None})
        self.assertEqual(self.logged(self.tick),
                         ["voice: dictation over (?): rss ? MB, peak ? MB, lost ? s"])
        # No MemAvailable to read when it started: question marks, and the
        # model is used as ever.
        a = self.make()
        a.guard = lambda: None
        self.logged(self.hotkey)
        lines = self.logged(self.ready)
        self.assertEqual(lines, ["voice: model ready: load 5.0 s, rss 120.0 MB, peak 125.0 MB, "
                                 "backlog 0.0 s, lost 0.0 s; at load start ? MB available, "
                                 "zram ? MB free"])
        self.assertEqual((a.mode, a.vstate), ("voice", "active"))
        self.assertTrue(self.worker.loaded)
        self.assertEqual([app.num(v) for v in (3, 2.25, float("nan"), "7", True, None, [1])],
                         ["3.0", "2.2", "?", "?", "?", "?", "?"])

    def test_the_pause_choice_is_logged(self):
        a = self.make(settings={"voice_mem": "auto"}, view="available")
        self.hotkey()
        self.clock.now += app.VOICE_SCREEN_PAUSE
        with mock.patch.object(app, "save_settings"):
            lines = self.logged(lambda: a.handle_key(app.KEY_D, DOWN))
        self.assertIn("voice: pause choice: desktop only", lines)


class VoiceShownTextTest(VoiceBase):
    """What the dictation screen shows of what is heard: brand names put
    right (a name heard as a swear word is never on screen), and the level
    meter as the worker measured it (after its gain)."""

    def draw(self):
        a = self.a
        a.f_text = a.f_bold = a.f_small = None
        d = DictationDraw()
        a.render_dictation(d)
        return d

    def test_a_partial_never_shows_the_swear_word(self):
        a = self.make()
        self.hotkey()
        self.ready()
        words = "me encanta mi car putas nuevo".split()
        for n in range(1, len(words) + 1):
            self.worker.push({"ev": "partial", "text": " ".join(words[:n])})
            self.tick()
            shown = " ".join(self.draw().texts)
            self.assertNotIn("puta", shown.lower(), n)
        self.assertIn("Cardputer", shown)
        # (Kept as heard: whether words are showing decides where keys go.)
        self.assertEqual(a.vpartial, "me encanta mi car putas nuevo")
        self.keys(30)
        self.assertEqual(self.worker.sent, ["flush"])

    def test_a_phrase_the_pc_never_got_is_shown_right(self):
        a = self.make()
        self.hotkey()
        self.ready()
        self.worker.push({"ev": "final", "text": "hola"})
        self.tick()
        self.keys(app.KEY_ENTER)
        self.worker.push({"ev": "final", "text": "car putas"})     # held behind the Enter
        self.tick()
        self.typed("lost", sent=0)
        self.assertEqual(a.vstate, "paused_pc")
        info = a.voice_info(self.clock.now)[0]
        self.assertEqual(info, a.t("v_i_untyped", "Hola Cardputer"))
        # Typed again as the name too.
        a.handle_key(app.KEY_ENTER, UP)
        self.keys(app.KEY_ENTER)
        feed_status(a, **CONNECTED)
        self.tick()
        expected, _, _ = keymap.type_text(("Hola Cardputer",), "es")
        self.assertEqual(self.typing_msgs()[1][1] + self.typing_msgs()[2][1], expected)

    def test_the_meter_shows_the_workers_level_as_it_is(self):
        self.make()
        self.hotkey()
        self.ready()
        for level, lit in ((0, 0), (1, 1), (3, 3), (6, 6), (8, 8), (12, 8), (-2, 0)):
            self.worker.push({"ev": "audio", "level": level, "lag_s": 0.2})
            self.tick()
            bars = self.draw().bars
            self.assertEqual(len(bars), 8)
            self.assertEqual(bars, [True] * lit + [False] * (8 - lit), level)


@unittest.skipUnless(hasattr(app.Image, "new") and _font_dir(), "needs Pillow + DejaVu")
class VoiceRenderTest(VoiceBase):
    def test_every_voice_screen_renders(self):
        for lang in ("es", "en"):
            a = self.make(settings={"lang": lang, "layout": "us"}, installed=("es", "vosk:en"))
            with_fonts(self, a)
            a.render()
            a.open_menu("voice")
            a.render()
            a.open_voice_menu()
            for key, _, _ in a.voice_menu_items():
                a.vmenu_key = key
                a.render()
            for screen in ("voice_intro", "voice_help", "voice_ask", "voice_nomem",
                           "voice_choice", "voice_del", "voice_pw"):
                for dl in ("es", "en"):
                    for engine in voicemodels.ENGINES:
                        a.open_voice_screen(screen, "main", dl, engine)
                        a.vsnap = voice.test_snapshot([])
                        for extra in ("off", "on"):
                            a.settings["voice_extra"] = extra
                            for chosen in (False, True):        # (the ask screen as the choice)
                                if chosen:
                                    a.hints_shown.add(app.PAUSE_CHOICE)
                                else:
                                    a.hints_shown.discard(app.PAUSE_CHOICE)
                                for level in ("tight", "refuse"):
                                    a.vlevel = level
                                    for why in ("never", "hdmi", "remote", "paused", "g"):
                                        a.vnomem = why
                                        a.render()
            a.settings["voice_extra"] = "off"
            a.settings["voice_engine"] = "vosk"         # (no Spanish model: its download)
            a.open_voice_menu("download")
            self.assertEqual(a.voice_menu_items()[0][0], "download")
            a.render()
            a.settings["voice_engine"] = "moonshine"
            for engine in voicemodels.ENGINES:
                a.voice_download("en", engine)
                a.render()
                a.vdl.join(5)
                a.render()
                for code in ("offline", "space", "bad", "error"):
                    a.vdl_err = code
                    a.render()
            a.screen = "main"
            self.hotkey(release=False)
            a.render()                                    # loading
            self.ready()
            self.tick(0.6)
            a.render()                                    # V still held: a dictation as any
            self.worker.push({"ev": "partial", "text": "una frase muy larga " * 6},
                             {"ev": "audio", "level": 5, "lag_s": 2.0})
            self.tick()
            a.render()
            self.worker.push({"ev": "final", "text": "hola"})
            self.tick()
            a.render()
            a.say(a.t("v_desk_paused"))
            a.render()
            a.toast = ""
            self.typed("lost", sent=0)
            a.render()                                    # paused: PC disconnected
            a.handle_key(app.KEY_ESC, DOWN)
            a.render()

    def test_badge_and_hint(self):
        a = self.make()
        with_fonts(self, a)
        a.battery = None
        box = (app.W - 30, 4, app.W, 26)
        badge = a.render().crop(box).tobytes()
        a.settings["voice"] = "off"
        self.assertNotEqual(badge, a.render().crop(box).tobytes())


if __name__ == "__main__":
    unittest.main()
