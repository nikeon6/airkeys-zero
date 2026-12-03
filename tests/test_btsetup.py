"""Bluetooth setup: reading bluetoothd's command line and running the helper."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys import btsetup  # noqa: E402

BTD = "/usr/libexec/bluetooth/bluetoothd"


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
        self.assertEqual(btsetup.ACTIONS, ("enable", "disable", "reset-controller"))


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


if __name__ == "__main__":
    unittest.main()
