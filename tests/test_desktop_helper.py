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
# running units of the helper's fixed list: today only LightDM. By hand
# ("pause") it ends after RuntimeMaxSec at most; AirKeys' "pause alive" has
# no time limit (hold's sign-of-life wait instead): see HelperRunTest.expected.
PAUSE_ARGV = [
    "--quiet", "--wait", "--pipe", "--collect", "--unit=airkeys-zero-desktop-pause.service",
    "--description=AirKeys Zero: desktop paused for voice dictation",
    "-p", "TimeoutStartSec=20",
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

# "pause extra": the other packages' services it may also stop, in this
# order (exactly these, ever), and the ones it must never stop, whatever
# runs: Bluetooth audio (its restart can freeze the radio chip while a PC is
# connected), the microphone's audio stack, the network, remote access, the
# launcher AirKeys runs in, Desk Mode's own desktop, and the system's basics.
EXTRA_UNITS = ["raspyjack-webui.service", "raspyjack-device.service", "caddy.service",
               "cz-desk-mode.service", "lldpd.service"]
NEVER_UNITS = ["bluealsa.service", "bluealsa-aplay.service", "pipewire.service",
               "pipewire-pulse.service", "pipewire.socket", "wireplumber.service",
               "filter-chain.service", "rtkit-daemon.service", "mpris-proxy.service",
               "NetworkManager.service", "ssh.service", "sshd.service", "avahi-daemon.service",
               "APPLaunch.service", "cz-desk-mode-desktop.service", "bluetooth.service",
               "airkeys-zero.service", "airkeys-zero-coex.service", "dbus.service",
               "systemd-logind.service", "wpa_supplicant.service"]
NEVER_WORDS = re.compile(r"bluealsa|pipewire|wireplumber|filter-chain|rtkit|mpris|networkmanager"
                         r"|\bssh|avahi|applaunch|desk-mode-desktop|bluetooth|airkeys-zero\.service"
                         r"|airkeys-zero-coex|dbus|logind|wpa_supplicant", re.I)


def extra_argv(units):
    """The lines "pause extra" adds for these running extra units (in the
    order of the list): each stopped after LightDM, waited for at most 4 s;
    started again after LightDM's restart in the reverse order, each waited
    for at most 10 s and tried once more; ExecStopPost commands get 20 s."""
    out = []
    for u in units:
        out += ["-p", "ExecStartPre=-+/usr/bin/timeout --verbose 4 /usr/bin/systemctl stop " + u]
    for u in reversed(units):
        out += ["-p", "ExecStopPost=-+/usr/bin/timeout --verbose 10 /usr/bin/systemctl start " + u,
                "-p", "ExecStopPost=-+/usr/bin/systemctl reset-failed " + u,
                "-p", "ExecStopPost=-+/usr/bin/timeout --verbose 10 /usr/bin/systemctl start " + u]
    if units:
        out += ["-p", "TimeoutStopSec=20"]
    return out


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


class Model:
    """What systemd 257 does with the pause unit's Exec lines, as far as
    these tests need (each rule checked against the real one in a
    container): ExecStartPre lines run in order, and one that fails without
    "-" ends the start; then "hold" runs (paused) until the pipe closes,
    however it closes; then every ExecStopPost line runs in order, a failure
    with "-" only logged. Each line has its own time limit, and "timeout N"
    running out ends only the wait: systemd's job goes on (here: done)."""

    def __init__(self, running, fail_stop=(), slow_stop=(), fail_start=None):
        self.state = {u: "active" for u in running}
        self.fail_stop, self.slow_stop = set(fail_stop), set(slow_stop)
        self.fail_start = dict(fail_start or {})
        self.stops, self.starts, self.paused = [], [], None

    def active(self):
        return sorted(u for u, s in self.state.items() if s == "active")

    def run_unit(self, args):
        props = [args[i + 1].split("=", 1) for i, a in enumerate(args) if a == "-p"]
        self.paused = True
        for key, line in props:
            if key == "ExecStartPre" and not self.line(line):
                self.paused = False
                break
        for key, line in props:
            if key == "ExecStopPost":
                self.line(line)

    def line(self, line):
        """One Exec line: does it count as a success?"""
        prefix = re.match(r"[-+]*", line).group()
        words = line[len(prefix):].split()
        limited = words[0] == "/usr/bin/timeout"
        if limited:
            assert words[1] == "--verbose" and words[2].isdigit(), line
            words = words[3:]
        assert words[0] == "/usr/bin/systemctl" and "+" in prefix, line     # as root
        no_block = words[1] == "--no-block"
        verb, units = words[2 if no_block else 1], words[3 if no_block else 2:]
        ok = True
        for u in units:
            ok = getattr(self, verb.replace("-", "_"))(u, limited) and ok
        return ok or no_block or "-" in prefix

    def stop(self, u, limited):
        self.stops.append(u)
        if u in self.fail_stop:
            return False
        if u in self.slow_stop and not limited:
            return False                # systemd's own limit: the start fails
        self.state[u] = "inactive"      # (a slow one only later)
        return u not in self.slow_stop  # timeout's 124

    def reset_failed(self, u, limited):
        if self.state.get(u) == "failed":
            self.state[u] = "inactive"
        return True

    def start(self, u, limited):
        if self.state.get(u) == "active":
            return True                 # nothing to do
        self.starts.append(u)
        if self.fail_start.get(u):
            self.fail_start[u] -= 1
            self.state[u] = "failed"
            return False
        self.state[u] = "active"
        return True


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
        # "extra" (other apps pause too): one fixed word, before "paused".
        self.assertIn('[ -n "$extra" ] && echo %s\n' % desktop.EXTRA_LINE, branch("pause"))
        self.assertEqual(desktop.EXTRA_LINE, "extra")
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

    def test_extra_units_are_exactly_these(self):
        # Exactly the five, in this order (RaspyJack's web UI before its
        # device service), one constant set once, and the client's copy agrees.
        self.assertEqual(helper_value("EXTRA_UNITS").split(), EXTRA_UNITS)
        self.assertEqual(helper_text().count("\nEXTRA_UNITS="), 1)
        self.assertEqual(list(desktop.EXTRA_UNITS), EXTRA_UNITS)
        self.assertEqual(desktop.EXTRA, "extra")
        for name in EXTRA_UNITS:
            self.assertRegex(name, r"^[a-z0-9-]+\.service$")       # no template, no glob
        self.assertFalse(set(EXTRA_UNITS) & set(helper_value("UNITS").split()))

    def test_dependents_are_read_from_every_property_that_stops_them(self):
        # systemd stops a unit's Requires=, Requisite=, BindsTo= and PartOf=
        # dependents with it, and what its PropagatesStopTo= names.
        self.assertEqual(helper_value("STOPS_WITH").split(),
                         ["-p", "RequiredBy", "-p", "RequisiteOf", "-p", "BoundBy",
                          "-p", "ConsistsOf", "-p", "PropagatesStopTo"])

    def test_never_list_is_out_of_reach(self):
        # None of them is in either list, and no line of code names one: the
        # helper has no way to stop them.
        lists = helper_value("UNITS").split() + helper_value("EXTRA_UNITS").split()
        for name in NEVER_UNITS:
            self.assertNotIn(name, lists)
        for name in lists:
            self.assertIsNone(NEVER_WORDS.search(name), name)
        code = "\n".join(code_lines(helper_text()))
        self.assertIsNone(NEVER_WORDS.search(code), NEVER_WORDS.search(code))
        # Every systemctl it runs itself only reads, but for "resume", which
        # stops only its own unit; all other stops and starts are in the
        # unit's Exec lines, built from the two lists.
        runs = [l for l in code_lines(helper_text()) if re.match(r"(\S+=\$\()?systemctl ", l)
                or "/usr/bin/systemctl" in l]
        for line in runs:
            self.assertRegex(line, r'systemctl (show -p (ActiveState|LoadState|Id) --value '
                                   r'|show \$STOPS_WITH --value '
                                   r'|stop "\$UNIT"|stop \$stop"|reset-failed \$stop"'
                                   r'|--no-block start \$stop"|stop \$u"|start \$u"'
                                   r'|reset-failed \$u")', line)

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
        for word in ("eval", "$*", "${1", "${2", "source ", "sh -c", "bash"):
            self.assertNotIn(word, code, word)
        # The arguments are only ever compared: the action in the top-level
        # case, and the fixed words "extra" and "alive" (unit_state's and
        # unit_load's $1 is always one of the constants).
        uses = [l for l in code_lines(text)
                if '"$1"' in l or '"$2"' in l or '"$3"' in l or "$#" in l]
        self.assertEqual(sorted(uses), sorted([
            'systemctl show -p ActiveState --value "$1" 2>/dev/null',   # unit_state(): a constant
            'systemctl show -p LoadState --value "$1" 2>/dev/null',     # unit_load(): a constant
            'deps=$(systemctl show $STOPS_WITH --value "$1" 2>/dev/null)',  # stop_spreads(): one
            'case $# in',
            'if [ "$1" = pause ] && [ "$2" = extra ]; then',
            'elif [ "$1" = pause ] || [ "$1" = hold ]; then',
            '[ "$2" = alive ] || usage',
            '[ "$1" = pause ] && [ "$2" = extra ] && [ "$3" = alive ] || usage',
            'case "$1" in']))
        # hold's one optional word is a constant too.
        self.assertEqual(re.findall(r"^\s*alive=(.*)$", text, re.M), ["", "alive"])
        # "$@" only after the caller's words were dropped ("set --"), in
        # pause, where it holds the unit's extra lines, built from constants.
        self.assertNotIn("$@", code.replace(branch("pause"), ""))
        body = code_lines(branch("pause"))
        at = [i for i, l in enumerate(body) if "$@" in l]
        self.assertEqual(len(at), 4, at)
        self.assertGreater(min(at), body.index("set --"))
        self.assertEqual([l for l in code_lines(text) if re.search(r"\bset -", l)
                          and not l.startswith('set -- "$@"')],
                         ["set -u", "set --", 'set -- -p RuntimeMaxSec="$MAX_SECONDS"',
                          '[ -n "$extra" ] && set -- "$@" -p TimeoutStopSec="$EXTRA_POST_LIMIT"'])
        for i in at[:-1]:
            self.assertRegex(body[i], r'^(\[ -n "\$extra" \] && )?set -- "\$@" (-p |\\$)')
        self.assertEqual(body[at[-1]], '"$@" \\')       # into systemd-run, before "hold"
        self.assertEqual(body[at[-1] + 1], "/usr/bin/airkeys-zero-desktop hold $alive")

    def test_pause_runs_fixed_absolute_commands(self):
        body = branch("pause")
        self.assertIn("exec systemd-run --quiet --wait --pipe --collect", body)
        self.assertIn("/usr/bin/airkeys-zero-desktop hold $alive", body)
        lines = re.findall(r'-p (Exec\w+)="([^"]*)"', body)
        self.assertEqual(len(lines), 7)
        for kind, line in lines:
            # Absolute, from systemd's and coreutils' own packages: the
            # restore never depends on this package's files.
            self.assertRegex(line, r"^-?\+/usr/bin/systemctl (stop|reset-failed|--no-block start) "
                                   r"\$stop$|^-\+(/usr/bin/timeout --verbose \$EXTRA_(STOP|START)_WAIT )?"
                                   r"/usr/bin/systemctl (stop|start|reset-failed) \$u$")
            # Only LightDM's own stop may fail the pause; an extra unit's
            # stop or start that fails is only reported.
            if "$u" in line:
                self.assertTrue(line.startswith("-+"), line)
                self.assertEqual("stop" in line, kind == "ExecStartPre", line)
        self.assertIn("exec 9>&-", body)                    # the lock is not held while paused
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

    def test_extra_limits_end_before_the_app_gives_up(self):
        # systemd's TimeoutStartSec= and TimeoutStopSec= apply to each Exec
        # command on its own (systemd 257, checked in a container). With
        # "extra", up to five more stops come after LightDM's, each one
        # waited for at most EXTRA_STOP_WAIT s; the app waits that much more
        # (plus a second each to run them), so it still learns the outcome.
        stop_wait = int(helper_value("EXTRA_STOP_WAIT"))
        n = len(helper_value("EXTRA_UNITS").split())
        self.assertEqual(stop_wait, desktop.HELPER_EXTRA_STOP_WAIT)
        self.assertEqual(n, len(desktop.EXTRA_UNITS))
        self.assertEqual(desktop.EXTRA_TIMEOUT, n * (stop_wait + 1))
        self.assertLessEqual(desktop.HELPER_LOCK_WAIT + desktop.HELPER_START_TIMEOUT
                             + n * (stop_wait + 1) + 5,
                             desktop.START_TIMEOUT + desktop.EXTRA_TIMEOUT)
        # timeout ends each wait before systemd's own limit would fail the
        # whole pause ("-" does not cover a command that runs out of time).
        self.assertLess(stop_wait, desktop.HELPER_START_TIMEOUT)
        # The same when it ends: each start attempt ends before the unit's
        # TimeoutStopSec, so no restart after it is ever skipped.
        start_wait, post = int(helper_value("EXTRA_START_WAIT")), int(helper_value("EXTRA_POST_LIMIT"))
        self.assertLessEqual(start_wait + 5, post)
        body = branch("pause")
        self.assertIn('-p TimeoutStopSec="$EXTRA_POST_LIMIT"', body)
        self.assertEqual(body.count("$EXTRA_STOP_WAIT "), 1)
        self.assertEqual(body.count("$EXTRA_START_WAIT "), 2)

    def test_hold_checks_its_unit_first(self):
        lines = code_lines(branch("hold"))
        self.assertEqual(lines[0], 'in_unit || fail 2 "hold is only for the $UNIT unit"')
        self.assertEqual(lines[1:], ["echo paused", '[ "$ALIVE" = yes ] && alive_wait',
                                     "exec cat >/dev/null"])

    def test_no_time_limit_for_airkeys_only_its_sign_of_life(self):
        # AirKeys keeps its pause until it closes, however long that is:
        # never RuntimeMaxSec for "alive", only for a pause run by hand. The
        # sign of life comes every desktop.ALIVE_EVERY s; the helper waits
        # for it ten times as long.
        self.assertEqual(int(helper_value("ALIVE_SECONDS")), desktop.HELPER_ALIVE_SECONDS)
        self.assertGreaterEqual(desktop.HELPER_ALIVE_SECONDS, 5 * desktop.ALIVE_EVERY)
        self.assertEqual(desktop.HELPER_ALIVE_SECONDS, 300)     # "about 5 minutes" in the docs
        self.assertEqual(int(helper_value("MAX_SECONDS")), 7200)
        body = "\n".join(code_lines(branch("pause")))
        self.assertEqual(body.count("RuntimeMaxSec"), 1)
        self.assertNotIn("RuntimeMaxSec", body.split("exec systemd-run", 1)[1])
        self.assertEqual(desktop.ALIVE, "alive")
        self.assertEqual(desktop.ALIVE_BYTE, b"\n")
        # The wait itself: coreutils' timeout and head only, and every way
        # it ends is the end of the pause (the shell exits).
        wait = helper_text().split("alive_wait() {", 1)[1].split("\n}\n", 1)[0]
        self.assertIn('got=$(timeout "$ALIVE_SECONDS" head -c 1; echo ".$?")', wait)
        self.assertEqual(re.findall(r"^\s*(\S+)\)", wait, re.M), ["?.0", ".0", ".124", "*"])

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
        self.loads = os.path.join(self.tmp, "loads")       # <unit>: its LoadState
        os.makedirs(self.loads)
        self.tool("systemctl", "\n".join((
            'echo "systemctl $*" >> "%s"' % self.log,
            'case "$*" in',
            '"show -p ActiveState --value "*) cat "%s/$5" 2>/dev/null || echo inactive ;;'
            % self.units,
            # Installed ("loaded") when it has a state here, unless told otherwise.
            '"show -p LoadState --value "*) cat "%s/$5" 2>/dev/null ||' % self.loads,
            '    { [ -e "%s/$5" ] && echo loaded || echo not-found; } ;;' % self.units,
            '"show -p Id --value display-manager.service") cat "%s/dm" ;;' % self.tmp,
            # Who goes down with a unit (deps/<unit>: their names, one per line).
            '"show -p RequiredBy "*) for a; do u=$a; done; cat "%s/deps/$u" 2>/dev/null ;;'
            % self.tmp,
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

    def load(self, name, state):
        self.put(os.path.join(self.loads, name), state + "\n")

    def hdmi(self, connector, state):
        self.put(os.path.join(self.tmp, "sys", "class", "drm", connector, "status"), state + "\n")

    def depends(self, unit, *dependents):
        """systemd would stop these together with unit."""
        self.put(os.path.join(self.tmp, "deps", unit), "".join(d + "\n" for d in dependents))

    def cgroups(self, *lines):
        self.put(self.cgroup, "".join(l + "\n" for l in lines))

    def script(self, units=None, alive_seconds=None):
        text = helper_text()
        if alive_seconds is not None:
            # (The tests' own copy, as for UNITS: the helper takes no value
            # from its caller.)
            text = text.replace("\nALIVE_SECONDS=300\n", "\nALIVE_SECONDS=%d\n" % alive_seconds)
        text = text.replace("\nPATH=/usr/sbin:/usr/bin:/sbin:/bin\n",
                            "\nPATH=%s:/usr/bin:/bin\n" % self.bin)
        text = (text.replace("/proc/self/cgroup", self.cgroup)
                .replace("/run/", self.tmp + "/run/")
                .replace("/sys/class/drm/", self.tmp + "/sys/class/drm/"))
        if units is not None:
            text = text.replace('\nUNITS="lightdm.service"\n', '\nUNITS="%s"\n' % units)
        return text

    def helper(self, *args, units=None, stdin="", shell="sh"):
        for path in (self.log, self.args):
            if os.path.exists(path):
                os.remove(path)
        r = subprocess.run([shutil.which(shell), "-c", self.script(units), "airkeys-zero-desktop"]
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

    def expected(self, stop="lightdm.service", alive=False):
        """systemd-run's arguments: AirKeys' "pause alive" with no time
        limit and hold's "alive"; a pause by hand with RuntimeMaxSec (first
        of the lines built after the checks), and a plain hold."""
        argv = [a % {"stop": stop} if "%(stop)s" in a else a for a in PAUSE_ARGV]
        if alive:
            return argv + ["alive"]
        return argv[:-2] + ["-p", "RuntimeMaxSec=7200"] + argv[-2:]

    # ---------------------------------------------------------------- usage
    def test_usage(self):
        for args in ((), ("pause", "now"), ("status", "pause"), ("stop",), ("",), ("PAUSE",),
                     ("pause; touch %s/x" % self.tmp,), ("$(touch %s/x)" % self.tmp,),
                     ("--help",), ("hold extra",),
                     # "extra" is one fixed word, only after "pause".
                     ("extra",), ("extra", "pause"), ("pause", "extra", "extra"),
                     ("pause", "EXTRA"), ("pause", "extra "), ("pause", ""), ("pause extra",),
                     ("pause", "extra; touch %s/x" % self.tmp), ("pause", "$(touch %s/x)" % self.tmp),
                     ("pause", "caddy.service"), ("pause", "bluealsa.service"),
                     ("pause", "--extra"), ("resume", "extra"), ("status", "extra"),
                     ("hold", "extra"),
                     # "alive" too: one fixed word, last, after "pause" or "hold".
                     ("alive",), ("alive", "pause"), ("pause", "alive", "extra"),
                     ("pause", "alive", "alive"), ("pause", "ALIVE"), ("pause", "alive "),
                     ("pause alive",), ("pause", "extra", "alive", "x"),
                     ("pause", "extra", "x"), ("pause", "x", "alive"), ("hold", "alive", "x"),
                     ("hold", "extra", "alive"), ("resume", "alive"), ("status", "alive"),
                     ("pause", "alive; touch %s/x" % self.tmp)):
            r, calls = self.helper(*args)
            self.assertEqual(r.returncode, 2, args)
            self.assertIn("usage: airkeys-zero-desktop pause [extra] [alive]|resume|status",
                          r.stderr)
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

    def test_pause_alive_has_no_time_limit(self):
        # AirKeys' pause: the same unit and checks, no RuntimeMaxSec, and
        # hold waits for the sign of life ("alive", a fixed word).
        r, calls = self.helper("pause", "alive")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        self.assertEqual(self.run_args(), self.expected(alive=True))
        self.assertFalse([a for a in self.run_args() if "RuntimeMaxSec" in a])
        self.extras()
        r, calls = self.helper("pause", "extra", "alive")
        self.assertEqual((r.returncode, r.stdout), (0, "extra\n"))
        alive = self.expected(alive=True)
        self.assertEqual(self.run_args(), alive[:-3] + extra_argv(EXTRA_UNITS) + alive[-3:])
        # Every refusal stays.
        self.hdmi("card1-HDMI-A-2", "connected")
        r, calls = self.helper("pause", "alive")
        self.assertEqual(r.returncode, desktop.EXIT_HDMI)
        self.assertNotIn("systemd-run", calls)
        self.uid(1000)
        r, calls = self.helper("pause", "extra", "alive")
        self.assertEqual((r.returncode, calls), (1, []))

    def test_pause_by_hand_keeps_its_time_limit(self):
        for args in (("pause",), ("pause", "extra")):
            r, calls = self.helper(*args)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("RuntimeMaxSec=7200", self.run_args())
            self.assertEqual(self.run_args()[-1], "hold")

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

    # ---------------------------------------------------------- pause extra
    def extras(self, state="active"):
        for u in EXTRA_UNITS:
            self.unit(u, state)

    def test_pause_extra(self):
        # All five installed and running: LightDM exactly as for "pause",
        # then each extra one stopped on its own, in the fixed order, and
        # started again in the reverse order after LightDM.
        self.extras()
        r, calls = self.helper("pause", "extra")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "extra\n", ""))
        self.assertEqual(self.run_args(), self.expected()[:-2] + extra_argv(EXTRA_UNITS)
                         + self.expected()[-2:])
        self.assertFalse([c for c in calls if c.startswith("systemctl stop")], calls)
        self.assertEqual(calls[-1], "systemd-run")
        self.assertNotIn("fd9 open", calls)

    def test_pause_extra_order(self):
        self.extras()
        self.helper("pause", "extra")
        args = self.run_args()
        stops = [a.split()[-1] for a in args if a.startswith("ExecStartPre=")]
        starts = [a.split()[-1] for a in args if a.startswith("ExecStopPost=") and " start " in a]
        self.assertEqual(stops, ["lightdm.service"] + EXTRA_UNITS)
        self.assertLess(stops.index("raspyjack-webui.service"),
                        stops.index("raspyjack-device.service"))
        # LightDM's restart never waits for another package's service.
        self.assertEqual(starts[0], "lightdm.service")
        once = [u for i, u in enumerate(starts[1:]) if i % 2 == 0]
        self.assertEqual(once, EXTRA_UNITS[::-1])
        self.assertEqual(starts[1:], [u for u in EXTRA_UNITS[::-1] for _ in (1, 2)])

    def test_pause_extra_only_installed_and_running(self):
        # Not installed, installed but stopped, failed, still starting,
        # masked, or running without its unit file any more: skipped
        # silently; only caddy is running and installed.
        self.unit("raspyjack-webui.service", "inactive")
        self.unit("raspyjack-device.service", "failed")
        self.unit("caddy.service", "active")
        self.unit("lldpd.service", "activating")
        r, calls = self.helper("pause", "extra")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(self.run_args(), self.expected()[:-2] + extra_argv(["caddy.service"])
                         + self.expected()[-2:])
        for state, load in (("active", "masked"), ("active", "not-found"), ("reloading", "loaded"),
                            ("deactivating", "loaded")):
            self.load("caddy.service", load)
            self.unit("caddy.service", state)
            r, calls = self.helper("pause", "extra")
            self.assertEqual((r.returncode, r.stderr), (0, ""), (state, load))
            self.assertEqual(self.run_args(), self.expected(), (state, load))

    def test_pause_extra_with_none_running_is_the_plain_pause(self):
        r, calls = self.helper("pause", "extra")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.run_args(), self.expected())     # not even TimeoutStopSec
        self.assertEqual(r.stdout, "")          # no "extra": AirKeys names no other apps

    def test_says_extra_only_when_it_stops_one(self):
        self.unit("caddy.service", "inactive")
        r, calls = self.helper("pause", "extra")
        self.assertEqual((r.returncode, r.stdout), (0, ""))
        self.unit("caddy.service", "active")
        r, calls = self.helper("pause", "extra")
        self.assertEqual((r.returncode, r.stdout), (0, "extra\n"))
        r, calls = self.helper("pause")
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_a_unit_others_depend_on_is_left_running(self):
        # systemd would stop raspyjack-caddy-autoconfig (Requires=caddy)
        # with caddy, and nothing would start it again: caddy stays, with
        # one line; the others pause as before.
        self.extras()
        self.depends("caddy.service", "raspyjack-caddy-autoconfig.service")
        self.unit("raspyjack-caddy-autoconfig.service", "active")
        r, calls = self.helper("pause", "extra")
        self.assertEqual((r.returncode, r.stdout), (0, "extra\n"))
        self.assertEqual(r.stderr, "airkeys-zero-desktop: caddy.service left running: "
                                   "other running services need it\n")
        rest = [u for u in EXTRA_UNITS if u != "caddy.service"]
        self.assertEqual(self.run_args(), self.expected()[:-2] + extra_argv(rest)
                         + self.expected()[-2:])
        sd = self.paused_with("pause", "extra")
        self.assertNotIn("caddy.service", sd.stops)
        # Once that one is not running (or failed), nothing goes down with caddy.
        for state in ("inactive", "failed"):
            self.unit("raspyjack-caddy-autoconfig.service", state)
            r, calls = self.helper("pause", "extra")
            self.assertEqual((r.returncode, r.stderr), (0, ""), state)
            self.assertEqual(self.run_args(), self.expected()[:-2] + extra_argv(EXTRA_UNITS)
                             + self.expected()[-2:], state)

    def test_dependents_it_stops_itself_do_not_count(self):
        # RaspyJack's web UI Requires= its device service: stopped first,
        # and started again after it, so the device service pauses too ...
        self.extras()
        self.depends("raspyjack-device.service", "raspyjack-webui.service")
        r, calls = self.helper("pause", "extra")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(self.run_args(), self.expected()[:-2] + extra_argv(EXTRA_UNITS)
                         + self.expected()[-2:])
        # ... unless the web UI itself was left running: then neither goes.
        self.depends("raspyjack-webui.service", "raspyjack-addon.service")
        self.unit("raspyjack-addon.service", "activating")
        r, calls = self.helper("pause", "extra")
        rest = EXTRA_UNITS[2:]
        self.assertEqual(self.run_args(), self.expected()[:-2] + extra_argv(rest)
                         + self.expected()[-2:])
        self.assertEqual(r.stderr.count("left running"), 2)

    def test_never_stops_a_never_unit_through_a_dependency(self):
        # Even one of the never-list that depends on an extra unit (here
        # bound to lldpd) keeps it running: it is never stopped that way.
        self.extras()
        self.depends("lldpd.service", "bluealsa.service")
        self.unit("bluealsa.service", "active")
        r, calls = self.helper("pause", "extra")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("lldpd.service left running", r.stderr)
        self.assertFalse([a for a in self.run_args() if "lldpd" in a or "bluealsa" in a])

    def test_plain_pause_never_looks_at_them(self):
        self.extras()
        r, calls = self.helper("pause")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.run_args(), self.expected())
        for u in EXTRA_UNITS:
            self.assertFalse([c for c in calls if u in c], u)

    def test_pause_extra_keeps_every_refusal(self):
        # On top of LightDM's pause, never instead of it: the same checks
        # first, and with any refusal nothing at all is stopped.
        self.extras()
        self.hdmi("card1-HDMI-A-2", "connected")
        r, calls = self.helper("pause", "extra")
        self.assertEqual(r.returncode, desktop.EXIT_HDMI)
        self.assertNotIn("systemd-run", calls)
        self.hdmi("card1-HDMI-A-2", "disconnected")
        self.unit("lightdm.service", "inactive")
        r, calls = self.helper("pause", "extra")
        self.assertEqual(r.returncode, desktop.EXIT_NOTHING)
        self.assertNotIn("systemd-run", calls)
        self.unit("lightdm.service", "active")
        self.put(os.path.join(self.tmp, "dm"), "gdm.service\n")
        r, calls = self.helper("pause", "extra")
        self.assertEqual(r.returncode, desktop.EXIT_NOTHING)
        self.assertNotIn("systemd-run", calls)
        self.put(os.path.join(self.tmp, "dm"), "lightdm.service\n")
        self.unit("airkeys-zero-desktop-pause.service", "active")
        r, calls = self.helper("pause", "extra")
        self.assertEqual(r.returncode, desktop.EXIT_BUSY)
        self.assertNotIn("systemd-run", calls)
        self.uid(1000)
        r, calls = self.helper("pause", "extra")
        self.assertEqual((r.returncode, calls), (1, []))
        self.uid(0)
        self.tool("flock", "exit 1")
        r, calls = self.helper("pause", "extra")
        self.assertEqual((r.returncode, calls), (1, []))

    def test_never_units_are_never_reached(self):
        # Everything running and installed, extras and the never-list alike:
        # none of the never-list is even asked about, let alone stopped.
        self.extras()
        for u in NEVER_UNITS:
            self.unit(u, "active")
        for args in (("pause",), ("pause", "extra")):
            r, calls = self.helper(*args)
            self.assertEqual(r.returncode, 0, r.stderr)
            named = set(re.findall(r"[\w@.-]+\.(?:service|socket)", " ".join(calls + self.run_args())))
            self.assertLessEqual(named, set(EXTRA_UNITS) | {"lightdm.service",
                                                            "display-manager.service",
                                                            "airkeys-zero-desktop-pause.service"})
            for u in NEVER_UNITS:
                self.assertFalse([c for c in calls + self.run_args() if u in c], u)

    def test_extra_under_each_shell(self):
        # /bin/sh is dash on Debian; the script must mean the same under bash.
        self.extras()
        self.unit("cz-desk-mode.service", "inactive")
        want = (self.expected()[:-2] + extra_argv([u for u in EXTRA_UNITS
                                                  if u != "cz-desk-mode.service"])
                + self.expected()[-2:])
        shells = [s for s in ("sh", "dash", "bash") if shutil.which(s)]
        for shell in shells:
            r, calls = self.helper("pause", "extra", shell=shell)
            self.assertEqual((r.returncode, r.stderr), (0, ""), shell)
            self.assertEqual(self.run_args(), want, shell)
            r, calls = self.helper("pause", shell=shell)
            self.assertEqual(self.run_args(), self.expected(), shell)
            r, calls = self.helper("pause", "extra", "x", shell=shell)
            self.assertEqual((r.returncode, calls), (2, []), shell)

    # What systemd then does with those lines (its rules, in Model): what
    # was stopped comes back, in the reverse order, a failed start is tried
    # exactly once more, and nothing fails the pause but LightDM's own stop.
    def paused_with(self, *args, **model):
        r, calls = self.helper(*args)
        self.assertEqual(r.returncode, 0, r.stderr)
        sd = Model(self.running(), **model)
        sd.run_unit(self.run_args())
        return sd

    def running(self):
        out = []
        for u in os.listdir(self.units):
            with open(os.path.join(self.units, u)) as f:
                if f.read().strip() == "active":
                    out.append(u)
        return out

    def test_restores_exactly_what_it_stopped(self):
        self.extras()
        self.unit("cz-desk-mode.service", "inactive")     # not running: never started
        sd = self.paused_with("pause", "extra")
        self.assertEqual(sd.paused, True)
        self.assertEqual(sd.stops, ["lightdm.service", "raspyjack-webui.service",
                                    "raspyjack-device.service", "caddy.service", "lldpd.service"])
        self.assertEqual(sd.starts, ["lightdm.service", "lldpd.service", "caddy.service",
                                     "raspyjack-device.service", "raspyjack-webui.service"])
        self.assertEqual(sd.active(), sorted(self.running()))
        self.assertNotIn("cz-desk-mode.service", sd.state)

    def test_a_failed_start_is_tried_once_more(self):
        self.extras()
        sd = self.paused_with("pause", "extra", fail_start={"caddy.service": 1})
        self.assertEqual(sd.starts.count("caddy.service"), 2)
        self.assertEqual(sd.active(), sorted(self.running()))
        # Failing again: exactly two attempts, and the ones after it still start.
        sd = self.paused_with("pause", "extra", fail_start={"caddy.service": 9})
        self.assertEqual(sd.starts, ["lightdm.service", "lldpd.service", "cz-desk-mode.service",
                                     "caddy.service", "caddy.service",
                                     "raspyjack-device.service", "raspyjack-webui.service"])
        self.assertEqual(sd.state["caddy.service"], "failed")

    def test_a_stop_that_fails_or_hangs_does_not_end_the_pause(self):
        self.extras()
        sd = self.paused_with("pause", "extra", fail_stop={"caddy.service"},
                              slow_stop={"raspyjack-device.service"})
        self.assertTrue(sd.paused)
        self.assertEqual(sd.stops, ["lightdm.service"] + EXTRA_UNITS)
        self.assertEqual(sd.state["caddy.service"], "active")           # still running
        self.assertEqual(sd.active(), sorted(self.running()))           # all back

    def test_lightdm_stop_failing_ends_it_all(self):
        # LightDM's stop alone decides: the extra ones are not even stopped,
        # and the restart leaves them as they were.
        self.extras()
        sd = self.paused_with("pause", "extra", fail_stop={"lightdm.service"})
        self.assertFalse(sd.paused)
        self.assertEqual(sd.stops, ["lightdm.service"])
        self.assertEqual(sd.active(), sorted(self.running()))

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

    def test_hold_alive_outside_the_unit(self):
        r, calls = self.helper("hold", "alive", stdin="\n")
        self.assertEqual((r.returncode, r.stdout), (2, ""))
        self.assertIn("only for the airkeys-zero-desktop-pause.service unit", r.stderr)

    # hold's wait for the sign of life, for real: the helper run by each
    # shell (dash: /bin/sh on Debian) with a pipe for its input, as
    # systemd-run --pipe gives it, and ALIVE_SECONDS scaled down to 1 s.
    def holding(self, *args, shell="sh"):
        self.cgroups("0::/system.slice/airkeys-zero-desktop-pause.service")
        self.uid(61234)
        p = subprocess.Popen([shutil.which(shell), "-c", self.script(alive_seconds=1),
                              "airkeys-zero-desktop", "hold"] + list(args),
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             env={"PATH": "/usr/bin:/bin"})
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        self.addCleanup(p.stderr.close)
        self.addCleanup(p.stdout.close)
        self.assertEqual(p.stdout.readline(), b"paused\n")
        return p

    def feed(self, p, data, seconds, every=0.25):
        """Write data every `every` s for `seconds`: True if hold still runs."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if p.poll() is not None:
                return False
            p.stdin.write(data)
            p.stdin.flush()
            time.sleep(every)
        return p.poll() is None

    def ended(self, p, within):
        try:
            rc = p.wait(timeout=within)
        except subprocess.TimeoutExpired:
            return None
        p.stdin.close()
        return rc, p.stderr.read().decode()

    def shells(self):
        return [s for s in ("sh", "dash", "bash") if shutil.which(s)]

    def test_hold_alive_signs_of_life_keep_it(self):
        # A byte now and then, for three times ALIVE_SECONDS: still holding.
        # Any byte counts (the app writes a newline), several at once too.
        for shell in self.shells():
            for data in (b"\n", b"x", b"\n\n\n"):
                p = self.holding("alive", shell=shell)
                self.assertTrue(self.feed(p, data, 3.0), (shell, data))
                p.stdin.close()                    # then the end of input: over at once
                self.assertEqual(self.ended(p, 2), (0, ""), (shell, data))

    def test_hold_alive_ends_after_silence(self):
        for shell in self.shells():
            p = self.holding("alive", shell=shell)
            self.assertTrue(self.feed(p, b"\n", 1.5), shell)
            begin = time.monotonic()
            got = self.ended(p, 5)                 # nothing more: 1 s after the last byte
            self.assertIsNotNone(got, shell)
            self.assertLess(time.monotonic() - begin, 3, shell)
            self.assertEqual(got, (0, "airkeys-zero-desktop: no sign of life from AirKeys for 1 s:"
                                      " the desktop comes back\n"), shell)
            # From the start too: no byte at all.
            p = self.holding("alive", shell=shell)
            self.assertEqual(self.ended(p, 5)[0], 0, shell)

    def test_hold_alive_ends_at_the_end_of_input(self):
        # The app closed (or was killed): at once, not after ALIVE_SECONDS,
        # and not taken for a sign of life.
        for shell in self.shells():
            p = self.holding("alive", shell=shell)
            p.stdin.write(b"\n")
            p.stdin.close()
            begin = time.monotonic()
            self.assertEqual(self.ended(p, 5), (0, ""), shell)
            self.assertLess(time.monotonic() - begin, 0.9, shell)

    def test_hold_alive_ends_when_the_wait_breaks(self):
        # head or timeout failing: over at once, never a wait that loops
        # (busy) with the desktop off.
        for tool, rc in (("head", 3), ("timeout", 125)):
            self.tool(tool, "exit %d" % rc)
            for shell in self.shells():
                p = self.holding("alive", shell=shell)
                begin = time.monotonic()
                got = self.ended(p, 5)
                self.assertIsNotNone(got, (tool, shell))
                self.assertLess(time.monotonic() - begin, 0.9, (tool, shell))
                self.assertEqual(got[0], 1, (tool, shell))
                self.assertIn("the wait for AirKeys failed (.%d)" % rc, got[1], (tool, shell))
            os.remove(os.path.join(self.bin, tool))

    def test_hold_by_hand_ignores_silence(self):
        # A pause run by hand ("hold" without "alive"): only the end of its
        # input (or its unit's time limit) ends it.
        p = self.holding()
        self.assertIsNone(self.ended(p, 2.5))
        p.stdin.close()
        self.assertEqual(self.ended(p, 5), (0, ""))

    # --------------------------------------------------------------- resume
    def test_resume(self):
        self.unit("airkeys-zero-desktop-pause.service", "active")
        r, calls = self.helper("resume")
        self.assertEqual((r.returncode, r.stdout), (0, "resumed\n"), r.stderr)
        self.assertIn("systemctl stop airkeys-zero-desktop-pause.service", calls)
        self.assertFalse([c for c in calls if "lightdm" in c and "show" not in c])

    def test_resume_while_the_pause_ends(self):
        # The extra units are being started again: "resume" waits for that
        # (systemctl stop on a unit that is deactivating), never "not paused".
        self.unit("airkeys-zero-desktop-pause.service", "deactivating")
        r, calls = self.helper("resume")
        self.assertEqual((r.returncode, r.stdout), (0, "resumed\n"), r.stderr)
        self.assertIn("systemctl stop airkeys-zero-desktop-pause.service", calls)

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
    """sudo's stdin: what the client writes through the file (data), and a
    real pipe for what it writes straight to the descriptor (the signs of
    life: alive(), once closed)."""

    def __init__(self, on_close=None):
        self.data, self.closed, self.on_close = b"", False, on_close
        self.r, self.w = os.pipe()

    def fileno(self):
        if self.closed:
            raise ValueError("closed")
        return self.w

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
            os.close(self.w)
            if self.on_close:
                self.on_close()

    def alive(self):
        """Everything written to the descriptor (after close)."""
        out = b""
        while True:
            chunk = os.read(self.r, 4096)
            if not chunk:
                return out
            out += chunk

    def cleanup(self):
        self.closed = True
        for fd in (self.w, self.r):
            try:
                os.close(fd)
            except OSError:
                pass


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
        # Its ends first (also of one that exited with stderr still open),
        # so no reader is left waiting on a pipe we then close.
        for f in (self._out, self._err, self.stdout, self.stderr):
            try:
                f.close()
            except OSError:
                pass
        self.stdin.cleanup()


class SlowLines:
    """A pipe whose reader takes a while over each line."""

    def __init__(self, f, delay):
        self.f, self.delay = f, delay

    def readline(self):
        line = self.f.readline()
        if line:
            time.sleep(self.delay)
        return line

    def close(self):
        self.f.close()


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
        self.slow_err = 0
        self.hdmi_reads = []
        self.hdmi_state = False

    def tearDown(self):
        for p in self.procs:
            p.cleanup()

    def popen(self, argv, **kw):
        self.spawns.append((argv, kw))
        p = FakeProc(argv, self.end_on_close)
        if self.slow_err:
            p.stderr = SlowLines(p.stderr, self.slow_err)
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
        self.assertEqual(argv, ["/usr/bin/sudo", "-n", "/usr/bin/airkeys-zero-desktop", "pause",
                                "alive"])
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
        # The "resume" command, no sign of life for HELPER_ALIVE_SECONDS,
        # the package's removal.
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
        with mock.patch.object(desktop, "log") as log:
            self.assertEqual(self.until(p), "paused")
        self.assertIn("unable to resolve host", str(log.mock_calls))     # only logged

    def test_password_is_one_line(self):
        p = self.pause()
        self.assertTrue(p.start(Secret("s3cret pass")))
        argv, kw = self.spawns[0]
        self.assertEqual(argv, ["/usr/bin/sudo", "-S", "-k", "-p", "",
                                "/usr/bin/airkeys-zero-desktop", "pause", "alive"])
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

    # ---------------------------------------------------------------- extra
    def test_extra_asks_for_pause_extra(self):
        p = self.pause()
        self.assertTrue(p.start(extra=True))
        self.assertTrue(p.extra)
        self.assertEqual(self.spawns[0][0], ["/usr/bin/sudo", "-n", "/usr/bin/airkeys-zero-desktop",
                                             "pause", "extra", "alive"])
        self.procs[0].say("paused")
        self.assertEqual(self.until(p), "paused")
        p.end()
        self.assertEqual(self.until(p), "resumed")
        # With a password: the same words, after sudo's own.
        self.assertTrue(p.start(Secret("pw"), extra=True))
        self.assertEqual(self.spawns[1][0], ["/usr/bin/sudo", "-S", "-k", "-p", "",
                                             "/usr/bin/airkeys-zero-desktop", "pause", "extra",
                                             "alive"])
        self.assertEqual(self.procs[1].stdin.data, b"pw\n")
        p.end()
        self.until(p)
        # Off again for a start without it (any truthy value means yes).
        p.start()
        self.assertFalse(p.extra)
        self.assertEqual(self.spawns[2][0][-2:], ["pause", "alive"])
        p.end()
        self.until(p)
        p.start(extra=1)
        self.assertEqual(self.spawns[3][0][-3:], ["pause", "extra", "alive"])

    def test_extra_paused_only_when_the_helper_says_so(self):
        # "extra" before "paused": the helper stopped other apps too. Without
        # it (none of them running), the pause is LightDM's only.
        for lines, want in ((["paused"], False), (["extra", "paused"], True),
                            (["paused", "extra"], False)):
            p = self.pause()
            p.start(extra=True)
            for line in lines:
                self.procs[-1].say(line)
            self.assertEqual(self.until(p), "paused", lines)
            time.sleep(0.05)
            self.assertEqual(p.poll(), None)
            self.assertEqual(p.extra_paused, want, lines)
            p.end()
            self.assertEqual(self.until(p), "resumed")
            self.assertEqual(p.extra_paused, want, lines)      # kept for the "back" notice
        p = self.pause()
        p.start()                                   # a plain pause: never
        self.procs[-1].say("extra")
        self.procs[-1].say("paused")
        self.assertEqual(self.until(p), "paused")
        self.assertFalse(p.extra_paused)
        p.end()
        self.until(p)
        p.start(extra=True)                         # each start begins without
        self.assertFalse(p.extra_paused)

    def test_extra_waits_longer_for_paused(self):
        # Up to five more stops of at most 4 s each before "paused".
        self.end_on_close = False
        p = self.pause()
        p.start(extra=True)
        self.clock.now += desktop.START_TIMEOUT + 1
        self.assertIsNone(p.poll())
        self.assertEqual((self.kills, p.state), ([], "starting"))
        self.clock.now += desktop.EXTRA_TIMEOUT - 2
        self.assertIsNone(p.poll())
        self.assertEqual(self.kills, [])
        self.clock.now += 2
        p.poll()
        self.assertEqual(self.kills, [signal.SIGTERM])
        self.assertTrue(self.procs[0].stdin.closed)
        self.procs[0].exit(-15)
        with mock.patch("sys.stderr"):
            self.assertEqual(self.until(p), "failed")
        self.assertEqual(p.result, "timeout")
        # The next plain pause has the plain limit again.
        p.start()
        self.clock.now += desktop.START_TIMEOUT + 1
        p.poll()
        self.assertEqual(self.kills[-1], signal.SIGTERM)
        self.assertEqual(len(self.kills), 2)

    def test_messages_of_a_pause_that_worked_are_logged(self):
        # A unit that did not stop (by "paused") or start again (by the end):
        # systemctl's and timeout's messages reach the log, once each.
        p = self.pause()
        p.start(extra=True)
        self.procs[0].complain("Failed to stop caddy.service: Unit caddy.service is masked.")
        self.procs[0].complain("timeout: sending signal TERM to command '/usr/bin/systemctl'")
        time.sleep(0.1)
        self.procs[0].say("paused")
        with mock.patch.object(desktop, "log") as log:
            self.assertEqual(self.until(p), "paused")
        self.assertEqual(len(log.mock_calls), 1)
        text = str(log.mock_calls[0])
        self.assertIn("pause paused, with messages", text)
        self.assertIn("Failed to stop caddy.service", text)
        self.assertIn("timeout: sending signal TERM", text)
        self.procs[0].complain("Job for lldpd.service failed because the control process exited"
                               " with error code.")
        self.procs[0].exit(0)
        with mock.patch.object(desktop, "log") as log:
            self.assertEqual(self.until(p), "ended")
        self.assertEqual(len(log.mock_calls), 1)
        text = str(log.mock_calls[0])
        self.assertIn("pause ended, with messages", text)
        self.assertIn("Job for lldpd.service failed", text)
        self.assertNotIn("caddy", text)                     # already logged

    def test_a_quiet_pause_logs_nothing(self):
        p = self.pause()
        p.start(extra=True)
        self.procs[0].say("paused")
        with mock.patch.object(desktop, "log") as log:
            self.assertEqual(self.until(p), "paused")
            p.end()
            self.assertEqual(self.until(p), "resumed")
        self.assertEqual(log.mock_calls, [])

    def test_messages_before_the_exit_are_read_first(self):
        # What was written just before the end is read before the end is
        # reported, even when its reader is slower: sudo's verdict decides
        # the result, and the last messages of a pause reach the log.
        self.slow_err = 0.3
        p = self.pause()
        p.start()
        self.procs[-1].complain("sudo: a password is required")
        self.procs[-1].exit(1)
        with mock.patch("sys.stderr"):
            self.assertEqual(self.until(p), "failed")
        self.assertEqual(p.result, "password")
        p.start(extra=True)
        self.procs[-1].say("paused")
        self.assertEqual(self.until(p), "paused")
        self.procs[-1].complain("Job for caddy.service failed.")
        self.procs[-1].exit(0)
        with mock.patch.object(desktop, "log") as log:
            self.assertEqual(self.until(p), "ended")
        self.assertIn("Job for caddy.service failed.", str(log.mock_calls))

    def test_a_held_message_pipe_delays_the_end_by_a_second_at_most(self):
        p = self.pause()
        p.start()
        self.procs[0].say("paused")
        self.assertEqual(self.until(p), "paused")
        self.procs[0]._out.close()          # its output ends; a leftover keeps stderr open
        self.procs[0].returncode = 0
        self.procs[0]._exited.set()
        begin = time.monotonic()
        self.assertEqual(self.until(p, desktop.ERR_WAIT + 2), "ended")
        self.assertLess(time.monotonic() - begin, desktop.ERR_WAIT + 1)
        self.procs[0]._err.close()          # (the leftover goes: its reader ends)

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

    # -------------------------------------------------------- sign of life
    def test_signs_of_life_only_once_paused(self):
        # Before "paused" the pipe's reader is sudo, maybe reading the
        # password: nothing but that one line, however long it takes. Then
        # one newline every ALIVE_EVERY s, from poll() (the main loop), until
        # the pause ends.
        p = self.pause()
        p.start(Secret("pw"))
        for _ in range(3):
            self.clock.now += (desktop.START_TIMEOUT - 1) / 3
            self.assertIsNone(p.poll())
        self.procs[0].say("paused")
        self.assertEqual(self.until(p), "paused")
        self.clock.now += desktop.ALIVE_EVERY - 1
        self.assertIsNone(p.poll())
        self.clock.now += 1
        p.poll()
        p.poll()                                    # (once per ALIVE_EVERY)
        self.clock.now += desktop.ALIVE_EVERY
        p.poll()
        p.end()
        self.assertEqual(self.until(p), "resumed")
        self.clock.now += desktop.ALIVE_EVERY
        self.assertIsNone(p.poll())
        stdin = self.procs[0].stdin
        self.assertEqual((stdin.data, stdin.alive()), (b"pw\n", b"\n\n"))

    def test_no_sign_of_life_after_a_wrong_password(self):
        self.end_on_close = False
        p = self.pause()
        p.start("wrong")
        self.procs[0].complain("Sorry, try again.")
        deadline = time.monotonic() + 2.0
        while not self.procs[0].stdin.closed and time.monotonic() < deadline:
            time.sleep(0.005)
        self.clock.now += desktop.ALIVE_EVERY
        p.poll()
        self.procs[0].exit(1)
        self.assertEqual(self.until(p), "failed")
        self.assertEqual(self.procs[0].stdin.alive(), b"")

    @unittest.skipUnless(os.name == "posix" and hasattr(os, "set_blocking"), "needs POSIX pipes")
    def test_a_full_or_broken_pipe_never_blocks_nor_fails(self):
        p = self.pause()
        p.start()
        self.procs[0].say("paused")
        self.assertEqual(self.until(p), "paused")
        stdin = self.procs[0].stdin
        os.set_blocking(stdin.w, False)
        try:
            while True:
                os.write(stdin.w, b"z" * 4096)     # hold not reading: the pipe fills up
        except BlockingIOError:
            pass
        # Blocking again, as Popen's pipe is: only the client itself may make
        # its write non-blocking. (In a thread: a write that blocks would hang
        # the test; closing the read end below frees it.)
        os.set_blocking(stdin.w, True)
        self.clock.now += desktop.ALIVE_EVERY
        got = []
        t = threading.Thread(target=lambda: got.append(p.poll()), daemon=True)
        t.start()
        t.join(1.0)
        blocked = t.is_alive()
        os.close(stdin.r)                           # hold gone: EPIPE
        stdin.r = os.open(os.devnull, os.O_RDONLY)  # (for cleanup)
        t.join(5.0)
        self.assertFalse(blocked, "a full pipe blocked the sign of life")
        self.assertEqual(got, [None])               # skipped, at once
        self.clock.now += desktop.ALIVE_EVERY
        self.assertIsNone(p.poll())
        self.assertEqual(p.state, "paused")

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
        # "extra" changes nothing there either.
        p.start(extra=True)
        self.assertTrue(p.extra)
        self.assertEqual(p.poll(), "paused")
        p.end()
        self.assertEqual(p.poll(), "resumed")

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
        # A stop of caddy fails the way systemctl says it, on the unit's
        # stderr (the caller's, with --pipe).
        self.tool("systemd-run", "\n".join((
            'for a in "$@"; do case "$a" in ExecStartPre=*) echo "$a" >> "%s" ;; esac; done'
            % self.log,
            'for a in "$@"; do case "$a" in ExecStartPre=*" stop caddy.service")',
            '    echo "Failed to stop caddy.service: Unit caddy.service is masked." >&2 ;;',
            'esac; done',
            # hold with the words the unit gives it ("alive" for AirKeys).
            'h=; take=; for a in "$@"; do [ -n "$take" ] && h="$h $a";'
            ' [ "$a" = /usr/bin/airkeys-zero-desktop ] && take=1; done',
            '"%s" "%s" $h' % (self.sh, self.helper),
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

    def alive_seconds(self, n):
        """The helper's ALIVE_SECONDS scaled down (the tests' own copy)."""
        with open(self.helper) as f:
            text = f.read()
        self.write(self.helper, text.replace("\nALIVE_SECONDS=300\n", "\nALIVE_SECONDS=%d\n" % n))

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
        self.assertFalse(p.extra_paused)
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

    def test_signs_of_life_hold_it_and_their_end_ends_it(self):
        # The whole way: the app's newlines (every 0.2 s here) reach hold
        # through sudo (password and all) and keep the pause past 3 times
        # ALIVE_SECONDS (1 s here); a main loop that stops polling stops
        # them, and the helper ends the pause: "ended", the desktop back.
        self.alive_seconds(1)
        for secret in (None, "right"):
            p = self.pause()
            self.addCleanup(p.end)
            with mock.patch.object(desktop, "ALIVE_EVERY", 0.2):
                self.assertTrue(p.start(secret))
                self.assertEqual(self.until(p), "paused")
                end = time.monotonic() + 3.0
                while time.monotonic() < end:
                    self.assertIsNone(p.poll(), secret)
                    time.sleep(0.05)
            self.assertEqual(p.state, "paused")
            time.sleep(2.0)                         # the main loop hangs: no poll()
            with mock.patch.object(desktop, "log") as log:
                self.assertEqual(self.until(p), "ended", secret)
            self.assertEqual(p.result, "outside")
            self.assertIn("no sign of life from AirKeys", str(log.mock_calls))
            self.assertEqual(self.logged()[-2:], [
                "ExecStopPost=-+/usr/bin/systemctl reset-failed lightdm.service",
                "ExecStopPost=-+/usr/bin/systemctl --no-block start lightdm.service"])
            os.remove(self.log)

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

    def kill_while_paused(self, extra, lines):
        """The kernel closes the pipe of a killed app: here, a child that
        starts the pause and is SIGKILLed while it is paused. The lines the
        unit then logs."""
        code = "\n".join((
            "import sys, time",
            "sys.path.insert(0, %r)" % os.path.abspath(ROOT),
            "from airkeys import desktop",
            "p = desktop.DesktopPause(sudo=%r, helper=%r, test='')" % (self.sudo, self.helper),
            "p.start(extra=%r)" % extra,
            "while p.poll() != 'paused': time.sleep(0.01)",
            "print('paused', flush=True)",
            "time.sleep(60)"))
        child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL)
        self.addCleanup(child.stdout.close)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        self.assertEqual(child.stdout.readline(), b"paused\n")
        child.kill()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and len(self.logged()) < lines:
            time.sleep(0.02)
        return self.logged()

    def test_app_killed(self):
        self.assertEqual(self.kill_while_paused(False, 3)[1:], [
            "ExecStopPost=-+/usr/bin/systemctl reset-failed lightdm.service",
            "ExecStopPost=-+/usr/bin/systemctl --no-block start lightdm.service"])

    # ---------------------------------------------------------- pause extra
    def extras_running(self, *units):
        """The stand-in systemctl also reports these installed and running."""
        lines = ['case "$*" in',
                 '"show -p ActiveState --value lightdm.service") echo active ;;',
                 '"show -p Id --value display-manager.service") echo lightdm.service ;;']
        for u in units:
            lines += ['"show -p ActiveState --value %s") echo active ;;' % u,
                      '"show -p LoadState --value %s") echo loaded ;;' % u]
        lines += ['*) echo inactive ;;', 'esac']
        self.tool("systemctl", "\n".join(lines))

    def test_extra_pause_and_resume(self):
        self.extras_running(*EXTRA_UNITS)
        p = self.pause()
        self.addCleanup(p.end)
        with mock.patch.object(desktop, "log") as log:
            self.assertTrue(p.start(extra=True))
            self.assertEqual(self.until(p), "paused")
        pre = [a for a in extra_argv(EXTRA_UNITS) if a.startswith("ExecStartPre=")]
        post = [a for a in extra_argv(EXTRA_UNITS) if a.startswith("ExecStopPost=")]
        self.assertEqual(self.logged(),
                         ["ExecStartPre=+/usr/bin/systemctl stop lightdm.service"] + pre)
        self.assertTrue(p.extra_paused)         # the helper's "extra" came through
        # The unit that did not stop is reported (logged), and it still paused.
        self.assertIn("Failed to stop caddy.service: Unit caddy.service is masked.",
                      str(log.mock_calls))
        p.end()
        self.assertEqual(self.until(p), "resumed")
        self.assertEqual(self.logged()[1 + len(pre):], [
            "ExecStopPost=-+/usr/bin/systemctl reset-failed lightdm.service",
            "ExecStopPost=-+/usr/bin/systemctl --no-block start lightdm.service"] + post)

    def test_extra_app_killed(self):
        # The dead-man path brings the extra units back too, after LightDM,
        # only those that were running (here not Desk Mode's), in reverse.
        units = [u for u in EXTRA_UNITS if u != "cz-desk-mode.service"]
        self.extras_running(*units)
        post = [a for a in extra_argv(units) if a.startswith("ExecStopPost=")]
        logged = self.kill_while_paused(True, 1 + len(units) + 2 + len(post))
        self.assertEqual(logged[1 + len(units):], [
            "ExecStopPost=-+/usr/bin/systemctl reset-failed lightdm.service",
            "ExecStopPost=-+/usr/bin/systemctl --no-block start lightdm.service"] + post)
        self.assertFalse([l for l in logged if "cz-desk-mode" in l])


if __name__ == "__main__":
    unittest.main()
