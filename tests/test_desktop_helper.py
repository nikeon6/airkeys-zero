"""The desktop pause for voice dictation: the root helper
/usr/bin/airkeys-zero-desktop (read as text everywhere, run with sh against
stand-ins on POSIX) and its app-side client, airkeys/desktop.py (with fake
sudo processes; on POSIX also through real pipes and a fake sudo script).
Nothing here talks to systemd, stops a desktop or runs the real sudo."""

import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys import desktop  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
HELPER_FILE = os.path.join(ROOT, "packaging", "bin", "airkeys-zero-desktop")
POSIX_SH = os.name == "posix" and shutil.which("sh")

# The transient unit "pause" asks systemd for, exactly. "$stop" is the
# running units of the helper's fixed list: today only LightDM.
PAUSE_ARGV = [
    "--quiet", "--wait", "--pipe", "--collect", "--unit=airkeys-zero-desktop-pause.service",
    "--description=AirKeys Zero: desktop paused for voice dictation",
    "-p", "TimeoutStartSec=20",
    "-p", "RuntimeMaxSec=7200",
    "-p", "OOMScoreAdjust=-900",
    "-p", "DynamicUser=yes",
    "-p", "NoNewPrivileges=yes",
    "-p", "PrivateNetwork=yes",
    "-p", "ProtectSystem=strict",
    "-p", "ProtectHome=yes",
    "-p", "CapabilityBoundingSet=",
    "-p", "ExecStartPre=+/usr/bin/systemctl stop %(stop)s",
    "-p", "ExecStopPost=-+/usr/bin/systemctl reset-failed %(stop)s",
    "-p", "ExecStopPost=-+/usr/bin/systemctl --no-block start %(stop)s",
    "/usr/bin/airkeys-zero-desktop", "hold",
]


def helper_text():
    with open(HELPER_FILE, encoding="utf-8", newline="") as f:
        return f.read()


def helper_value(name):
    m = re.search(r"^%s=(.*)$" % name, helper_text(), re.M)
    if not m:
        raise AssertionError("no %s in the helper" % name)
    return m.group(1).split("#")[0].strip().strip('"')


def branch(action):
    """The helper's case branch for an action, without its label."""
    m = re.search(r"^%s\)\n(.*?)^    ;;\n" % re.escape(action), helper_text(), re.S | re.M)
    if not m:
        raise AssertionError("no branch %s" % action)
    return m.group(1)


def code_lines(text):
    """Lines of code without comments (a trailing one starts with " # ")."""
    out = []
    for line in text.splitlines():
        line = re.sub(r"\s+# .*$", "", line).strip()
        if line and not line.startswith("#"):
            out.append(line)
    return out


# ======================================================== the helper, as text
class HelperTextTest(unittest.TestCase):

    def test_file(self):
        raw = helper_text()
        self.assertNotIn("\r", raw)
        self.assertTrue(raw.startswith("#!/bin/sh\n"))
        self.assertTrue(raw.endswith("\n"))
        self.assertIn("\nset -u\n", raw)
        self.assertEqual(raw.count("\nPATH=/usr/sbin:/usr/bin:/sbin:/bin\n"), 1)
        self.assertIn("\nexport PATH\n", raw)

    def test_names_match_the_client(self):
        self.assertEqual(helper_value("UNIT"), desktop.UNIT)
        self.assertEqual(helper_value("LOCK"), "/run/airkeys-zero-desktop.lock")
        self.assertEqual(helper_value("DM"), "lightdm.service")
        self.assertIn('echo paused\n', branch("hold"))
        self.assertEqual(desktop.PAUSED_LINE, "paused")
        # status prints only words the client knows.
        words = set(re.findall(r"^\s+echo (\w+)$", helper_text().split("\nstate() {")[1]
                               .split("\n}\n")[0], re.M))
        self.assertEqual(words, set(desktop.STATES))

    def test_units_are_a_fixed_list(self):
        # Today only LightDM; the list can grow, but always as a constant.
        self.assertEqual(helper_value("UNITS"), "lightdm.service")
        self.assertEqual(helper_text().count("\nUNITS="), 1)
        for name in helper_value("UNITS").split():
            self.assertRegex(name, r"^[a-z0-9@-]+\.service$")
        self.assertNotIn("display-manager.service", helper_value("UNITS"))

    def test_exit_codes_match_the_client(self):
        text = helper_text()
        self.assertIn('fail %d "the desktop is already paused"' % desktop.EXIT_BUSY, text)
        self.assertIn('fail %d "an HDMI display is connected' % desktop.EXIT_HDMI, text)
        self.assertIn('fail %d "no LightDM desktop to pause here ($s)"' % desktop.EXIT_NOTHING,
                      text)
        self.assertIn("    exit 2\n", text.split("usage() {")[1].split("}")[0])
        self.assertEqual(desktop.EXIT_USAGE, 2)

    def test_nothing_from_the_caller_reaches_a_command(self):
        text = helper_text()
        # fail() prints its own messages; nothing else expands arguments.
        code = text.split("set -u", 1)[1].replace('echo "airkeys-zero-desktop: $*" >&2', "")
        for word in ("eval", "$@", "$*", "${1", "source ", "sh -c", "bash", "$2"):
            self.assertNotIn(word, code, word)
        # The argument is only ever compared, in the top-level case (unit_state's
        # $1 is always one of the constants).
        uses = [l for l in code_lines(text) if '"$1"' in l]
        self.assertEqual(sorted(uses), sorted([
            'systemctl show -p ActiveState --value "$1" 2>/dev/null',   # unit_state(): a constant
            'case "$1" in']))
        self.assertIn("[ $# -eq 1 ] || usage", text)

    def test_pause_runs_fixed_absolute_commands(self):
        body = branch("pause")
        self.assertIn("exec systemd-run --quiet --wait --pipe --collect", body)
        self.assertIn("/usr/bin/airkeys-zero-desktop hold", body)
        for line in re.findall(r'-p Exec\w+="([^"]*)"', body):
            # Absolute, from systemd's own package: the restore never
            # depends on this package's files.
            self.assertRegex(line, r"^-?\+/usr/bin/systemctl (stop|reset-failed|--no-block start) "
                                   r"\$stop$")
        self.assertIn("exec 9>&-", body)                    # the lock is not held for 2 h
        self.assertLess(body.index("need_root"), body.index("s=$(state)"))

    def test_limits_end_before_the_app_gives_up(self):
        # A LightDM stop that hangs must fail inside the unit (which then
        # starts LightDM again) before the app's own START_TIMEOUT: else the
        # app reports a failure while the pause goes on, and LightDM restarts
        # whenever the stop ends (under the model's load).
        text = helper_text()
        lock = re.findall(r"flock -w (\d+) 9", text)
        start = re.findall(r"-p TimeoutStartSec=(\d+) ", text)
        self.assertEqual(lock, [str(desktop.HELPER_LOCK_WAIT)])
        self.assertEqual(start, [str(desktop.HELPER_START_TIMEOUT)])
        # sudo, PAM, the checks and systemd-run's own work fit in the rest.
        self.assertLessEqual(desktop.HELPER_LOCK_WAIT + desktop.HELPER_START_TIMEOUT + 5,
                             desktop.START_TIMEOUT)

    def test_hold_checks_its_unit_first(self):
        lines = code_lines(branch("hold"))
        self.assertEqual(lines[0], 'in_unit || fail 2 "hold is only for the $UNIT unit"')
        self.assertEqual(lines[1:], ["echo paused", "exec cat >/dev/null"])

    def test_root_actions_take_the_lock(self):
        for action in ("pause", "resume"):
            self.assertEqual(code_lines(branch(action))[0], "need_root", action)
        self.assertNotIn("need_root", branch("status"))
        self.assertNotIn("need_root", branch("hold"))

    def test_resume_stops_only_its_own_unit(self):
        self.assertIn('systemctl stop "$UNIT"', branch("resume"))
        self.assertEqual(len(re.findall(r"systemctl stop", branch("resume"))), 1)

    def test_never_writes_to_disk_or_disables(self):
        code = "\n".join(code_lines(helper_text().split("set -u", 1)[1])).replace("/dev/null", "")
        for word in (r"\bdisable\b", r"\bmask\b", "/etc/", r">\s*/", r"\btee\b", r"\brm\b",
                     r"\bmkdir\b", r"\bchmod\b", r"\bln\b", r"\bmv\b", r"\bcp\b"):
            self.assertNotRegex(code, word)
        # The only file it opens for writing is its lock, in /run (root only).
        raw = "\n".join(code_lines(helper_text().split("set -u", 1)[1]))
        targets = [t for t in re.findall(r"\d?>\"?([^&\s)\"]+)", raw) if t != "/dev/null"]
        self.assertEqual(targets, ["$LOCK"])

    @unittest.skipUnless(POSIX_SH, "needs a POSIX shell")
    def test_syntax(self):
        r = subprocess.run([shutil.which("sh"), "-n", HELPER_FILE], capture_output=True,
                           text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)


# ====================================================== the helper, with sh
@unittest.skipUnless(POSIX_SH, "needs a POSIX shell")
class HelperRunTest(unittest.TestCase):
    """The helper run with sh against stand-ins: its /run, /sys and
    /proc/self/cgroup paths moved into a temporary directory, and stand-ins
    for id, flock, systemctl and systemd-run that log their arguments."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = os.path.join(self.tmp, "bin")
        self.units = os.path.join(self.tmp, "units")       # <unit>: its ActiveState
        for d in (self.bin, self.units, os.path.join(self.tmp, "run", "systemd", "system"),
                  os.path.join(self.tmp, "sys", "class", "drm")):
            os.makedirs(d)
        self.log = os.path.join(self.tmp, "calls")
        self.args = os.path.join(self.tmp, "systemd-run.args")
        self.cgroup = os.path.join(self.tmp, "cgroup")
        self.uid(0)
        self.unit("lightdm.service", "active")
        self.put(os.path.join(self.tmp, "dm"), "lightdm.service\n")
        self.cgroups("0::/user.slice/user-1000.slice/session-3.scope")
        self.hdmi("card1-HDMI-A-1", "disconnected")
        self.tool("id", 'cat "%s/uid"' % self.tmp)
        self.tool("flock", 'echo "flock $*" >> "%s"' % self.log)
        self.tool("systemctl", "\n".join((
            'echo "systemctl $*" >> "%s"' % self.log,
            'case "$*" in',
            '"show -p ActiveState --value "*) cat "%s/$5" 2>/dev/null || echo inactive ;;'
            % self.units,
            '"show -p Id --value display-manager.service") cat "%s/dm" ;;' % self.tmp,
            'esac',
            'exit $(cat "%s/systemctl.rc" 2>/dev/null || echo 0)' % self.tmp)))
        self.tool("systemd-run", "\n".join((
            'echo "systemd-run" >> "%s"' % self.log,
            'for a in "$@"; do printf "%%s\\n" "$a"; done > "%s"' % self.args,
            # The lock must not be held by the long-lived systemd-run.
            '[ -e /proc/self/fd/9 ] && echo "fd9 open" >> "%s"' % self.log,
            'exit 0')))

    def tool(self, name, body):
        path = os.path.join(self.bin, name)
        with open(path, "w") as f:
            f.write("#!/bin/sh\n%s\n" % body)
        os.chmod(path, 0o755)

    def put(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def uid(self, n):
        self.put(os.path.join(self.tmp, "uid"), "%d\n" % n)

    def unit(self, name, state):
        self.put(os.path.join(self.units, name), state + "\n")

    def hdmi(self, connector, state):
        self.put(os.path.join(self.tmp, "sys", "class", "drm", connector, "status"), state + "\n")

    def cgroups(self, *lines):
        self.put(self.cgroup, "".join(l + "\n" for l in lines))

    def script(self, units=None):
        text = helper_text()
        text = text.replace("\nPATH=/usr/sbin:/usr/bin:/sbin:/bin\n",
                            "\nPATH=%s:/usr/bin:/bin\n" % self.bin)
        text = (text.replace("/proc/self/cgroup", self.cgroup)
                .replace("/run/", self.tmp + "/run/")
                .replace("/sys/class/drm/", self.tmp + "/sys/class/drm/"))
        if units is not None:
            text = text.replace('\nUNITS="lightdm.service"\n', '\nUNITS="%s"\n' % units)
        return text

    def helper(self, *args, units=None, stdin=""):
        for path in (self.log, self.args):
            if os.path.exists(path):
                os.remove(path)
        r = subprocess.run([shutil.which("sh"), "-c", self.script(units), "airkeys-zero-desktop"]
                           + list(args), input=stdin, capture_output=True, text=True,
                           env={"PATH": "/usr/bin:/bin"}, timeout=30)
        return r, self.calls()

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return f.read().splitlines()

    def run_args(self):
        with open(self.args) as f:
            return f.read().splitlines()

    def expected(self, stop="lightdm.service"):
        return [a % {"stop": stop} if "%(stop)s" in a else a for a in PAUSE_ARGV]

    # ---------------------------------------------------------------- usage
    def test_usage(self):
        for args in ((), ("pause", "now"), ("status", "pause"), ("stop",), ("",), ("PAUSE",),
                     ("pause; touch %s/x" % self.tmp,), ("$(touch %s/x)" % self.tmp,),
                     ("--help",), ("hold extra",)):
            r, calls = self.helper(*args)
            self.assertEqual(r.returncode, 2, args)
            self.assertIn("usage: airkeys-zero-desktop pause|resume|status", r.stderr)
            self.assertEqual(r.stdout, "")
            self.assertEqual(calls, [], args)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "x")))

    # --------------------------------------------------------------- status
    def status(self):
        r, calls = self.helper("status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("flock -w 5 9", calls)           # no root, no lock
        return r.stdout.strip()

    def test_status_without_root(self):
        self.uid(1000)
        self.assertEqual(self.status(), "available")

    def test_status_words(self):
        self.assertEqual(self.status(), "available")
        self.hdmi("card1-HDMI-A-2", "connected")
        self.assertEqual(self.status(), "hdmi")
        self.unit("lightdm.service", "inactive")
        self.assertEqual(self.status(), "inactive")
        self.unit("airkeys-zero-desktop-pause.service", "active")
        self.assertEqual(self.status(), "paused")
        for s in ("activating", "deactivating"):
            self.unit("airkeys-zero-desktop-pause.service", s)
            self.assertEqual(self.status(), "paused", s)

    def test_status_other_display_managers(self):
        for dm in ("gdm.service\n", "sddm.service\n", ""):
            self.put(os.path.join(self.tmp, "dm"), dm)
            self.assertEqual(self.status(), "unsupported", dm)

    def test_status_without_systemd(self):
        os.rmdir(os.path.join(self.tmp, "run", "systemd", "system"))
        self.assertEqual(self.status(), "unsupported")

    def test_status_with_no_hdmi_connector(self):
        shutil.rmtree(os.path.join(self.tmp, "sys", "class", "drm"))
        self.assertEqual(self.status(), "available")

    # ---------------------------------------------------------------- pause
    def test_pause_needs_root(self):
        self.uid(1000)
        r, calls = self.helper("pause")
        self.assertEqual(r.returncode, 1)
        self.assertIn("run it as root", r.stderr)
        self.assertEqual(calls, [])

    def test_pause(self):
        r, calls = self.helper("pause")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.run_args(), self.expected())
        # Nothing is stopped by the helper itself: only inside the unit, so
        # the restart is armed first. The lock is let go before systemd-run.
        self.assertFalse([c for c in calls if c.startswith("systemctl stop")], calls)
        self.assertIn("flock -w 5 9", calls)
        self.assertEqual(calls[-1], "systemd-run")
        self.assertNotIn("fd9 open", calls)
        lock = os.path.join(self.tmp, "run", "airkeys-zero-desktop.lock")
        self.assertEqual(stat.S_IMODE(os.stat(lock).st_mode), 0o600)

    def test_pause_refused_with_hdmi(self):
        self.hdmi("card1-HDMI-A-2", "connected")
        r, calls = self.helper("pause")
        self.assertEqual(r.returncode, desktop.EXIT_HDMI)
        self.assertIn("HDMI", r.stderr)
        self.assertNotIn("systemd-run", calls)

    def test_pause_refused_without_lightdm(self):
        self.put(os.path.join(self.tmp, "dm"), "gdm.service\n")
        r, calls = self.helper("pause")
        self.assertEqual(r.returncode, desktop.EXIT_NOTHING)
        self.assertNotIn("systemd-run", calls)
        self.put(os.path.join(self.tmp, "dm"), "lightdm.service\n")
        self.unit("lightdm.service", "failed")
        r, calls = self.helper("pause")
        self.assertEqual(r.returncode, desktop.EXIT_NOTHING)
        self.assertIn("(inactive)", r.stderr)
        self.assertNotIn("systemd-run", calls)

    def test_pause_refused_without_systemd(self):
        os.rmdir(os.path.join(self.tmp, "run", "systemd", "system"))
        r, calls = self.helper("pause")
        self.assertEqual(r.returncode, desktop.EXIT_NOTHING)
        self.assertNotIn("systemd-run", calls)

    def test_pause_refused_when_paused(self):
        self.unit("airkeys-zero-desktop-pause.service", "active")
        r, calls = self.helper("pause")
        self.assertEqual(r.returncode, desktop.EXIT_BUSY)
        self.assertNotIn("systemd-run", calls)

    def test_pause_lock_busy(self):
        self.tool("flock", "exit 1")
        r, calls = self.helper("pause")
        self.assertEqual(r.returncode, 1)
        self.assertIn("still running", r.stderr)
        self.assertEqual(calls, [])

    def test_more_units_only_those_running(self):
        # The list can grow: a listed unit is stopped (and started again)
        # only if it was running, and the display manager must be.
        units = "lightdm.service example-extra.service other-extra.service"
        self.unit("example-extra.service", "active")
        r, calls = self.helper("pause", units=units)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.run_args(), self.expected("lightdm.service example-extra.service"))

    def test_display_manager_must_be_in_the_list(self):
        self.unit("example-extra.service", "active")
        r, calls = self.helper("pause", units="example-extra.service")
        self.assertEqual(r.returncode, desktop.EXIT_NOTHING)
        self.assertNotIn("systemd-run", calls)

    # ----------------------------------------------------------------- hold
    def test_hold_outside_the_unit(self):
        for lines in (("0::/user.slice/user-1000.slice/session-3.scope",),
                      ("0::/system.slice/airkeys-zero-desktop-pause.service.d",),
                      ("0::/system.slice/other.service",),
                      ("0::/system.slice/x-airkeys-zero-desktop-pause.service",),
                      ("0::/system.slice/airkeys-zero-desktop-pause.service/extra",),
                      ("0::/user.slice/airkeys-zero-desktop-pause.service/x",)):
            self.cgroups(*lines)
            r, calls = self.helper("hold", stdin="anything\n")
            self.assertEqual(r.returncode, 2, lines)
            self.assertEqual(r.stdout, "")
            self.assertIn("only for the airkeys-zero-desktop-pause.service unit", r.stderr)
        os.remove(self.cgroup)
        r, calls = self.helper("hold")
        self.assertEqual(r.returncode, 2)

    def test_hold_in_the_unit(self):
        # Prints "paused", then waits for the end of its input (here at once).
        for lines in (("0::/system.slice/airkeys-zero-desktop-pause.service",),
                      ("0::/docker/fd7f/system.slice/airkeys-zero-desktop-pause.service",),
                      ("12:pids:/system.slice/airkeys-zero-desktop-pause.service",
                       "1:name=systemd:/system.slice/airkeys-zero-desktop-pause.service")):
            self.cgroups(*lines)
            self.uid(61234)                 # DynamicUser: hold needs no root
            r, calls = self.helper("hold", stdin="stray line\n")
            self.assertEqual((r.returncode, r.stdout), (0, "paused\n"), r.stderr)
            self.assertEqual(calls, [])

    # --------------------------------------------------------------- resume
    def test_resume(self):
        self.unit("airkeys-zero-desktop-pause.service", "active")
        r, calls = self.helper("resume")
        self.assertEqual((r.returncode, r.stdout), (0, "resumed\n"), r.stderr)
        self.assertIn("systemctl stop airkeys-zero-desktop-pause.service", calls)
        self.assertFalse([c for c in calls if "lightdm" in c and "show" not in c])

    def test_resume_when_not_paused(self):
        r, calls = self.helper("resume")
        self.assertEqual((r.returncode, r.stdout), (0, "not paused\n"))
        self.assertFalse([c for c in calls if c.startswith("systemctl stop")])

    def test_resume_needs_root(self):
        self.uid(1000)
        self.unit("airkeys-zero-desktop-pause.service", "active")
        r, calls = self.helper("resume")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(calls, [])

    def test_resume_failing(self):
        self.unit("airkeys-zero-desktop-pause.service", "active")
        self.put(os.path.join(self.tmp, "systemctl.rc"), "1\n")
        r, calls = self.helper("resume")
        self.assertEqual(r.returncode, 1)
        self.assertIn("journalctl -u airkeys-zero-desktop-pause.service", r.stderr)


# ============================================== the client: what can be done
class HdmiTest(unittest.TestCase):
    def setUp(self):
        self.drm = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.drm, True)

    def connector(self, name, state):
        os.makedirs(os.path.join(self.drm, name), exist_ok=True)
        with open(os.path.join(self.drm, name, "status"), "w") as f:
            f.write(state + "\n")

    def test_states(self):
        self.assertFalse(desktop.hdmi_connected(self.drm))
        self.connector("card1-HDMI-A-1", "disconnected")
        self.connector("card1-DSI-1", "connected")           # the built-in LCD
        self.connector("card0-HDMI-A-2", "unknown")
        self.assertFalse(desktop.hdmi_connected(self.drm))
        self.connector("card0-HDMI-A-2", "connected")
        self.assertTrue(desktop.hdmi_connected(self.drm))

    def test_missing_directory(self):
        self.assertFalse(desktop.hdmi_connected(os.path.join(self.drm, "none")))


class RemoteViewerTest(unittest.TestCase):
    HEAD = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid\n"

    def setUp(self):
        self.proc = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.proc, True)
        os.makedirs(os.path.join(self.proc, "net"))

    def table(self, name, *rows):
        with open(os.path.join(self.proc, "net", name), "w") as f:
            f.write(self.HEAD)
            for i, (local, remote, st) in enumerate(rows):
                f.write("  %d: %s %s %s 00000000:00000000 00:00000000 00000000  1000\n"
                        % (i, local, remote, st))

    def test_listening_only(self):
        self.table("tcp", ("00000000:170C", "00000000:0000", "0A"))   # 5900 LISTEN
        self.assertFalse(desktop.remote_viewer(self.proc))

    def test_vnc_viewer_connected(self):
        self.table("tcp", ("00000000:0016", "0A00000A:D431", "01"),   # ssh
                   ("0100A8C0:170C", "0200A8C0:E3A1", "01"))          # 5900 ESTABLISHED
        self.assertTrue(desktop.remote_viewer(self.proc))

    def test_rdp_over_ipv6(self):
        self.table("tcp")
        self.table("tcp6", ("00000000000000000000000001000000:0D3D",
                            "00000000000000000000000001000000:C001", "01"))  # 3389
        self.assertTrue(desktop.remote_viewer(self.proc))

    def test_outgoing_connection_to_a_vnc_port_is_not_a_viewer(self):
        self.table("tcp", ("0100A8C0:C350", "0200A8C0:170C", "01"))
        self.assertFalse(desktop.remote_viewer(self.proc))

    def test_unreadable_or_garbage(self):
        self.assertFalse(desktop.remote_viewer(os.path.join(self.proc, "none")))
        with open(os.path.join(self.proc, "net", "tcp"), "w") as f:
            f.write(self.HEAD + "garbage\n 1: x y 01\n 2: 0:zz 0:0 01\n")
        self.assertFalse(desktop.remote_viewer(self.proc))


class Result:
    def __init__(self, rc, out):
        self.returncode, self.stdout = rc, out


class StatusTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {desktop.TEST_ENV: ""})
        patcher.start()
        self.addCleanup(patcher.stop)

    def status(self, rc=0, out=b"available\n", exists=True, exc=None):
        calls = []

        def run(argv, **kw):
            calls.append((argv, kw))
            if exc:
                raise exc
            return Result(rc, out)
        state = desktop.status(run=run, exists=lambda p: exists)
        return state, calls

    def test_runs_the_helper_without_root(self):
        state, calls = self.status()
        self.assertEqual(state, "available")
        argv, kw = calls[0]
        self.assertEqual(argv, ["/usr/bin/airkeys-zero-desktop", "status"])
        self.assertEqual(kw["env"], {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"})
        self.assertEqual(kw["stdin"], subprocess.DEVNULL)
        self.assertEqual(kw["timeout"], desktop.STATUS_TIMEOUT)

    def test_words(self):
        for word in desktop.STATES:
            self.assertEqual(self.status(out=word.encode() + b"\n")[0], word)

    def test_anything_else_is_unsupported(self):
        self.assertEqual(self.status(out=b"maybe\n")[0], "unsupported")
        self.assertEqual(self.status(out=b"")[0], "unsupported")
        self.assertEqual(self.status(rc=1, out=b"available\n")[0], "unsupported")
        self.assertEqual(self.status(exc=subprocess.TimeoutExpired("x", 5))[0], "unsupported")
        self.assertEqual(self.status(exc=OSError())[0], "unsupported")

    def test_missing_helper(self):
        state, calls = self.status(exists=False)
        self.assertEqual((state, calls), ("missing", []))

    def test_view_remote(self):
        run = lambda argv, **kw: Result(0, b"available\n")      # noqa: E731
        with mock.patch.object(desktop, "remote_viewer", return_value=True):
            self.assertEqual(desktop.view(run=run, exists=lambda p: True), "remote")
        with mock.patch.object(desktop, "remote_viewer", return_value=False):
            self.assertEqual(desktop.view(run=run, exists=lambda p: True), "available")
        hdmi = lambda argv, **kw: Result(0, b"hdmi\n")          # noqa: E731
        with mock.patch.object(desktop, "remote_viewer", return_value=True):
            self.assertEqual(desktop.view(run=hdmi, exists=lambda p: True), "hdmi")

    def test_test_mode_never_runs_anything(self):
        def run(*a, **kw):
            raise AssertionError("ran the helper")
        for value, want in (("hdmi", "hdmi"), ("available", "available"),
                            ("password", "available"), ("missing", "missing")):
            with mock.patch.dict(os.environ, {desktop.TEST_ENV: value}):
                self.assertEqual(desktop.status(run=run), want)
                self.assertEqual(desktop.view(run=run), want)
        with mock.patch.dict(os.environ, {desktop.TEST_ENV: "bogus"}):
            self.assertEqual(desktop.status(run=lambda a, **k: Result(0, b"inactive\n"),
                                            exists=lambda p: True), "inactive")


# =========================================================== the client: pause
class FakeStdin:
    def __init__(self, on_close=None):
        self.data, self.closed, self.on_close = b"", False, on_close

    def write(self, b):
        if self.closed:
            raise ValueError("closed")
        self.data += b
        return len(b)

    def flush(self):
        if self.closed:
            raise ValueError("closed")

    def close(self):
        if not self.closed:
            self.closed = True
            if self.on_close:
                self.on_close()


class FakeProc:
    """sudo as seen by the client: real pipes for its output (fed by the
    test), a recorded stdin, and an exit the test decides."""

    def __init__(self, argv, end_on_close=True):
        self.argv, self.pid, self.returncode = argv, 4242, None
        r, w = os.pipe()
        self.stdout, self._out = os.fdopen(r, "rb"), os.fdopen(w, "wb", buffering=0)
        r, w = os.pipe()
        self.stderr, self._err = os.fdopen(r, "rb"), os.fdopen(w, "wb", buffering=0)
        self._exited = threading.Event()
        # Closing the pipe ends the pause: systemd restarts LightDM and sudo exits 0.
        self.stdin = FakeStdin(on_close=(lambda: self.exit(0)) if end_on_close else None)

    def say(self, line):
        self._out.write(line.encode() + b"\n")

    def complain(self, line):
        self._err.write(line.encode() + b"\n")

    def exit(self, rc):
        if self._exited.is_set():
            return
        self.returncode = rc
        for f in (self._out, self._err):
            try:
                f.close()
            except OSError:
                pass
        self._exited.set()

    def wait(self, timeout=None):
        if not self._exited.wait(timeout):
            raise subprocess.TimeoutExpired("sudo", timeout)
        return self.returncode

    def cleanup(self):
        self.exit(-9)
        for f in (self.stdout, self.stderr):
            try:
                f.close()
            except OSError:
                pass


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class PauseTest(unittest.TestCase):

    def setUp(self):
        self.procs, self.spawns, self.kills = [], [], []
        self.clock = Clock()
        self.end_on_close = True
        self.hdmi_reads = []
        self.hdmi_state = False

    def tearDown(self):
        for p in self.procs:
            p.cleanup()

    def popen(self, argv, **kw):
        self.spawns.append((argv, kw))
        p = FakeProc(argv, self.end_on_close)
        self.procs.append(p)
        return p

    def hdmi(self):
        self.hdmi_reads.append(self.clock.now)
        return self.hdmi_state

    def pause(self, **kw):
        return desktop.DesktopPause(popen=self.popen, exists=lambda p: True, clock=self.clock,
                                    kill=lambda proc, sig: self.kills.append(sig),
                                    hdmi=self.hdmi, test="", **kw)

    def until(self, pause, seconds=3.0):
        """The next event (the reader threads need a moment)."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            event = pause.poll()
            if event:
                return event
            time.sleep(0.005)
        return None

    # ---------------------------------------------------------------- start
    def test_sudo_without_password(self):
        p = self.pause()
        self.assertTrue(p.start())
        self.assertEqual(p.state, "starting")
        self.assertTrue(p.active)
        argv, kw = self.spawns[0]
        self.assertEqual(argv, ["/usr/bin/sudo", "-n", "/usr/bin/airkeys-zero-desktop", "pause"])
        self.assertEqual(kw["env"], {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"})
        self.assertTrue(kw["start_new_session"])
        self.assertTrue(kw["close_fds"])
        self.assertEqual((kw["stdin"], kw["stdout"], kw["stderr"]), (subprocess.PIPE,) * 3)
        self.assertEqual(self.procs[0].stdin.data, b"")     # nothing written
        self.assertFalse(self.procs[0].stdin.closed)        # the pipe stays open

    def test_paused_then_resumed(self):
        p = self.pause()
        p.start()
        self.assertIsNone(p.poll())
        self.procs[0].say("paused")
        self.assertEqual(self.until(p), "paused")
        self.assertEqual(p.state, "paused")
        self.assertIsNone(p.poll())
        p.end()                                 # never blocks
        self.assertEqual(p.state, "ending")
        self.assertFalse(p.active)
        self.assertTrue(self.procs[0].stdin.closed)
        self.assertEqual(self.until(p), "resumed")
        self.assertEqual((p.state, p.result), ("off", "ok"))
        self.assertIsNone(p.poll())
        p.end()                                 # harmless again

    def test_pause_line_from_a_pty(self):
        p = self.pause()
        p.start()
        self.procs[0].say("paused\r")
        self.assertEqual(self.until(p), "paused")

    def test_other_lines_are_not_a_pause(self):
        p = self.pause()
        p.start()
        for line in ("paused now", "not paused", "PAUSED", ""):
            self.procs[0].say(line)
        self.procs[0].exit(1)
        with mock.patch("sys.stderr"):
            self.assertEqual(self.until(p), "failed")
        self.assertEqual(p.result, "error")

    def test_ended_outside(self):
        # The "resume" command, the 2 h limit, the package's removal.
        p = self.pause()
        p.start()
        self.procs[0].say("paused")
        self.assertEqual(self.until(p), "paused")
        self.procs[0].exit(0)
        self.assertEqual(self.until(p), "ended")
        self.assertEqual((p.state, p.result), ("off", "outside"))
        self.assertTrue(self.procs[0].stdin.closed)

    def test_one_event_per_poll(self):
        p = self.pause()
        p.start()
        self.procs[0].say("paused")
        self.procs[0].exit(0)
        time.sleep(0.2)
        self.assertEqual(self.until(p), "paused")
        self.assertEqual(self.until(p), "ended")

    def test_helper_refusals(self):
        for rc, result in ((desktop.EXIT_NOTHING, "unsupported"), (desktop.EXIT_HDMI, "hdmi"),
                           (desktop.EXIT_BUSY, "busy"), (1, "error"), (2, "error")):
            p = self.pause()
            p.start()
            self.procs[-1].complain("airkeys-zero-desktop: something")
            self.procs[-1].exit(rc)
            with mock.patch("sys.stderr"):
                self.assertEqual(self.until(p), "failed", rc)
            self.assertEqual((p.state, p.result), ("off", result), rc)

    def test_sudo_wants_a_password(self):
        p = self.pause()
        p.start()
        self.procs[0].complain("sudo: a password is required")
        self.procs[0].exit(1)
        self.assertEqual(self.until(p), "failed")
        self.assertEqual(p.result, "password")

    def test_sudo_warnings_are_not_verdicts(self):
        p = self.pause()
        p.start()
        self.procs[0].complain("sudo: unable to resolve host cardputer: Name or service not known")
        time.sleep(0.1)
        self.assertFalse(self.procs[0].stdin.closed)
        self.procs[0].say("paused")
        self.assertEqual(self.until(p), "paused")

    def test_password_is_one_line(self):
        p = self.pause()
        self.assertTrue(p.start(Secret("s3cret pass")))
        argv, kw = self.spawns[0]
        self.assertEqual(argv, ["/usr/bin/sudo", "-S", "-k", "-p", "",
                                "/usr/bin/airkeys-zero-desktop", "pause"])
        self.assertEqual(self.procs[0].stdin.data, b"s3cret pass\n")
        self.assertFalse(self.procs[0].stdin.closed)        # the pause lives on this pipe
        self.procs[0].say("paused")
        self.assertEqual(self.until(p), "paused")
        self.assertEqual(self.procs[0].stdin.data, b"s3cret pass\n")

    def test_wrong_password_closes_the_pipe_at_once(self):
        self.end_on_close = False
        p = self.pause()
        p.start("wrong")
        self.procs[0].complain("Sorry, try again.")
        deadline = time.monotonic() + 2.0
        while not self.procs[0].stdin.closed and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertTrue(self.procs[0].stdin.closed)         # never a second attempt
        self.assertEqual(self.procs[0].stdin.data, b"wrong\n")
        self.procs[0].complain("sudo: no password was provided")
        self.procs[0].complain("sudo: 1 incorrect password attempt")
        self.procs[0].exit(1)
        self.assertEqual(self.until(p), "failed")
        self.assertEqual(p.result, "badpass")

    def test_password_still_wanted_is_an_error(self):
        p = self.pause()
        p.start("x")
        self.procs[0].complain("sudo: a password is required")
        self.procs[0].exit(1)
        with mock.patch("sys.stderr"):
            self.assertEqual(self.until(p), "failed")
        self.assertEqual(p.result, "error")                 # never loop on the prompt

    def test_denied_and_expired(self):
        for line, result in (("user is not in the sudoers file.", "denied"),
                             ("sudo: Account or password is expired, reset your password",
                              "expired")):
            p = self.pause()
            p.start()
            self.procs[-1].complain(line)
            self.procs[-1].exit(1)
            with mock.patch("sys.stderr"):
                self.assertEqual(self.until(p), "failed")
            self.assertEqual(p.result, result)

    def test_unusable_passwords(self):
        for value in ("a\nb", "a\rb", "x" * (desktop.MAX_PASSWORD + 1), 42):
            p = self.pause()
            self.assertFalse(p.start(value))
            self.assertEqual((p.state, p.result), ("off", "badpass"))
        self.assertEqual(self.spawns, [])

    def test_secret_is_taken(self):
        s = Secret("pw")
        self.pause().start(s)
        self.assertIsNone(s.value)

    def test_password_never_logged(self):
        p = self.pause()
        with mock.patch("sys.stderr") as err:
            p.start("hunter2-secret")
            self.procs[0].complain("airkeys-zero-desktop: failed somehow")
            self.procs[0].exit(1)
            self.assertEqual(self.until(p), "failed")
        written = "".join(str(c) for c in err.mock_calls)
        self.assertIn("failed somehow", written)
        self.assertNotIn("hunter2", written)
        self.assertNotIn("hunter2", repr(p.__dict__))

    def test_missing(self):
        p = desktop.DesktopPause(popen=self.popen, exists=lambda path: False, test="")
        self.assertFalse(p.start())
        self.assertEqual((p.state, p.result), ("off", "missing"))

        def broken(*a, **kw):
            raise OSError("no sudo")
        p = desktop.DesktopPause(popen=broken, exists=lambda path: True, test="")
        self.assertFalse(p.start())
        self.assertEqual(p.result, "missing")

    def test_one_at_a_time(self):
        p = self.pause()
        p.start()
        self.assertFalse(p.start())
        self.assertEqual(p.result, "busy")
        self.assertEqual(len(self.spawns), 1)

    def test_end_before_paused(self):
        p = self.pause()
        p.start()
        p.end()
        self.assertTrue(self.procs[0].stdin.closed)
        self.assertEqual(self.until(p), "failed")
        self.assertEqual(p.result, "cancelled")

    def test_late_paused_after_end_is_not_reported(self):
        self.end_on_close = False
        p = self.pause()
        p.start()
        p.end()
        self.procs[0].say("paused")
        self.procs[0].exit(0)
        self.assertEqual(self.until(p), "failed")
        self.assertEqual(p.result, "cancelled")

    # -------------------------------------------------------------- timeout
    def test_timeout(self):
        self.end_on_close = False
        p = self.pause()
        p.start()
        self.clock.now += desktop.START_TIMEOUT - 1
        self.assertIsNone(p.poll())
        self.assertEqual(self.kills, [])
        self.clock.now += 2
        self.assertIsNone(p.poll())
        self.assertEqual(self.kills, [signal.SIGTERM])
        self.assertTrue(self.procs[0].stdin.closed)
        self.assertEqual(p.state, "ending")
        self.clock.now += desktop.KILL_GRACE + 0.5
        self.assertIsNone(p.poll())
        self.assertEqual(self.kills, [signal.SIGTERM, getattr(signal, "SIGKILL", signal.SIGTERM)])
        self.procs[0].exit(-9)
        with mock.patch("sys.stderr"):
            self.assertEqual(self.until(p), "failed")
        self.assertEqual(p.result, "timeout")

    def test_timeout_never_waits_for_a_leftover(self):
        self.end_on_close = False
        p = self.pause()
        p.start()
        self.clock.now += desktop.START_TIMEOUT + 1
        p.poll()
        self.clock.now += 2 * desktop.KILL_GRACE + desktop.EXIT_WAIT + 1
        with mock.patch("sys.stderr"):
            self.assertEqual(p.poll(), "failed")
        self.assertEqual((p.state, p.result), ("off", "timeout"))

    def test_a_late_paused_after_the_timeout(self):
        self.end_on_close = False
        p = self.pause()
        p.start()
        self.clock.now += desktop.START_TIMEOUT + 1
        p.poll()
        self.procs[0].say("paused")
        self.procs[0].exit(0)
        with mock.patch("sys.stderr"):
            self.assertEqual(self.until(p), "failed")
        self.assertEqual(p.result, "timeout")

    def test_no_timeout_once_paused(self):
        p = self.pause()
        p.start()
        self.procs[0].say("paused")
        self.until(p)
        self.clock.now += 3 * 3600
        self.assertIsNone(p.poll())
        self.assertEqual(self.kills, [])
        self.assertFalse(self.procs[0].stdin.closed)

    # ----------------------------------------------------------------- HDMI
    def test_hdmi_poll(self):
        p = self.pause()
        self.assertFalse(p.hdmi_plugged())                  # not paused: no read
        p.start()
        self.assertFalse(p.hdmi_plugged())
        self.assertEqual(self.hdmi_reads, [])
        self.procs[0].say("paused")
        self.until(p)
        self.assertFalse(p.hdmi_plugged())
        self.assertFalse(p.hdmi_plugged())                  # at most once a second
        self.assertEqual(len(self.hdmi_reads), 1)
        self.clock.now += desktop.HDMI_POLL
        self.hdmi_state = True
        self.assertTrue(p.hdmi_plugged())
        # The app quits the worker first, then ends the pause.
        self.assertEqual(p.state, "paused")
        p.end()
        self.assertEqual(self.until(p), "resumed")
        self.clock.now += 5
        self.assertFalse(p.hdmi_plugged())

    # ------------------------------------------------------------ test mode
    def test_test_mode(self):
        for value, result in (("hdmi", "hdmi"), ("unsupported", "unsupported"),
                              ("inactive", "unsupported"), ("missing", "missing"),
                              ("paused", "busy"), ("password", "password")):
            p = desktop.DesktopPause(popen=self.boom, test=value)
            self.assertFalse(p.start(), value)
            self.assertEqual(p.result, result)
        p = desktop.DesktopPause(popen=self.boom, test="password")
        self.assertFalse(p.start("x"))
        self.assertEqual(p.result, "badpass")
        p = desktop.DesktopPause(popen=self.boom, test="available", clock=self.clock)
        self.assertTrue(p.start())
        self.assertEqual(p.poll(), "paused")
        p.end()
        self.assertEqual(p.poll(), "resumed")
        self.assertEqual(p.result, "ok")
        p.start()
        p.end()
        self.assertEqual((p.poll(), p.result), ("failed", "cancelled"))

    def test_test_mode_from_the_environment(self):
        with mock.patch.dict(os.environ, {desktop.TEST_ENV: "available"}):
            p = desktop.DesktopPause(popen=self.boom)
        self.assertTrue(p.start())
        self.assertEqual(p.poll(), "paused")

    def boom(self, *a, **kw):
        raise AssertionError("a test run must never run sudo")


class Secret:
    """Like updater.Secret: handed over once."""

    def __init__(self, value):
        self.value = value

    def take(self):
        value, self.value = self.value, None
        return value


# ================================== the client through real pipes (POSIX)
@unittest.skipUnless(POSIX_SH and os.path.isdir("/proc/self/fd"), "needs a POSIX shell and /proc")
class WholeChainTest(unittest.TestCase):
    """DesktopPause -> a fake sudo -> the real helper ("pause", with
    stand-ins for id, flock and systemctl) -> a fake systemd-run that runs
    the real "hold" with the caller's pipes, as systemd-run --pipe does."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        os.makedirs(os.path.join(self.tmp, "run", "systemd", "system"))
        self.log = os.path.join(self.tmp, "log")
        self.cgroup = os.path.join(self.tmp, "cgroup")
        with open(self.cgroup, "w") as f:
            f.write("0::/system.slice/airkeys-zero-desktop-pause.service\n")
        self.sh = shutil.which("sh")
        text = helper_text().replace("\nPATH=/usr/sbin:/usr/bin:/sbin:/bin\n",
                                     "\nPATH=%s:/usr/bin:/bin\n" % self.bin)
        text = (text.replace("/proc/self/cgroup", self.cgroup)
                .replace("/run/", self.tmp + "/run/")
                .replace("/sys/class/drm/", self.tmp + "/sys/class/drm/"))
        self.helper = os.path.join(self.tmp, "airkeys-zero-desktop")
        self.write(self.helper, text)
        self.tool("id", "echo 0")
        self.tool("flock", "exit 0")
        self.tool("systemctl", "\n".join((
            'case "$*" in',
            '"show -p ActiveState --value lightdm.service") echo active ;;',
            '"show -p Id --value display-manager.service") echo lightdm.service ;;',
            '*) echo inactive ;;',
            'esac')))
        # systemd-run: ExecStartPre, then the main process with our stdio,
        # then ExecStopPost (logged, not run: the commands are systemd's).
        self.tool("systemd-run", "\n".join((
            'for a in "$@"; do case "$a" in ExecStartPre=*) echo "$a" >> "%s" ;; esac; done'
            % self.log,
            '"%s" "%s" hold' % (self.sh, self.helper),
            'rc=$?',
            'for a in "$@"; do case "$a" in ExecStopPost=*) echo "$a" >> "%s" ;; esac; done'
            % self.log,
            'exit $rc')))
        # sudo: records its open descriptors, checks a password if given.
        self.sudo = os.path.join(self.tmp, "sudo")
        self.write(self.sudo, "\n".join((
            "#!/bin/sh",
            'for fd in /proc/$$/fd/*; do echo "$(basename $fd) $(readlink $fd)"; done > "%s/fds"'
            % self.tmp,
            'if [ "$1" = -S ]; then',
            '    shift 4',
            '    IFS= read -r pw',
            '    if [ "$pw" != right ]; then',
            '        echo "Sorry, try again." >&2',
            '        IFS= read -r pw',
            '        echo "sudo: no password was provided" >&2',
            '        echo "sudo: 1 incorrect password attempt" >&2',
            '        exit 1',
            '    fi',
            'else',
            '    shift',
            'fi',
            'exec "%s" "$@"' % self.sh)))

    def write(self, path, text):
        with open(path, "w") as f:
            f.write(text if text.endswith("\n") else text + "\n")
        os.chmod(path, 0o755)

    def tool(self, name, body):
        self.write(os.path.join(self.bin, name), "#!/bin/sh\n" + body)

    def pause(self):
        return desktop.DesktopPause(sudo=self.sudo, helper=self.helper, test="")

    def until(self, pause, seconds=10.0):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            event = pause.poll()
            if event:
                return event
            time.sleep(0.01)
        return None

    def logged(self):
        with open(self.log) as f:
            return f.read().splitlines()

    def test_pause_and_resume(self):
        p = self.pause()
        self.addCleanup(p.end)
        self.assertTrue(p.start())
        self.assertEqual(self.until(p), "paused")
        self.assertEqual(self.logged(), ["ExecStartPre=+/usr/bin/systemctl stop lightdm.service"])
        # The pipe's write end lives only in the app: never in sudo (nor,
        # through it, in the unit), and never inheritable by other children.
        self.assertFalse(os.get_inheritable(p.run.proc.stdin.fileno()))
        with open(os.path.join(self.tmp, "fds")) as f:
            fds = dict(l.split(" ", 1) for l in f.read().splitlines())
        pipe = fds["0"]
        self.assertEqual([fd for fd, target in fds.items() if target == pipe], ["0"])
        p.end()
        self.assertEqual(self.until(p), "resumed")
        self.assertEqual(self.logged()[1:], [
            "ExecStopPost=-+/usr/bin/systemctl reset-failed lightdm.service",
            "ExecStopPost=-+/usr/bin/systemctl --no-block start lightdm.service"])

    def test_with_a_password(self):
        p = self.pause()
        self.addCleanup(p.end)
        self.assertTrue(p.start("right"))
        self.assertEqual(self.until(p), "paused")
        p.end()
        self.assertEqual(self.until(p), "resumed")

    def test_wrong_password_fails_at_once(self):
        p = self.pause()
        begin = time.monotonic()
        self.assertTrue(p.start("wrong"))
        self.assertEqual(self.until(p), "failed")
        self.assertLess(time.monotonic() - begin, 3.0)
        self.assertEqual(p.result, "badpass")
        self.assertFalse(os.path.exists(self.log))          # nothing was stopped

    def test_refused_with_hdmi(self):
        os.makedirs(os.path.join(self.tmp, "sys", "class", "drm", "card1-HDMI-A-1"))
        with open(os.path.join(self.tmp, "sys", "class", "drm", "card1-HDMI-A-1", "status"),
                  "w") as f:
            f.write("connected\n")
        p = self.pause()
        self.assertTrue(p.start())
        with mock.patch("sys.stderr"):
            self.assertEqual(self.until(p), "failed")
        self.assertEqual(p.result, "hdmi")

    def test_app_killed(self):
        # The kernel closes the pipe of a killed app: here, a child that
        # starts the pause and is SIGKILLed while it is paused.
        code = "\n".join((
            "import sys, time",
            "sys.path.insert(0, %r)" % os.path.abspath(ROOT),
            "from airkeys import desktop",
            "p = desktop.DesktopPause(sudo=%r, helper=%r, test='')" % (self.sudo, self.helper),
            "p.start()",
            "while p.poll() != 'paused': time.sleep(0.01)",
            "print('paused', flush=True)",
            "time.sleep(60)"))
        child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE)
        self.addCleanup(child.stdout.close)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        self.assertEqual(child.stdout.readline(), b"paused\n")
        child.kill()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and len(self.logged()) < 3:
            time.sleep(0.02)
        self.assertEqual(self.logged()[1:], [
            "ExecStopPost=-+/usr/bin/systemctl reset-failed lightdm.service",
            "ExecStopPost=-+/usr/bin/systemctl --no-block start lightdm.service"])


if __name__ == "__main__":
    unittest.main()
