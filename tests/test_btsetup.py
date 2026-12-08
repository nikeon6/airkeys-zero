"""Bluetooth setup: reading bluetoothd's command line and running the helper."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys import btcoex, btsetup  # noqa: E402

BTD = "/usr/libexec/bluetooth/bluetoothd"


class ConfinedTest(unittest.TestCase):
    """The kernel's "no new privileges" flag: sudo can never work."""

    def setUp(self):
        patch = mock.patch.dict(os.environ)
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop(btsetup.TEST_STATE_ENV, None)

    def status(self, text):
        fd, path = tempfile.mkstemp()
        os.write(fd, text.encode())
        os.close(fd)
        self.addCleanup(os.unlink, path)
        return path

    def test_flag(self):
        for value, want in (("1", True), ("0", False)):
            path = self.status("Name:\tpython3\nNoNewPrivs:\t%s\nSeccomp:\t0\n" % value)
            self.assertEqual(btsetup.confined(path), want)

    def test_unknown_is_not_confined(self):
        self.assertFalse(btsetup.confined(self.status("Name:\tpython3\n")))
        self.assertFalse(btsetup.confined(os.path.join(tempfile.gettempdir(), "no-such-file")))

    def test_never_in_a_smoke_test(self):
        os.environ[btsetup.TEST_STATE_ENV] = "ready"
        self.assertFalse(btsetup.confined(self.status("NoNewPrivs:\t1\n")))

    @unittest.skipUnless(sys.platform.startswith("linux"), "needs prctl")
    def test_the_real_flag(self):
        # A child that sets it, as bubblewrap does, reads it back; this
        # process is not changed by it.
        code = ("import ctypes, sys; sys.path.insert(0, %r); from airkeys import btsetup; "
                "ctypes.CDLL(None).prctl(38, 1, 0, 0, 0); print(btsetup.confined())"
                % os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
        r = subprocess.run([sys.executable, "-c", code], stdout=subprocess.PIPE)
        self.assertEqual(r.stdout.strip(), b"True")


class PluginOptionsTest(unittest.TestCase):
    """bluetoothd's own rules: BlueZ src/main.c + plugin.c, GLib GOption."""

    def loaded(self, *args):
        return btsetup.input_plugin_loaded([BTD] + list(args))

    def test_default_loads_input(self):
        self.assertTrue(self.loaded())
        self.assertTrue(self.loaded("-n", "-d"))

    def test_noplugin_forms(self):
        for args in (["--noplugin=input"], ["--noplugin", "input"], ["-P", "input"],
                     ["-nP", "input"], ["-EnP", "input"], ["-P", "sap,input"],
                     ["-P", "sap input"], ["--noplugin=in*"], ["-P", "*"], ["-P", "inp?t"]):
            self.assertFalse(self.loaded(*args), args)

    def test_what_bluetoothd_does_not_treat_as_excluding_input(self):
        for args in (["--noplugin=sap"], ["-P", "inputx"],
                     ["-P", "sap:input"],               # ':' is not a separator
                     ["--noplugin=[i]nput"],            # only * and ? are wildcards
                     ["--", "-P", "input"],             # not an option after --
                     ["-f", "-P", "input"],             # "-P" is -f's value
                     ["--configfile", "--noplugin=input"]):
            self.assertTrue(self.loaded(*args), args)

    def test_plugin_whitelist(self):
        self.assertFalse(self.loaded("--plugin=a2dp,sap"))
        self.assertTrue(self.loaded("-p", "a2dp,input"))
        self.assertFalse(self.loaded("-p", "input", "-P", "input"))   # exclusion wins

    def test_last_option_wins(self):
        self.assertTrue(self.loaded("-P", "input", "-P", "sap"))
        self.assertFalse(self.loaded("-P", "sap", "--noplugin=input"))


class StateTest(unittest.TestCase):
    def proc(self, processes):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        for pid, (comm, argv) in processes.items():
            os.makedirs(os.path.join(root, str(pid)))
            with open(os.path.join(root, str(pid), "comm"), "w") as f:
                f.write(comm + "\n")
            with open(os.path.join(root, str(pid), "cmdline"), "wb") as f:
                f.write(b"".join(a.encode() + b"\0" for a in argv))
        os.makedirs(os.path.join(root, "self"))     # not a pid: ignored
        return root

    def test_ready(self):
        root = self.proc({1: ("systemd", ["/sbin/init"]),
                          420: ("bluetoothd", [BTD, "--noplugin=input"])})
        self.assertEqual(btsetup.state(root), "ready")

    def test_needed(self):
        root = self.proc({420: ("bluetoothd", [BTD])})
        self.assertEqual(btsetup.state(root), "needed")

    def test_stopped(self):
        root = self.proc({1: ("systemd", ["/sbin/init"])})
        self.assertEqual(btsetup.state(root), "stopped")
        self.assertEqual(btsetup.state(os.path.join(root, "missing")), "stopped")

    def test_not_the_daemon(self):
        # A zombie (no command line) and a program that only renamed itself.
        root = self.proc({7: ("bluetoothd", []),
                          8: ("bluetoothd", ["/usr/bin/python3", "fake.py"])})
        self.assertEqual(btsetup.state(root), "stopped")
        root = self.proc({7: ("bluetoothd", []),
                          9: ("bluetoothd", ["bluetoothd", "--noplugin=input"])})
        self.assertEqual(btsetup.state(root), "ready")


class RunHelperTest(unittest.TestCase):
    def run_helper(self, password=None, returncode=0, stderr=b"", raises=None):
        result = subprocess.CompletedProcess([], returncode, b"", stderr)
        with mock.patch.object(btsetup.os.path, "exists", return_value=True), \
                mock.patch.object(btsetup.subprocess, "run",
                                  side_effect=raises, return_value=result) as run, \
                mock.patch("sys.stderr"):
            out = btsetup.run_helper("enable", password)
        return out, run

    def test_without_password_never_prompts(self):
        out, run = self.run_helper()
        self.assertEqual(out, "ok")
        cmd = run.call_args[0][0]
        self.assertEqual(cmd, [btsetup.SUDO, "-n", btsetup.HELPER, "enable"])
        self.assertIs(run.call_args[1]["stdin"], subprocess.DEVNULL)

    def test_password_goes_to_stdin_only(self):
        out, run = self.run_helper("s3cret!")
        self.assertEqual(out, "ok")
        cmd = run.call_args[0][0]
        self.assertEqual(cmd, [btsetup.SUDO, "-S", "-k", "-p", "", btsetup.HELPER, "enable"])
        self.assertNotIn("s3cret!", " ".join(cmd))
        self.assertEqual(run.call_args[1]["input"], b"s3cret!\n")
        self.assertNotIn("s3cret!", str(run.call_args[1]["env"]))

    def test_sudo_answers(self):
        # Real sudo 1.9.16 messages (LC_ALL=C).
        cases = {
            b"sudo: a password is required\n": "password",
            b"Sorry, try again.\n\nsudo: no password was provided\n"
            b"sudo: 1 incorrect password attempt\n": "badpass",
            b"Sorry, try again.\nSorry, try again.\nsudo: 3 incorrect password attempts\n": "badpass",
            b"bob is not in the sudoers file.\n": "denied",
            b"Sorry, user x is not allowed to execute '/usr/bin/a' as root.\n": "denied",
            b"bob is not allowed to run sudo on ak-v2.\n": "denied",    # sudoers entry for another host
            b"sudo: Account or password is expired, reset your password and try again\n"
            b"sudo: no password was provided\nsudo: unable to change expired password: "
            b"Authentication token manipulation error\nsudo: a password is required\n": "expired",
            b"sudo: account validation failure, is your account locked?\n"
            b"sudo: a password is required\n": "expired",
            b"sudo: sorry, you must have a tty to run sudo\n": "error",
            b"Failed to restart bluetooth.service\n": "error",
            # The helper's own words are never taken for sudo's.
            b"airkeys-zero-bluetooth: Bluetooth did not restart; try again\n"
            b"Job failed: password is required by unit\n": "error",
        }
        for stderr, expected in cases.items():
            self.assertEqual(self.run_helper(returncode=1, stderr=stderr)[0], expected, stderr)

    def test_helper_overridden_exit_status(self):
        stderr = b"airkeys-zero-bluetooth: another bluetooth.service setting overrides AirKeys'\n"
        self.assertEqual(self.run_helper(returncode=3, stderr=stderr)[0], "overridden")
        # sudo's own failures keep their meaning whatever the status.
        self.assertEqual(self.run_helper(returncode=3, stderr=b"sudo: a password is required\n")[0],
                         "password")

    def test_set_up_but_the_service_does_not_run(self):
        stderr = b"airkeys-zero-bluetooth: Bluetooth is set up, but AirKeys' service did not start\n"
        self.assertEqual(self.run_helper(returncode=4, stderr=stderr)[0], "service")
        self.assertEqual(btsetup._helper_status("disable", 4), "error")

    def test_helper_lines_mentioning_sudo_are_not_sudo(self):
        stderr = b"bluetoothd: user bluetooth is not allowed to run sudo on this host.\n"
        self.assertEqual(self.run_helper(returncode=1, stderr=stderr)[0], "error")

    def test_log_tail_keeps_whole_lines(self):
        text = "\n".join(["L%d:" % i + "x" * 200 for i in range(6)] + ["", "  "])
        tail = btsetup.log_tail(text)
        self.assertLessEqual(len(tail), 600)
        self.assertTrue(tail.startswith(("L3:", "L4:")), tail[:10])
        self.assertTrue(tail.endswith("x"))
        self.assertEqual(btsetup.log_tail("\nonly\n\n"), "only")
        self.assertEqual(len(btsetup.log_tail("y" * 900)), 600)

    def test_saved(self):
        with tempfile.NamedTemporaryFile() as f:
            self.assertTrue(btsetup.saved(f.name))
        self.assertFalse(btsetup.saved(f.name))

    def test_password_still_required_after_giving_one_is_an_error(self):
        # Never loop on the password prompt.
        out, _ = self.run_helper("pw", returncode=1, stderr=b"sudo: a password is required\n")
        self.assertEqual(out, "error")

    def test_failures(self):
        self.assertEqual(self.run_helper(raises=subprocess.TimeoutExpired("sudo", 1))[0], "timeout")
        self.assertEqual(self.run_helper(raises=FileNotFoundError())[0], "missing")
        with mock.patch.object(btsetup.os.path, "exists", return_value=False):
            self.assertEqual(btsetup.run_helper("enable"), "missing")

    def test_test_state_never_runs_sudo(self):
        with mock.patch.dict(os.environ, {btsetup.TEST_STATE_ENV: "needed"}), \
                mock.patch.object(btsetup.subprocess, "run") as run:
            self.assertEqual(btsetup.state("/nonexistent"), "needed")
            self.assertEqual(btsetup.run_helper("enable", "pw"), "error")
        run.assert_not_called()

    def test_only_known_actions(self):
        for action in ("reboot", "check-controller", "status", "reset-controller --force", ""):
            with self.assertRaises(ValueError):
                btsetup.run_helper(action)
        self.assertEqual(btsetup.ACTIONS, ("enable", "disable", "reset-controller",
                                           "coex-on", "coex-off"))


class ResetControllerTest(unittest.TestCase):
    """The chip restart (0.2.1): the same sudo pattern, its own exit status."""

    def run_helper(self, action=btsetup.RESET, password=None, returncode=0, stderr=b""):
        result = subprocess.CompletedProcess([], returncode, b"", stderr)
        with mock.patch.object(btsetup.os.path, "exists", return_value=True), \
                mock.patch.object(btsetup.subprocess, "run", return_value=result) as run, \
                mock.patch("sys.stderr"):
            out = btsetup.run_helper(action, password)
        return out, run

    def test_same_sudo_pattern(self):
        out, run = self.run_helper()
        self.assertEqual(out, "ok")
        self.assertEqual(run.call_args[0][0], [btsetup.SUDO, "-n", btsetup.HELPER, "reset-controller"])
        out, run = self.run_helper(password="pw")
        self.assertEqual(run.call_args[0][0],
                         [btsetup.SUDO, "-S", "-k", "-p", "", btsetup.HELPER, "reset-controller"])
        self.assertEqual(run.call_args[1]["input"], b"pw\n")

    def test_not_a_uart_chip(self):
        stderr = b"airkeys-zero-bluetooth: no Bluetooth adapter found: restart the CardputerZero\n"
        self.assertEqual(self.run_helper(returncode=5, stderr=stderr)[0], "not_uart")
        # Only the chip restart has that status; nor does it mean "overridden".
        self.assertEqual(self.run_helper("enable", returncode=5)[0], "error")
        self.assertEqual(self.run_helper(returncode=3)[0], "error")
        self.assertEqual(self.run_helper(returncode=1)[0], "error")
        # sudo's own answers keep their meaning.
        self.assertEqual(self.run_helper(returncode=5, stderr=b"sudo: a password is required\n")[0],
                         "password")
        self.assertEqual(self.run_helper(returncode=1, stderr=b"bob is not in the sudoers file.\n")[0],
                         "denied")


class CoexHelperTest(unittest.TestCase):
    """WiFi/BT coexistence off and on again (0.2.1): the same sudo pattern,
    each helper exit status only for the action that uses it."""

    def run_helper(self, action, returncode=0, stderr=b"", password=None):
        result = subprocess.CompletedProcess([], returncode, b"", stderr)
        with mock.patch.object(btsetup.os.path, "exists", return_value=True), \
                mock.patch.object(btsetup.subprocess, "run", return_value=result) as run, \
                mock.patch("sys.stderr"):
            out = btsetup.run_helper(action, password)
        return out, run

    def test_same_sudo_pattern(self):
        for action in (btsetup.COEX_ON, btsetup.COEX_OFF):
            out, run = self.run_helper(action)
            self.assertEqual(out, "ok")
            self.assertEqual(run.call_args[0][0], [btsetup.SUDO, "-n", btsetup.HELPER, action])
            out, run = self.run_helper(action, password="pw")
            self.assertEqual(run.call_args[0][0],
                             [btsetup.SUDO, "-S", "-k", "-p", "", btsetup.HELPER, action])
            self.assertEqual(run.call_args[1]["input"], b"pw\n")

    def test_not_the_cardputers_wifi_chip(self):
        stderr = b"airkeys-zero-bluetooth: not the CardputerZero's built-in WiFi chip\n"
        self.assertEqual(self.run_helper(btsetup.COEX_ON, 6, stderr)[0], "unsupported")
        # Only coex-on has that status.
        for action in (btsetup.COEX_OFF, "enable", "disable", btsetup.RESET):
            self.assertEqual(self.run_helper(action, 6)[0], "error", action)

    def test_off_later(self):
        # coex-off's exit 1: off from now on, the values come back at the restart.
        stderr = b"airkeys-zero-bluetooth: off from now on; the chip's own values come back\n"
        self.assertEqual(self.run_helper(btsetup.COEX_OFF, 1, stderr)[0], "off_later")
        for action in (btsetup.COEX_ON, "enable", "disable", btsetup.RESET):
            self.assertEqual(self.run_helper(action, 1)[0], "error", action)

    def test_overridden_only_for_the_bluetooth_setup(self):
        for action in ("enable", "disable"):
            self.assertEqual(self.run_helper(action, 3)[0], "overridden", action)
        for action in (btsetup.COEX_ON, btsetup.COEX_OFF, btsetup.RESET):
            self.assertEqual(self.run_helper(action, 3)[0], "error", action)
        self.assertEqual(self.run_helper(btsetup.COEX_ON, 5)[0], "error")      # not_uart: RESET only

    def test_sudo_answers_keep_their_meaning(self):
        for action in (btsetup.COEX_ON, btsetup.COEX_OFF):
            self.assertEqual(self.run_helper(action, 1, b"sudo: a password is required\n")[0],
                             "password")
            self.assertEqual(self.run_helper(action, 6, b"bob is not in the sudoers file.\n")[0],
                             "denied")
            self.assertEqual(self.run_helper(action, 1, b"sudo: a password is required\n", "pw")[0],
                             "error")          # never loop on the prompt

    def test_test_knob_never_runs_sudo(self):
        for env in ({btsetup.COEX_TEST_ENV: "on"}, {btsetup.COEX_TEST_ENV: "off"},
                    {btsetup.TEST_STATE_ENV: "ready"}):
            with mock.patch.dict(os.environ, env), \
                    mock.patch.object(btsetup.subprocess, "run") as run:
                for action in btsetup.ACTIONS:
                    self.assertEqual(btsetup.run_helper(action, "pw"), "error", (env, action))
                self.assertEqual(btsetup.coex_unit(), "unknown")
            run.assert_not_called()


# The CardputerZero's wlan0 as sysfs shows it (spec 1): brcmfmac on SDIO.
WLAN0 = {
    ("class", "net", "wlan0", "device", "driver"): "../../../../bus/sdio/drivers/brcmfmac",
    ("class", "net", "wlan0", "device", "subsystem"): "../../../../bus/sdio",
}
WLAN0_FILES = {
    ("class", "net", "wlan0", "device", "vendor"): "0x04b4",
    ("class", "net", "wlan0", "device", "device"): "0xbd3d",
    ("class", "net", "wlan0", "phy80211", "index"): "0",
    ("class", "net", "wlan0", "ifindex"): "2",
    ("class", "net", "wlan0", "type"): "1",
    ("class", "net", "wlan0", "operstate"): "up",
}
BOOT = "0f6d1c9e-5a43-4b5e-9a3e-1c2d3e4f5a6b"


class FakeSysfs:
    """The few sysfs reads btcoex.find_internal makes (no symlinks needed)."""

    def __init__(self, wifi=True):
        self.links = dict(WLAN0) if wifi else {}
        self.files = dict(WLAN0_FILES) if wifi else {}

    def listdir(self, *parts):
        return ["lo", "wlan0"] if self.links else ["lo"]

    def readlink(self, *parts):
        if parts not in self.links:
            raise OSError(22, "Invalid argument")
        return self.links[parts]

    def exists(self, *parts):
        return any(p[:len(parts)] == parts for p in self.files)

    def read(self, *parts):
        if parts not in self.files:
            raise OSError(2, "No such file")
        return self.files[parts]


class CoexViewTest(unittest.TestCase):
    """The menu row's view, through btcoex.view: absent, off, on, waiting,
    system or pending; and the test knobs."""

    def setUp(self):
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, True)
        with open(os.path.join(base, "boot_id"), "w") as f:
            f.write(BOOT + "\n")
        self.paths = btcoex.Paths(os.path.join(base, "coex-off"), os.path.join(base, "session.json"),
                                  os.path.join(base, "status.json"), os.path.join(base, "limit.json"),
                                  os.path.join(base, "boot_id"))
        self.sysfs = FakeSysfs()
        self.now = 1000.0
        self.unit = "inactive"
        env = {k: v for k, v in os.environ.items()
               if k not in (btsetup.COEX_TEST_ENV, btsetup.TEST_STATE_ENV)}
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def view(self):
        return btsetup.coex_view(self.sysfs, self.paths, lambda: self.now, lambda: self.unit)

    def report(self, state, age=0, boot=BOOT):
        btcoex.write_json(self.paths.status, {
            "v": 1, "state": state, "why": "", "values": [1, 30000, 20000], "boot_id": boot,
            "checked": self.now - age, "next_check": self.now - age + 30})

    def test_states(self):
        for state, view in (("on", "on"), ("system", "system"), ("partial", "waiting"),
                            ("waiting", "waiting"), ("no_wifi", "waiting"),
                            ("radio_down", "waiting"), ("error", "pending")):
            self.report(state)
            self.assertEqual(self.view(), view, state)

    def test_off_and_absent(self):
        self.report("on")
        with open(self.paths.off_mark, "w") as f:
            f.write("# off\n")
        self.assertEqual(self.view(), "off")
        self.assertTrue(btsetup.coex_marked(self.paths.off_mark))
        self.sysfs = FakeSysfs(wifi=False)
        self.assertEqual(self.view(), "absent")             # no chip: no row at all
        os.remove(self.paths.off_mark)
        self.assertFalse(btsetup.coex_marked(self.paths.off_mark))
        os.remove(self.paths.status)
        self.assertEqual(self.view(), "absent")

    def test_stale_report(self):
        self.report("on", age=btcoex.STALE - 1)
        self.assertEqual(self.view(), "on")
        self.report("on", age=btcoex.STALE + 1)
        self.assertEqual(self.view(), "pending")

    def test_report_from_another_boot(self):
        self.report("on", boot="11111111-2222-3333-4444-555555555555")
        self.assertEqual(self.view(), "pending")
        self.unit = "activating"
        self.assertEqual(self.view(), "waiting")

    def test_malformed_report(self):
        for text in ('{"v": 1, "state": "on"', "[]", '{"v": 1, "state": "great"}', ""):
            with open(self.paths.status, "w") as f:
                f.write(text)
            self.assertEqual(self.view(), "pending", text)

    def test_no_report_yet(self):
        self.assertEqual(self.view(), "pending")            # the service is not running
        self.unit = "active"
        self.assertEqual(self.view(), "waiting")            # it is starting
        self.unit, self.now = "failed", 20.0
        self.assertEqual(self.view(), "waiting")            # just booted

    def test_knob_forces_the_view(self):
        for view in btcoex.VIEWS:
            with mock.patch.dict(os.environ, {btsetup.COEX_TEST_ENV: view}):
                self.assertEqual(self.view(), view)
                self.assertEqual(btsetup.coex_marked(self.paths.off_mark), view == "off")
        with mock.patch.dict(os.environ, {btsetup.COEX_TEST_ENV: "maybe"}):
            self.assertEqual(self.view(), "absent")

    def test_bluetooth_knob_alone_hides_it(self):
        # A smoke test that only pretends a Bluetooth state never meets the
        # row or the one-time info screen, whatever the device has.
        self.report("on")
        with mock.patch.dict(os.environ, {btsetup.TEST_STATE_ENV: "ready"}):
            self.assertEqual(self.view(), "absent")
            with mock.patch.dict(os.environ, {btsetup.COEX_TEST_ENV: "on"}):
                self.assertEqual(self.view(), "on")

    def test_unit_state(self):
        result = subprocess.CompletedProcess([], 3, b"failed\n", b"")
        run = mock.Mock(return_value=result)
        self.assertEqual(btsetup.coex_unit(run), "failed")
        self.assertEqual(run.call_args[0][0],
                         [btcoex.SYSTEMCTL, "is-active", "airkeys-zero-coex.service"])
        # Asked on the app's UI thread: a short timeout.
        self.assertEqual(run.call_args[1]["timeout"], btsetup.COEX_UNIT_TIMEOUT)
        self.assertLessEqual(btsetup.COEX_UNIT_TIMEOUT, 3)


if __name__ == "__main__":
    unittest.main()
