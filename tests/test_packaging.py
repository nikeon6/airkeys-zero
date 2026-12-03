"""The Debian maintainer scripts and what the package ships, as the
CardputerZero Store's checks see them, plus the Bluetooth chip check that
postinst schedules after an update (0.2.1). The shell function itself runs
only on POSIX, against stand-in commands: nothing here talks to systemd."""

import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
DEBIAN = os.path.join(ROOT, "packaging", "debian")
HELPER = "/usr/bin/airkeys-zero-bluetooth"
POLICY = "/usr/sbin/policy-rc.d"

# validate-package-pr.sh (CardputerZero/packages, .github/scripts): its
# "dangerous pattern" grep over preinst, postinst, prerm and postrm, copied
# as is. A match rejects the package.
DANGEROUS = (r"rm[[:space:]]+(-[a-zA-Z]+[[:space:]]+)*(/([[:space:]]|$)|/(bin|etc|usr|var|home|boot|lib))"
             r"|(curl|wget)[^|]*\|[[:space:]]*(ba)?sh|mkfs|/etc/(passwd|shadow|sudoers)"
             r"|dd[[:space:]][^|]*of=/dev/")
# The same in Python's syntax ([[:space:]] is \s).
DANGEROUS_RE = re.compile(DANGEROUS.replace("[[:space:]]", r"\s"))

# The check postinst schedules: a transient timer + service, never a unit file.
SCHEDULE = ("systemd-run --no-block --collect --unit=airkeys-zero-btcheck --on-active=45 "
            "--timer-property=AccuracySec=1s "
            "--description=\"AirKeys Zero: check the Bluetooth chip after an update\" "
            "/usr/bin/airkeys-zero-bluetooth check-controller")


def read(name):
    with open(os.path.join(DEBIAN, name), encoding="utf-8") as f:
        return f.read()


def function(script, name):
    """A shell function's text, from "name() {" to its closing "}"."""
    m = re.search(r"^%s\(\) \{\n.*?^\}\n" % re.escape(name), script, re.S | re.M)
    if not m:
        raise AssertionError("no function %s" % name)
    return m.group(0)


def logical_lines(text):
    """Shell lines with their backslash continuations joined."""
    return re.sub(r"[ \t]*\\\n\s*", " ", text).splitlines()


class MaintainerScriptsTest(unittest.TestCase):
    def test_no_dangerous_pattern(self):
        self.assertIsNotNone(DANGEROUS_RE.search("rm -rf /usr/lib/x"))     # the copy works
        self.assertIsNotNone(DANGEROUS_RE.search("cat /etc/sudoers"))
        for name in ("postinst", "prerm", "postrm"):
            for n, line in enumerate(read(name).splitlines(), 1):
                self.assertIsNone(DANGEROUS_RE.search(line), "%s:%d: %s" % (name, n, line))
        self.assertFalse(os.path.exists(os.path.join(DEBIAN, "preinst")))

    def test_no_unit_for_the_check_is_shipped(self):
        # The store rejects root system services; the check is a transient
        # unit that systemd-run creates, so there is no file for it.
        units = []
        for base, _, files in os.walk(os.path.join(ROOT, "packaging")):
            units += [f for f in files if f.endswith((".service", ".timer"))]
        self.assertEqual(units, ["airkeys-zero.service"])
        with open(os.path.join(ROOT, "packaging", "airkeys-zero.service")) as f:
            self.assertIn("\nUser=airkeys-zero\n", f.read())
        with open(os.path.join(ROOT, "scripts", "build-deb.sh")) as f:
            self.assertNotIn("btcheck", f.read())

    def test_the_check_is_scheduled_after_restarting_the_daemon(self):
        lines = [l.strip() for l in logical_lines(read("postinst"))]
        self.assertEqual(sum(1 for l in lines if l.startswith("systemd-run")), 1)
        self.assertIn(SCHEDULE + " >/dev/null 2>&1 || true", lines)
        # Only on configure, right after the daemon's restart, inside the
        # block that runs only under systemd and with Bluetooth active.
        text = read("postinst")
        restart = text.index("deb-systemd-invoke restart airkeys-zero.service")
        call = text.index("\n                schedule_chip_check\n")
        self.assertLess(restart, call)
        between = text[restart:call]
        self.assertIn('if [ "$1" = configure ]; then', between)
        self.assertLess(text.index("if [ -d /run/systemd/system ]; then"), restart)
        self.assertEqual(text.count("schedule_chip_check"), 2)      # defined, called once

    def test_the_check_can_never_fail_the_install(self):
        body = function(read("postinst"), "schedule_chip_check")
        for line in logical_lines(body)[1:-1]:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            self.assertTrue(line.endswith(("|| true", "|| return 0")), line)

    def test_remove_drops_a_pending_check(self):
        text = read("prerm")
        self.assertIn("systemctl stop airkeys-zero-btcheck.timer >/dev/null 2>&1 || true", text)
        self.assertLess(text.index('if [ "$1" = "remove" ]'),
                        text.index("systemctl stop airkeys-zero-btcheck.timer"))

    def test_a_downgrade_drops_a_pending_check(self):
        # The older helper has no check-controller (see PrermTest).
        lines = [l.strip() for l in logical_lines(read("prerm"))]
        self.assertIn('if [ "$1" = "upgrade" ] && [ -d /run/systemd/system ] '
                      '&& dpkg --compare-versions "${2:-}" lt 0.2.1~; then', lines)

    def test_policy_rc_d_is_honoured(self):
        # Where policy-rc.d forbids it, deb-systemd-invoke did not restart
        # the daemon: no check is scheduled (see ScheduleChipCheckTest).
        body = function(read("postinst"), "schedule_chip_check")
        self.assertIn("    ! restart_forbidden || return 0\n", body)
        self.assertLess(body.index("restart_forbidden"), body.index("systemctl stop"))
        forbidden = function(read("postinst"), "restart_forbidden")
        self.assertIn("/usr/sbin/policy-rc.d airkeys-zero.service restart", forbidden)

    def test_line_endings_and_shebangs(self):
        for name in ("postinst", "prerm", "postrm"):
            with open(os.path.join(DEBIAN, name), "rb") as f:
                raw = f.read()
            self.assertNotIn(b"\r", raw, name)
            self.assertTrue(raw.startswith(b"#!/bin/sh\nset -e\n"), name)


@unittest.skipUnless(os.name == "posix" and shutil.which("sh"), "needs a POSIX shell")
class ScheduleChipCheckTest(unittest.TestCase):
    """postinst's schedule_chip_check under "set -e", with stand-ins for
    systemctl and systemd-run that log their arguments."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = os.path.join(self.tmp, "bin")
        os.mkdir(self.bin)
        self.log = os.path.join(self.tmp, "calls")
        self.helper = os.path.join(self.tmp, "airkeys-zero-bluetooth")
        self.tool("helper-stand-in", 0, path=self.helper)
        self.policy = os.path.join(self.tmp, "policy-rc.d")     # none unless a test adds it

    def tool(self, name, status, path=None):
        path = path or os.path.join(self.bin, name)
        with open(path, "w") as f:
            f.write('#!/bin/sh\necho "%s $*" >> "%s"\nexit %d\n' % (name, self.log, status))
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    def run_function(self):
        text = read("postinst")
        body = (function(text, "restart_forbidden") + function(text, "schedule_chip_check"))
        body = body.replace(HELPER, self.helper).replace(POLICY, self.policy)
        script = "set -e\n%s\nschedule_chip_check\necho done\n" % body
        # Only the stand-ins on PATH (command -v, [ and echo are the shell's
        # own): never the machine's real systemctl or systemd-run.
        env = {"PATH": self.bin}
        r = subprocess.run([shutil.which("sh"), "-c", script], capture_output=True, text=True,
                           env=env, timeout=30)
        calls = []
        if os.path.exists(self.log):
            with open(self.log) as f:
                calls = f.read().splitlines()
        return r, calls

    def test_schedules_a_transient_check(self):
        self.tool("systemctl", 0)
        self.tool("systemd-run", 0)
        r, calls = self.run_function()
        self.assertEqual((r.returncode, r.stdout), (0, "done\n"), r.stderr)
        self.assertEqual(calls, [
            "systemctl stop airkeys-zero-btcheck.timer",
            "systemctl reset-failed airkeys-zero-btcheck.timer airkeys-zero-btcheck.service",
            "systemd-run --no-block --collect --unit=airkeys-zero-btcheck --on-active=45 "
            "--timer-property=AccuracySec=1s "
            "--description=AirKeys Zero: check the Bluetooth chip after an update "
            + self.helper + " check-controller"])

    def test_failures_never_fail_the_install(self):
        self.tool("systemctl", 1)
        self.tool("systemd-run", 1)     # e.g. a check still running under that name
        r, calls = self.run_function()
        self.assertEqual((r.returncode, r.stdout), (0, "done\n"), r.stderr)
        self.assertEqual(len(calls), 3)

    def test_without_systemd_run_nothing_happens(self):
        self.tool("systemctl", 0)
        r, calls = self.run_function()
        self.assertEqual((r.returncode, r.stdout), (0, "done\n"), r.stderr)
        self.assertEqual(calls, [])

    def test_policy_rc_d_forbidding_it(self):
        self.tool("systemctl", 0)
        self.tool("systemd-run", 0)
        self.tool("policy-rc.d", 101, path=self.policy)
        r, calls = self.run_function()
        self.assertEqual((r.returncode, r.stdout), (0, "done\n"), r.stderr)
        self.assertEqual(calls, ["policy-rc.d airkeys-zero.service restart"])

    def test_policy_rc_d_allowing_it(self):
        for status in (0, 104):
            self.tool("systemctl", 0)
            self.tool("systemd-run", 0)
            self.tool("policy-rc.d", status, path=self.policy)
            if os.path.exists(self.log):
                os.remove(self.log)
            r, calls = self.run_function()
            self.assertEqual((r.returncode, r.stdout), (0, "done\n"), r.stderr)
            self.assertEqual(calls[0], "policy-rc.d airkeys-zero.service restart")
            self.assertTrue(calls[-1].startswith("systemd-run "), status)

    def test_without_the_helper_nothing_happens(self):
        self.tool("systemctl", 0)
        self.tool("systemd-run", 0)
        os.remove(self.helper)
        r, calls = self.run_function()
        self.assertEqual((r.returncode, calls), (0, []), r.stderr)


@unittest.skipUnless(os.name == "posix" and shutil.which("sh") and shutil.which("dpkg"),
                     "needs a POSIX shell and dpkg")
class PrermTest(unittest.TestCase):
    """prerm on an upgrade or a downgrade (dpkg runs the old package's prerm
    with "upgrade <new version>"), with a stand-in systemctl and a stand-in
    for /run/systemd/system; dpkg's own --compare-versions."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = os.path.join(self.tmp, "bin")
        os.mkdir(self.bin)
        os.symlink(shutil.which("dpkg"), os.path.join(self.bin, "dpkg"))
        self.systemd = os.path.join(self.tmp, "systemd")
        os.mkdir(self.systemd)
        self.log = os.path.join(self.tmp, "calls")
        self.systemctl(0)

    def systemctl(self, status):
        path = os.path.join(self.bin, "systemctl")
        with open(path, "w") as f:
            f.write('#!/bin/sh\necho "systemctl $*" >> "%s"\nexit %d\n' % (self.log, status))
        os.chmod(path, 0o755)

    def prerm(self, *args):
        if os.path.exists(self.log):
            os.remove(self.log)
        script = read("prerm").replace("/run/systemd/system", self.systemd)
        r = subprocess.run([shutil.which("sh"), "-c", script, "prerm"] + list(args),
                           capture_output=True, text=True, env={"PATH": self.bin}, timeout=30)
        calls = []
        if os.path.exists(self.log):
            with open(self.log) as f:
                calls = f.read().splitlines()
        return r.returncode, calls

    def test_downgrade_below_the_chip_check_drops_a_pending_one(self):
        for old in ("0.2.0", "0.1.1", "0.2.0~test1"):
            self.assertEqual(self.prerm("upgrade", old),
                             (0, ["systemctl stop airkeys-zero-btcheck.timer"]), old)

    def test_upgrade_keeps_it(self):
        # The new version's postinst replaces it after configuring.
        for new in ("0.2.1", "0.2.1~test1", "0.2.2", "1.0"):
            self.assertEqual(self.prerm("upgrade", new), (0, []), new)

    def test_never_fails(self):
        self.systemctl(1)
        self.assertEqual(self.prerm("upgrade", "0.2.0")[0], 0)
        os.rmdir(self.systemd)                  # not under systemd: nothing to stop
        self.assertEqual(self.prerm("upgrade", "0.2.0"), (0, []))


if __name__ == "__main__":
    unittest.main()
