"""The Debian maintainer scripts and what the package ships, as the
CardputerZero Store's checks see them, plus the Bluetooth chip check that
postinst schedules after an update and the WiFi/Bluetooth coexistence
service with its root helper actions (0.2.1). The shell parts run only on
POSIX, against stand-in commands: nothing here talks to systemd or a chip."""

import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys import btcoex  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
DEBIAN = os.path.join(ROOT, "packaging", "debian")
PACKAGING = os.path.join(ROOT, "packaging")
HELPER = "/usr/bin/airkeys-zero-bluetooth"
POLICY = "/usr/sbin/policy-rc.d"
MAINTAINER = ("postinst", "prerm", "postrm")
UNITS = ("airkeys-zero.service", "airkeys-zero-coex.service")
COEX_ACTIONS = ("coex-on", "coex-off", "coex-status", "coex-uninstall")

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


def read_file(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8", newline="") as f:
        return f.read()


# validate-package-pr.sh's runs_as_root(), copied as is: a shipped system
# .service for which it returns True rejects the package.
def runs_as_root(text):
    in_service = False; user = None; dyn = False  # noqa: E702
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line[0] in "#;": continue  # noqa: E701
        if line.startswith("[") and line.endswith("]"):
            in_service = line.lower() == "[service]"; continue  # noqa: E701,E702
        if not in_service or "=" not in line: continue  # noqa: E701
        k, _, v = line.partition("="); k = k.strip().lower(); v = v.strip()  # noqa: E702
        if k == "user": user = v  # noqa: E701
        elif k == "dynamicuser": dyn = v.lower() in ("1", "yes", "true", "on")  # noqa: E701
    if dyn: return False  # noqa: E701
    if not user: return True  # noqa: E701
    return user in ("root", "0")


def unit(name):
    """A shipped unit as {section: [(key, value), ...]}, comments left out."""
    sections, current = {}, None
    for raw in read_file("packaging", name).splitlines():
        line = raw.strip()
        if not line or line[0] in "#;":
            continue
        if line.startswith("[") and line.endswith("]"):
            current = sections.setdefault(line[1:-1], [])
            continue
        k, _, v = line.partition("=")
        current.append((k.strip(), v.strip()))
    return sections


def values(sections, section, key):
    return [v for k, v in sections.get(section, []) if k == key]


def named_after_the_package(name):
    """install_path_policy.py's rule: without - _ . and in lower case, the
    name starts with the package's."""
    return re.sub(r"[-_.]", "", name).lower().startswith("airkeyszero")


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
        # Comments count too: any word ending in "rm" before such a path.
        self.assertIsNotNone(DANGEROUS_RE.search("# confirm /etc/airkeys-zero first"))
        for name in MAINTAINER:
            for n, line in enumerate(read(name).splitlines(), 1):
                self.assertIsNone(DANGEROUS_RE.search(line), "%s:%d: %s" % (name, n, line))
        self.assertFalse(os.path.exists(os.path.join(DEBIAN, "preinst")))

    def test_coexistence_files_only_through_the_helper(self):
        # Its marker and files are never named in a maintainer script (an rm
        # of an /etc path is rejected by the store; the helper does it), and
        # nothing there turns it on, off or starts it by itself.
        for name in MAINTAINER:
            text = read(name)
            for word in ("/etc/airkeys-zero", "coex-off", "coex-on", "/run/airkeys-zero-coex"):
                self.assertNotIn(word, text, name)
            self.assertIsNone(re.search(r"\b(start|enable) airkeys-zero-coex", text), name)

    def test_no_unit_for_the_check_is_shipped(self):
        # The store rejects root system services; the check is a transient
        # unit that systemd-run creates, so there is no file for it.
        units = []
        for base, _, files in os.walk(PACKAGING):
            units += [f for f in files if f.endswith((".service", ".timer"))]
        self.assertEqual(sorted(units), sorted(UNITS))
        with open(os.path.join(ROOT, "scripts", "build-deb.sh")) as f:
            self.assertNotIn("btcheck", f.read())

    def test_postinst_restarts_the_coexistence_service(self):
        # Under systemd, after daemon-reload, and only where policy-rc.d
        # allows restarts. Only a copy already running moves to the new
        # version (try-restart): the package never starts it by itself, nor
        # enables it or runs coex-on. Its first start comes from AirKeys'
        # own restart (Wants=), which runs only when AirKeys' service is
        # enabled and Bluetooth is running: an admin who disabled AirKeys
        # gets no CAP_NET_ADMIN service from an update.
        text = read("postinst")
        block = ("        if ! restart_forbidden; then\n"
                 "            systemctl try-restart airkeys-zero-coex.service >/dev/null 2>&1 || true\n"
                 "        fi\n")
        self.assertEqual(text.count(block), 1)
        self.assertEqual(text.count("airkeys-zero-coex"), 1)
        self.assertIsNone(re.search(r"(?<!try-)restart airkeys-zero-coex", text))
        self.assertNotIn("start airkeys-zero-coex", text.replace("try-restart airkeys-zero-coex", ""))
        at = text.index(block)
        self.assertLess(text.index("if [ -d /run/systemd/system ]; then"), at)
        self.assertLess(text.index("systemctl --system daemon-reload"), at)
        # Before AirKeys' own restart, which is what starts it the first time.
        self.assertLess(at, text.index("deb-systemd-invoke restart airkeys-zero.service"))

    def test_prerm_puts_the_chip_back_on_remove(self):
        # After AirKeys' service is stopped: undoing the Bluetooth setup
        # restarts it, and each start of it starts the coexistence service.
        text = read("prerm")
        call = "/usr/bin/airkeys-zero-bluetooth coex-uninstall >/dev/null || true"
        self.assertEqual(text.count(call), 2)       # on remove and on a downgrade
        remove = text.index('if [ "$1" = "remove" ]')
        self.assertLess(remove, text.index("airkeys-zero-bluetooth disable"))
        self.assertLess(text.index("deb-systemd-invoke stop airkeys-zero.service"), text.index(call))
        self.assertLess(text.index("airkeys-zero-bluetooth disable"), text.index(call))

    def test_prerm_puts_the_chip_back_on_a_downgrade(self):
        # Below the first build with the service (~test2): ~test1 has the
        # chip check but no coexistence, so "lt 0.2.1~" would miss it.
        lines = [l.strip() for l in logical_lines(read("prerm"))]
        self.assertIn('if [ "$1" = "upgrade" ] && dpkg --compare-versions "${2:-}" lt 0.2.1~test2; then',
                      lines)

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
        for name in MAINTAINER:
            with open(os.path.join(DEBIAN, name), "rb") as f:
                raw = f.read()
            self.assertNotIn(b"\r", raw, name)
            self.assertTrue(raw.startswith(b"#!/bin/sh\nset -e\n"), name)


class UnitsTest(unittest.TestCase):
    """The two shipped services, as the store's checks and the coexistence
    design need them."""

    def test_no_unit_runs_as_root(self):
        self.assertTrue(runs_as_root("[Service]\nExecStart=/x\n"))        # the copy works
        self.assertTrue(runs_as_root("[Service]\nUser=root\n"))
        self.assertTrue(runs_as_root("[Unit]\nUser=airkeys-zero\n[Service]\n"))
        for name in UNITS:
            self.assertFalse(runs_as_root(read_file("packaging", name)), name)
            self.assertEqual(values(unit(name), "Service", "User"), ["airkeys-zero"], name)
            self.assertEqual(values(unit(name), "Service", "DynamicUser"), [], name)
            self.assertTrue(named_after_the_package(name), name)

    def test_line_endings(self):
        for name in UNITS:
            self.assertNotIn("\r", read_file("packaging", name), name)

    def test_airkeysd_pulls_in_the_coexistence_service(self):
        u = unit("airkeys-zero.service")
        self.assertEqual(values(u, "Unit", "Wants"), [btcoex.UNIT])
        # No ordering between them, and airkeysd itself is unchanged.
        self.assertFalse(any(btcoex.UNIT in v for k, v in u["Unit"] if k != "Wants"))
        self.assertEqual(values(u, "Service", "AmbientCapabilities"),
                         ["CAP_NET_BIND_SERVICE CAP_NET_RAW"])
        self.assertEqual(values(u, "Service", "CapabilityBoundingSet"),
                         ["CAP_NET_BIND_SERVICE CAP_NET_RAW"])
        self.assertEqual(values(u, "Service", "RestrictAddressFamilies"), ["AF_UNIX AF_BLUETOOTH"])
        self.assertIn("Install", u)

    def test_coexistence_unit(self):
        u = unit(btcoex.UNIT)
        self.assertEqual(sorted(u), ["Service", "Unit"])        # no [Install]: nothing to enable
        self.assertEqual(values(u, "Unit", "ConditionPathExists"), ["!" + btcoex.OFF_MARK])
        svc = dict(u["Service"])
        self.assertEqual(len(svc), len(u["Service"]), "a key given twice")
        self.assertEqual(svc["ExecStart"], "/usr/lib/airkeys-zero/airkeys-zero-coex")
        # Nothing runs with more privileges: no other Exec line, no prefixes.
        self.assertEqual([k for k in svc if k.startswith("Exec")], ["ExecStart"])
        self.assertNotIn("PermissionsStartOnly", svc)
        self.assertEqual(svc["AmbientCapabilities"], "CAP_NET_ADMIN")
        self.assertEqual(svc["CapabilityBoundingSet"], "CAP_NET_ADMIN")
        self.assertEqual(svc["NoNewPrivileges"], "yes")
        self.assertEqual(sorted(svc["RestrictAddressFamilies"].split()), ["AF_NETLINK", "AF_UNIX"])
        for key in ("PrivateNetwork", "PrivateUsers", "ProcSubset", "IPAddressDeny"):
            self.assertNotIn(key, svc)          # they break it, or do nothing here
        self.assertEqual(svc["ProtectSystem"], "strict")
        self.assertEqual(svc["Restart"], "on-failure")
        # Its state lives in btcoex's RUNDIR, readable by the app, and kept
        # across restarts (the re-apply limit, the chip's own values).
        self.assertEqual("/run/" + svc["RuntimeDirectory"], btcoex.RUNDIR)
        self.assertEqual(svc["RuntimeDirectoryMode"], "0755")
        self.assertEqual(svc["RuntimeDirectoryPreserve"], "yes")
        self.assertEqual(svc["UMask"], "0022")

    def test_launcher(self):
        text = read_file("packaging", "bin", "airkeys-zero-coex")
        self.assertNotIn("\r", text)
        self.assertTrue(text.startswith("#!/usr/bin/python3 -IB\n"))
        self.assertIn("\nsys.dont_write_bytecode = True", text)
        self.assertIn('\nsys.path.insert(0, "/usr/lib/airkeys-zero")\n', text)
        self.assertIn("\nfrom airkeys.btcoex import main", text)
        self.assertTrue(text.endswith('\nsys.exit(main(["serve"]))\n'))
        compile(text, "airkeys-zero-coex", "exec")

    def test_build_installs_both(self):
        lines = [l.strip() for l in logical_lines(read_file("scripts", "build-deb.sh"))]
        installs = [l for l in lines if l.startswith("install -m ")]

        def dest(path):
            found = [l.split()[-1] for l in installs if path in l.split()]
            self.assertEqual(len(found), 1, path)
            return found[0]
        self.assertEqual(dest("packaging/bin/airkeys-zero-coex"), '"$ROOT/usr/lib/airkeys-zero/"')
        for name in UNITS:
            self.assertEqual(dest("packaging/" + name), '"$ROOT/usr/lib/systemd/system/"')
        # Every program in packaging/bin ships; in /usr/bin, only names
        # after the package (in /usr/lib/airkeys-zero/ the directory is).
        for name in os.listdir(os.path.join(PACKAGING, "bin")):
            if name == "__pycache__":
                continue        # left by a local compile of a launcher (git ignores it)
            where = dest("packaging/bin/" + name)
            self.assertIn(where, ('"$ROOT/usr/bin/"', '"$ROOT/usr/lib/airkeys-zero/"'), name)
            if where == '"$ROOT/usr/bin/"':
                self.assertTrue(named_after_the_package(name), name)


def helper_text():
    return read_file("packaging", "bin", "airkeys-zero-bluetooth")


def helper_value(name):
    m = re.search(r"^%s=(\S+)" % name, helper_text(), re.M)
    if not m:
        raise AssertionError("no %s in the helper" % name)
    return m.group(1).strip('"')


def branch(action):
    """The helper's case branch for an action, without its label."""
    m = re.search(r"^%s\)\n(.*?)^    ;;\n" % re.escape(action), helper_text(), re.S | re.M)
    if not m:
        raise AssertionError("no branch %s" % action)
    return m.group(1)


def code_lines(text):
    return [l.strip() for l in text.splitlines() if l.strip() and not l.strip().startswith("#")]


class HelperTextTest(unittest.TestCase):
    """airkeys-zero-bluetooth's coexistence actions, read as text."""

    def test_line_endings(self):
        self.assertNotIn("\r", helper_text())
        self.assertTrue(helper_text().startswith("#!/bin/sh\n"))

    def test_usage_lists_the_coexistence_actions(self):
        usage = function(helper_text(), "usage")
        words = re.search(r"usage: airkeys-zero-bluetooth (\S+)", usage).group(1).rstrip('"').split("|")
        for action in COEX_ACTIONS:
            self.assertIn(action, words)
            branch(action)

    def test_root_actions_take_the_coexistence_lock(self):
        for action in ("coex-on", "coex-off", "coex-uninstall"):
            self.assertEqual(code_lines(branch(action))[0], 'need_root "$COEX_LOCK"', action)
        # Any user may ask for the status.
        self.assertNotIn("need_root", branch("coex-status"))
        self.assertNotIn("id -u", branch("coex-status"))
        # The Bluetooth actions keep the Bluetooth lock.
        for action in ("enable", "disable", "reset-controller"):
            self.assertEqual(code_lines(branch(action))[0], "need_root", action)

    def test_the_coexistence_lock_is_not_the_bluetooth_lock(self):
        # A coex action must never make the post-update check-controller skip.
        coex, bt = helper_value("COEX_LOCK"), helper_value("LOCK")
        self.assertNotEqual(coex, bt)
        for path in (coex, bt):
            self.assertTrue(path.startswith("/run/") and not path.startswith("/run/lock/"), path)
        self.assertNotIn("COEX_LOCK", branch("check-controller"))

    def test_paths_match_btcoex(self):
        self.assertEqual(helper_value("COEX_DIR") + "/coex-off", btcoex.OFF_MARK)
        self.assertEqual(helper_value("OFF_MARK"), "$COEX_DIR/coex-off")
        self.assertEqual(helper_value("COEX_RUN"), btcoex.RUNDIR)
        self.assertEqual(helper_value("COEX_UNIT"), btcoex.UNIT)
        for path in (btcoex.SESSION, btcoex.STATUS, btcoex.LIMIT):
            self.assertEqual(os.path.dirname(path), btcoex.RUNDIR)
            self.assertIn('"$COEX_RUN/%s"' % os.path.basename(path), branch("coex-uninstall"))
        self.assertIn('rm -f "$COEX_RUN/session.json"', branch("coex-off"))
        # The lock too, once removed (nothing left behind in /run).
        self.assertIn('rm -f "$COEX_LOCK"', branch("coex-uninstall"))
        self.assertLess(branch("coex-uninstall").index('rm -f "$COEX_LOCK"'),
                        branch("coex-uninstall").index("echo removed"))

    def test_coex_off_keeps_the_record_unless_all_is_back(self):
        # restore: 0 all back (the record goes), 4 off but the other values
        # only at restart (kept), else failed (kept, exit 1).
        body = branch("coex-off")
        case = body[body.index("btcoex restore"):]
        self.assertIn('    0) rm -f "$COEX_RUN/session.json" ;;', case)
        self.assertLess(case.index("    4)"), case.index("    *)"))
        self.assertNotIn("session.json", case[case.index("    4)"):])
        self.assertIn("fail ", case[case.index("    *)"):])

    def test_btcoex_runs_fixed_actions_only(self):
        body = function(helper_text(), "btcoex")
        for word in ("check", "wait", "restore", "status"):
            self.assertIn("    %s) /usr/bin/python3 -I -B -c '\n"
                          "import sys\n"
                          'sys.path.insert(0, "/usr/lib/airkeys-zero")\n'
                          "from airkeys.btcoex import main\n"
                          'sys.exit(main(["%s"]))\n'
                          "' ;;\n" % (word, word), body)
        self.assertEqual(body.count("/usr/bin/python3"), 4)
        self.assertIn("    *) return 2 ;;\n", body)
        # Nothing from the command line reaches it.
        self.assertNotIn("sys.argv", body)
        for action in COEX_ACTIONS:
            self.assertNotRegex(branch(action), r'\$[1-9@*]|\$\{[1-9@*]')

    def test_coex_off_writes_the_marker_first(self):
        # Before the stop (a restart of airkeysd would start the service
        # again) and before the restore (or the service could undo it).
        body = branch("coex-off")
        mark = body.index("write_off_mark")
        self.assertLess(mark, body.index('systemctl stop "$COEX_UNIT"'))
        self.assertLess(mark, body.index("btcoex restore"))
        self.assertLess(body.index('systemctl stop "$COEX_UNIT"'), body.index("btcoex restore"))
        write = function(helper_text(), "write_off_mark")
        self.assertLess(write.index('>"$OFF_MARK.new"'), write.index('mv -f "$OFF_MARK.new" "$OFF_MARK"'))
        self.assertIn('chmod 644 "$OFF_MARK.new"', write)

    def test_coex_on_without_systemd_only_removes_the_marker(self):
        # A chroot or image build: the chip seen from there is the build
        # host's (as for coex-off), and there is no service to restart.
        body = branch("coex-on")
        start = body.index("if ! systemd_running; then")
        nosd = body[start:body.index("    fi\n", start)]
        self.assertLess(start, body.index("btcoex check"))
        self.assertIn('rm -f "$OFF_MARK" "$OFF_MARK.new"', nosd)
        self.assertIn("exit 0", nosd)
        self.assertNotIn("systemctl", nosd)
        self.assertNotIn("btcoex", nosd)

    def test_coex_on_checks_before_changing_anything(self):
        body = branch("coex-on")
        body = body[body.index("btcoex check") - 4:]   # with systemd
        first_change = body.index('rm -f "$OFF_MARK"')
        self.assertLess(body.index("btcoex check"), first_change)
        self.assertLess(body.index("LoadState"), first_change)
        self.assertLess(first_change, body.index('systemctl restart "$COEX_UNIT"'))
        self.assertLess(body.index('systemctl restart "$COEX_UNIT"'), body.index("btcoex wait"))
        self.assertIn("exit 6", body)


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
        self.stand_in(os.path.join(self.bin, "deb-systemd-invoke"), "deb-systemd-invoke", 0)
        self.helper = os.path.join(self.tmp, "airkeys-zero-bluetooth")
        self.set_helper(0)

    def stand_in(self, path, name, status, say=""):
        with open(path, "w") as f:
            f.write('#!/bin/sh\necho "%s $*" >> "%s"\n%sexit %d\n'
                    % (name, self.log, 'echo "%s" >&2\n' % say if say else "", status))
        os.chmod(path, 0o755)

    def systemctl(self, status):
        self.stand_in(os.path.join(self.bin, "systemctl"), "systemctl", status)

    def set_helper(self, status, say=""):
        """The installed helper's stand-in: logs "helper <action>"."""
        self.stand_in(self.helper, "helper", status, say)

    def prerm(self, *args, stderr=False):
        if os.path.exists(self.log):
            os.remove(self.log)
        script = (read("prerm").replace("/run/systemd/system", self.systemd)
                  .replace(HELPER, self.helper))
        r = subprocess.run([shutil.which("sh"), "-c", script, "prerm"] + list(args),
                           capture_output=True, text=True, env={"PATH": self.bin}, timeout=30)
        calls = []
        if os.path.exists(self.log):
            with open(self.log) as f:
                calls = f.read().splitlines()
        if stderr:
            return r.returncode, calls, r.stderr
        return r.returncode, calls

    def test_downgrade_below_the_chip_check_drops_a_pending_one(self):
        # ... and, older than coexistence too, puts the chip's values back.
        for old in ("0.2.0", "0.1.1", "0.2.0~test1"):
            self.assertEqual(self.prerm("upgrade", old),
                             (0, ["helper coex-uninstall",
                                  "systemctl stop airkeys-zero-btcheck.timer"]), old)

    def test_downgrade_below_coexistence(self):
        # 0.2.1~test1 has the chip check but not the coexistence service.
        self.assertEqual(self.prerm("upgrade", "0.2.1~test1"), (0, ["helper coex-uninstall"]))

    def test_upgrade_keeps_it(self):
        # The new version's postinst replaces the check after configuring,
        # and restarts the coexistence service.
        # A running desktop pause is left alone too: the app ends it.
        for new in ("0.2.1~test2", "0.2.1~test3", "0.2.1", "0.2.2", "0.3.0", "1.0"):
            self.assertEqual(self.prerm("upgrade", new), (0, []), new)

    def test_remove(self):
        # A desktop pause still running ends first (systemd then starts
        # LightDM again); then the Bluetooth setup is undone; coexistence
        # once AirKeys' service (which starts it) is stopped.
        self.assertEqual(self.prerm("remove"), (0, [
            "systemctl stop airkeys-zero-desktop-pause.service",
            "helper disable",
            "deb-systemd-invoke stop airkeys-zero.service",
            "systemctl stop airkeys-zero-btcheck.timer",
            "helper coex-uninstall"]))
        os.rmdir(self.systemd)
        self.assertEqual(self.prerm("remove"), (0, ["helper disable", "helper coex-uninstall"]))

    def test_remove_without_the_helper(self):
        os.remove(self.helper)
        self.assertEqual(self.prerm("remove"), (0, [
            "systemctl stop airkeys-zero-desktop-pause.service",
            "deb-systemd-invoke stop airkeys-zero.service",
            "systemctl stop airkeys-zero-btcheck.timer"]))

    def test_remove_when_ending_the_pause_fails(self):
        # No pause running (systemctl says so with an error): nothing else
        # changes, and the removal goes on.
        self.systemctl(5)
        rc, calls, err = self.prerm("remove", stderr=True)
        self.assertEqual((rc, calls[:2]), (0, ["systemctl stop airkeys-zero-desktop-pause.service",
                                               "helper disable"]))
        self.assertEqual(err, "")

    def test_helper_failures_never_fail_it(self):
        # The helper's own warning is shown (dpkg's output); nothing stops.
        self.set_helper(1, say="the chip could not be reached")
        rc, calls, err = self.prerm("remove", stderr=True)
        self.assertEqual((rc, calls[-1]), (0, "helper coex-uninstall"))
        self.assertIn("the chip could not be reached", err)
        rc, calls, err = self.prerm("upgrade", "0.2.1~test1", stderr=True)
        self.assertEqual((rc, calls), (0, ["helper coex-uninstall"]))
        self.assertIn("the chip could not be reached", err)

    def test_never_fails(self):
        self.systemctl(1)
        self.assertEqual(self.prerm("upgrade", "0.2.0")[0], 0)
        os.rmdir(self.systemd)                  # not under systemd: no timer to stop
        self.assertEqual(self.prerm("upgrade", "0.2.0"), (0, ["helper coex-uninstall"]))


@unittest.skipUnless(os.name == "posix" and shutil.which("sh"), "needs a POSIX shell")
class HelperCoexTest(unittest.TestCase):
    """The helper's coexistence actions, run with sh against stand-ins: its
    /etc and /run paths moved into a temporary directory, and stand-ins for
    id, flock, systemctl and the python3 that runs btcoex. systemctl and
    btcoex log their arguments and whether the OFF marker was there."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = os.path.join(self.tmp, "bin")
        self.answers = os.path.join(self.tmp, "answers")       # <name>: its exit status
        for d in (self.bin, self.answers, os.path.join(self.tmp, "run", "systemd", "system"),
                  self.tmp + btcoex.RUNDIR):
            os.makedirs(d)
        self.log = os.path.join(self.tmp, "calls")
        self.mark = self.tmp + btcoex.OFF_MARK
        self.rundir = self.tmp + btcoex.RUNDIR
        self.uid(0)
        self.tool("id", 'cat "%s/uid"' % self.tmp)
        self.tool("flock", "exit 0")
        self.tool("systemctl", '\n'.join((
            'mark=no; [ -e "%s" ] && mark=yes' % self.mark,
            'echo "systemctl $* mark=$mark" >> "%s"' % self.log,
            'case "$*" in *LoadState*) cat "%s/loadstate" 2>/dev/null || echo loaded ;; esac'
            % self.tmp,
            'exit $(cat "%s/systemctl" 2>/dev/null || echo 0)' % self.answers)))
        # The btcoex word is the one in main(["..."]) of the -c code ($4).
        self.python = os.path.join(self.tmp, "python3")
        self.tool(self.python, '\n'.join((
            r"""w=$(printf '%s\n' "$4" | sed -n 's/.*main(\["\([a-z]*\)"\]).*/\1/p')""",
            'mark=no; [ -e "%s" ] && mark=yes' % self.mark,
            'echo "btcoex $w mark=$mark" >> "%s"' % self.log,
            'exit $(cat "%s/$w" 2>/dev/null || echo 0)' % self.answers)))

    def tool(self, name, body):
        path = name if os.path.isabs(name) else os.path.join(self.bin, name)
        with open(path, "w") as f:
            f.write("#!/bin/sh\n%s\n" % body)
        os.chmod(path, 0o755)

    def uid(self, n):
        with open(os.path.join(self.tmp, "uid"), "w") as f:
            f.write("%d\n" % n)

    def answer(self, name, status):
        with open(os.path.join(self.answers, name), "w") as f:
            f.write("%d\n" % status)

    def put(self, path, text="x\n"):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def no_systemd(self):
        os.rmdir(os.path.join(self.tmp, "run", "systemd", "system"))

    def helper(self, *args):
        text = helper_text()
        path_line = "\nPATH=/usr/sbin:/usr/bin:/sbin:/bin\n"
        self.assertEqual(text.count(path_line), 1)
        text = text.replace(path_line, "\nPATH=%s:/usr/bin:/bin\n" % self.bin)
        text = (text.replace("/usr/bin/python3", self.python)
                .replace("/run/", self.tmp + "/run/").replace("/etc/", self.tmp + "/etc/"))
        if os.path.exists(self.log):
            os.remove(self.log)
        r = subprocess.run([shutil.which("sh"), "-c", text, "airkeys-zero-bluetooth"] + list(args),
                           capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"},
                           timeout=30)
        calls = []
        if os.path.exists(self.log):
            with open(self.log) as f:
                calls = f.read().splitlines()
        return r, calls

    # coex-off
    def test_coex_off_marker_first(self):
        session, status = self.rundir + "/session.json", self.rundir + "/status.json"
        self.put(session)
        self.put(status)
        r, calls = self.helper("coex-off")
        self.assertEqual((r.returncode, r.stdout), (0, "off\n"), r.stderr)
        self.assertEqual(calls, ["systemctl stop airkeys-zero-coex.service mark=yes",
                                 "btcoex restore mark=yes"])
        with open(self.mark) as f:
            self.assertTrue(f.read().startswith("# "))
        self.assertEqual(stat.S_IMODE(os.stat(self.mark).st_mode), 0o644)
        self.assertFalse(os.path.exists(self.mark + ".new"))
        self.assertFalse(os.path.exists(session))          # the values are the chip's own again
        self.assertTrue(os.path.exists(status))             # the app checks the marker first
        # Its own lock, never the Bluetooth one.
        self.assertTrue(os.path.exists(self.tmp + "/run/airkeys-zero-coex.lock"))
        self.assertFalse(os.path.exists(self.tmp + "/run/airkeys-zero-bluetooth.lock"))

    def test_coex_off_when_the_values_cannot_be_put_back(self):
        session = self.rundir + "/session.json"
        self.put(session)
        self.answer("restore", 1)
        r, calls = self.helper("coex-off")
        self.assertEqual(r.returncode, 1)
        self.assertIn("off from now on; the chip's own values come back when the CardputerZero "
                      "restarts", r.stderr)
        self.assertTrue(os.path.exists(self.mark))
        self.assertTrue(os.path.exists(session))            # still knows the values are AirKeys'

    def test_coex_off_with_the_wifi_not_connected(self):
        # restore 4: off (mode 0), but the chip's other values only come
        # back at restart. Off all the same; the record is kept.
        session = self.rundir + "/session.json"
        self.put(session)
        self.answer("restore", 4)
        r, calls = self.helper("coex-off")
        self.assertEqual((r.returncode, r.stdout), (0, "off\n"), r.stderr)
        self.assertTrue(os.path.exists(self.mark))
        self.assertTrue(os.path.exists(session))

    def test_coex_off_without_systemd(self):
        self.no_systemd()
        r, calls = self.helper("coex-off")
        self.assertEqual((r.returncode, r.stdout, calls), (0, "off\n", []), r.stderr)
        self.assertTrue(os.path.exists(self.mark))

    def test_coex_off_cannot_write_the_marker(self):
        self.put(self.tmp + "/etc")                         # a file: no directory in it
        r, calls = self.helper("coex-off")
        self.assertEqual((r.returncode, calls), (1, []))
        self.assertIn("nothing was changed", r.stderr)

    # coex-on
    def test_coex_on(self):
        self.put(self.mark)
        r, calls = self.helper("coex-on")
        self.assertEqual((r.returncode, r.stdout), (0, "on\n"), r.stderr)
        self.assertEqual(calls, [
            "btcoex check mark=yes",
            "systemctl show -p LoadState --value airkeys-zero-coex.service mark=yes",
            "systemctl reset-failed airkeys-zero-coex.service mark=no",
            "systemctl restart airkeys-zero-coex.service mark=no",
            "btcoex wait mark=no"])
        self.assertFalse(os.path.exists(os.path.dirname(self.mark)))

    def test_coex_on_saved(self):
        self.put(self.mark)
        self.answer("wait", 4)
        r, calls = self.helper("coex-on")
        self.assertEqual((r.returncode, r.stdout), (0, "saved: applies when the WiFi connects\n"))

    def test_coex_on_without_systemd(self):
        # A chroot or image build, like coex-off: the chip seen from there
        # is the build host's; removing the marker is all.
        self.no_systemd()
        self.put(self.mark)
        self.answer("check", 6)                             # (the build host has no CYW43439)
        r, calls = self.helper("coex-on")
        self.assertEqual((r.returncode, r.stdout, calls),
                         (0, "saved: applies when the CardputerZero starts\n", []), r.stderr)
        self.assertFalse(os.path.exists(self.mark))
        self.assertFalse(os.path.exists(os.path.dirname(self.mark)))

    def test_coex_on_not_taken_yet(self):
        # Left on (the default): the service keeps trying by itself.
        self.put(self.mark)
        self.answer("wait", 1)
        r, calls = self.helper("coex-on")
        self.assertEqual(r.returncode, 1)
        self.assertIn("journalctl -u airkeys-zero-coex", r.stderr)
        self.assertFalse(os.path.exists(self.mark))
        self.assertEqual(calls[-1], "btcoex wait mark=no")

    def test_coex_on_not_the_built_in_chip(self):
        self.put(self.mark)
        self.answer("check", 6)
        r, calls = self.helper("coex-on")
        self.assertEqual((r.returncode, calls), (6, ["btcoex check mark=yes"]))
        self.assertTrue(os.path.exists(self.mark))
        self.assertIn("nothing was changed", r.stderr)

    def test_coex_on_unit_not_loaded(self):
        self.put(self.mark)
        self.put(os.path.join(self.tmp, "loadstate"), "not-found\n")
        r, calls = self.helper("coex-on")
        self.assertEqual(r.returncode, 1)
        self.assertTrue(os.path.exists(self.mark))
        self.assertFalse(any("restart" in c for c in calls), calls)

    # coex-uninstall
    def test_coex_uninstall(self):
        files = [self.mark] + [self.rundir + "/" + n for n in
                               ("session.json", "status.json", "limit.json", "status.json.new")]
        for restore in (0, 1):
            for path in files:
                self.put(path)
            self.answer("restore", restore)
            r, calls = self.helper("coex-uninstall")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(calls, ["systemctl stop airkeys-zero-coex.service mark=yes",
                                     "btcoex restore mark=yes"])
            self.assertEqual(restore == 1, "warning" in r.stderr, r.stderr)
            for path in files:
                self.assertFalse(os.path.exists(path), path)
            self.assertFalse(os.path.exists(self.rundir))
            self.assertFalse(os.path.exists(os.path.dirname(self.mark)))
            # Nothing left in /run: its lock goes too.
            self.assertFalse(os.path.exists(self.tmp + "/run/airkeys-zero-coex.lock"))
            os.mkdir(self.rundir)

    def test_coex_uninstall_without_systemd(self):
        self.no_systemd()
        self.put(self.mark)
        r, calls = self.helper("coex-uninstall")
        self.assertEqual((r.returncode, calls), (0, []), r.stderr)
        self.assertFalse(os.path.exists(self.mark))

    # anyone
    def test_root_actions_need_root(self):
        self.uid(1000)
        self.put(self.mark)
        for action in ("coex-on", "coex-off", "coex-uninstall"):
            r, calls = self.helper(action)
            self.assertEqual((r.returncode, calls), (1, []), action)
            self.assertIn("run it as root", r.stderr)
            self.assertTrue(os.path.exists(self.mark))

    def test_coex_status_for_any_user(self):
        self.uid(1000)
        r, calls = self.helper("coex-status")
        self.assertEqual((r.returncode, calls), (0, ["btcoex status mark=no"]), r.stderr)
        self.answer("status", 3)
        self.assertEqual(self.helper("coex-status")[0].returncode, 3)

    def test_usage(self):
        for args in (("coex-bogus",), ("coex-on", "x"), ()):
            r, calls = self.helper(*args)
            self.assertEqual((r.returncode, calls), (2, []), args)


# ---------------------------------------------------------------- 0.3.0 voice
def fetch_pins():
    """fetch-vosk.sh's pins, {name: value}: the one place they are kept."""
    return dict(re.findall(r"^([A-Z0-9_]+_SHA256)=([0-9a-f]{64})$",
                           read_file("scripts", "fetch-vosk.sh"), re.M))


def control_fields():
    """packaging/debian/control as {field: value}, continuation lines joined."""
    fields, key = {}, None
    for line in read("control").splitlines():
        if line.startswith(" ") and key:
            fields[key] += "\n" + line
        else:
            key, _, value = line.partition(":")
            fields[key] = value.strip()
    return fields


def app_builder():
    import json
    with open(os.path.join(ROOT, "app-builder.json"), encoding="utf-8") as f:
        return json.load(f)


class VoicePackagingTest(unittest.TestCase):
    """What 0.3.0's voice dictation adds to the package: the native speech
    library (so the package is arm64), the voice worker, the desktop pause
    helper and the third-party notices."""

    def installs(self):
        lines = [l.strip() for l in logical_lines(read_file("scripts", "build-deb.sh"))]
        return [l.split() for l in lines if l.startswith("install -m ")]

    def where(self, path):
        found = [(words[2], words[-1]) for words in self.installs() if path in words]
        self.assertEqual(len(found), 1, path)
        return found[0]

    def test_new_files_and_their_modes(self):
        self.assertEqual(self.where('"$LIBVOSK"'), ("644", '"$ROOT/usr/lib/airkeys-zero/"'))
        self.assertEqual(self.where("packaging/bin/airkeys-zero-voice"),
                         ("755", '"$ROOT/usr/lib/airkeys-zero/"'))
        self.assertEqual(self.where("packaging/bin/airkeys-zero-desktop"), ("755", '"$ROOT/usr/bin/"'))
        self.assertEqual(self.where("packaging/THIRD-PARTY-NOTICES"),
                         ("644", '"$ROOT/usr/share/doc/airkeys-zero/"'))
        self.assertIn("\nLIBVOSK=.cache/vosk/libvosk.so\n", read_file("scripts", "build-deb.sh"))

    def test_only_the_pinned_library_is_packaged(self):
        # build-deb runs fetch-vosk.sh (a no-op when the cache matches), then
        # checks the last pin itself, read from fetch-vosk.sh.
        text = read_file("scripts", "build-deb.sh")
        self.assertIn("\nPIN=$(sed -n 's/^PATCHED_SHA256=//p' scripts/fetch-vosk.sh)\n", text)
        self.assertIn("bash scripts/fetch-vosk.sh\n", text)
        check = text.index('!= "$PIN" ]')
        self.assertLess(text.index("bash scripts/fetch-vosk.sh"), check)
        self.assertLess(check, text.index('install -m 644 "$LIBVOSK"'))
        self.assertEqual(sorted(fetch_pins()), ["PATCHED_SHA256", "SO_SHA256", "WHEEL_SHA256",
                                                "ZIP_SHA256"])
        self.assertNotIn("patchelf", text)

    def test_file_name_follows_the_control_file(self):
        # The store wants <package>_<version>_<architecture>.deb.
        text = read_file("scripts", "build-deb.sh")
        self.assertIn("\nARCH=$(sed -n 's/^Architecture: *//p' packaging/debian/control)\n", text)
        self.assertIn('\nOUT="dist/airkeys-zero_${VERSION}_${ARCH}.deb"\n', text)
        self.assertNotIn("_all.deb", text)

    def test_control(self):
        f = control_fields()
        self.assertEqual(f["Architecture"], "arm64")       # libvosk.so is aarch64 code
        depends = [d.strip() for d in f["Depends"].split(",")]
        # What libvosk.so needs (GLIBC_2.17, GLIBCXX_3.4.18, GCC_4.2.0), all
        # part of every Debian 13 system: installable offline. Not libatomic1
        # (fetch-vosk.sh drops that need), nor any audio package.
        for dep in ("libc6 (>= 2.17)", "libgcc-s1", "libstdc++6"):
            self.assertIn(dep, depends)
        self.assertFalse([d for d in depends if re.match(r"(libatomic|pipewire|alsa|pulse)", d)])
        self.assertEqual(f["Recommends"], "sudo")
        self.assertEqual(f["Suggests"], "pipewire-bin")     # pw-record: the microphone
        self.assertIn("voice dictation", f["Description"])
        for line in f["Description"].splitlines()[1:]:
            self.assertTrue(line.startswith(" ") and len(line) <= 80, line)
        self.assertNotIn("\r", read("control"))

    def test_desktop_pause_ends_on_remove_only(self):
        lines = [l.strip() for l in read("prerm").splitlines()]
        stop = "systemctl stop airkeys-zero-desktop-pause.service >/dev/null 2>&1 || true"
        self.assertEqual(lines.count(stop), 1)
        text = read("prerm")
        at = text.index(stop)
        self.assertLess(text.index('if [ "$1" = "remove" ]'), at)
        self.assertLess(at, text.index('if [ "$1" = "upgrade" ]'))
        self.assertLess(at, text.index("airkeys-zero-bluetooth disable"))
        for name in MAINTAINER:
            self.assertNotIn("airkeys-zero-desktop pause", read(name), name)

    def test_maintainer_scripts_leave_home_alone(self):
        # Downloaded voice models stay on removal (in the user's home: never
        # touched by a package).
        for name in MAINTAINER:
            text = read(name)
            self.assertNotIn(".local/share", text, name)
            self.assertNotIn("/home", text, name)

    def test_voice_launcher(self):
        text = read_file("packaging", "bin", "airkeys-zero-voice")
        self.assertNotIn("\r", text)
        self.assertTrue(text.startswith("#!/usr/bin/python3 -IB\n"))
        self.assertIn("\nfrom airkeys.voice_worker import main", text)
        compile(text, "airkeys-zero-voice", "exec")

    def test_desktop_helper_is_a_shell_script(self):
        text = read_file("packaging", "bin", "airkeys-zero-desktop")
        self.assertNotIn("\r", text)
        self.assertTrue(text.startswith("#!/bin/sh\n"))

    @unittest.skipUnless(shutil.which("sh") and os.name == "posix", "needs a POSIX shell")
    def test_shell_syntax(self):
        for path in (("packaging", "bin", "airkeys-zero-desktop"), ("scripts", "build-deb.sh"),
                     ("scripts", "fetch-vosk.sh"), ("scripts", "device_smoke_test.sh")):
            shell = "sh" if path[-1] == "airkeys-zero-desktop" else "bash"
            if not shutil.which(shell):
                continue
            r = subprocess.run([shell, "-n", os.path.join(ROOT, *path)],
                               capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, (path, r.stderr))


class NoticesTest(unittest.TestCase):
    """THIRD-PARTY-NOTICES: what Apache-2.0 and the BSD licences ask for, and
    the library's provenance as fetch-vosk.sh pins it."""

    def setUp(self):
        self.text = read_file("packaging", "THIRD-PARTY-NOTICES")

    def test_plain_text(self):
        self.assertNotIn("\r", self.text)
        self.text.encode("ascii")

    def test_provenance(self):
        for name, value in fetch_pins().items():
            self.assertIn(value, self.text, name)
        self.assertIn(re.search(r"^WHEEL_URL=(\S+)$", read_file("scripts", "fetch-vosk.sh"),
                                re.M).group(1), self.text)
        self.assertIn("cf2560c9f8a49d3d366b433fdabd78c518231bec", self.text)   # tag v0.3.45
        # The one change to the file (Apache-2.0 4(b)), stated.
        self.assertIn("libatomic.so.1", self.text)
        self.assertIn("No code was\nchanged.", self.text)

    def test_every_component(self):
        for word in ("Vosk API 0.3.45", "Alpha Cephei Inc.", "Kaldi", "Individual Contributors",
                     "Copyright 2005-2020 Google LLC", "OpenBLAS 0.3.20",
                     "The OpenBLAS Project", "CLAPACK 3.2.1", "The University of Tennessee",
                     "AT&T, Lucent Technologies and Bellcore"):
            self.assertIn(word, self.text)
        self.assertIn("TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION", self.text)
        self.assertGreaterEqual(self.text.count("END OF TERMS AND CONDITIONS"), 1)

    def test_models_source(self):
        from airkeys import voicemodels
        self.assertIn(voicemodels.RELEASE.replace("/download/", "/tag/").rstrip("/"), self.text)
        self.assertNotIn("alphacephei.com", self.text)


class StoreMetadataTest(unittest.TestCase):
    """app-builder.json as the store's store_meta_policy.py and our own
    disclosure rules see it."""

    PERMISSIONS = ("camera", "microphone", "imu", "network", "additional_hardware",
                   "background_service", "external_display")

    def setUp(self):
        self.meta = app_builder()
        self.store = self.meta["store"]

    def test_version(self):
        from airkeys import __version__
        self.assertEqual(self.meta["version"], __version__)

    def test_permissions(self):
        perms = self.store["permissions"]
        self.assertEqual(sorted(perms), sorted(self.PERMISSIONS))
        self.assertTrue(all(isinstance(v, bool) for v in perms.values()))
        self.assertTrue(perms["microphone"])                # voice dictation
        self.assertTrue(perms["network"])                   # updates, voice models
        self.assertTrue(perms["background_service"])
        self.assertFalse(perms["camera"])

    def test_summaries(self):
        for summary in (self.store["summary"], self.store["locales"]["es"]["summary"]):
            self.assertLessEqual(len(summary.strip()), 80, summary)

    def test_disclosures(self):
        en = self.store["description"]
        es = self.store["locales"]["es"]["description"]
        for text in (en, es):
            for word in ("Ctrl+Alt+V", "Vosk", "Kaldi", "Apache-2.0", "THIRD-PARTY-NOTICES",
                         "GitHub", "github.com", "release-assets.githubusercontent.com",
                         "airkeys-zero-desktop", "sudo", "HDMI", "40 MB"):
                self.assertIn(word, text)
            self.assertNotIn("alphacephei", text)
        for words in (("microphone", "never saves the audio", "off until", "only if you accept",
                       "never done while an HDMI screen is connected", "apps open on that desktop close",
                       "keeps the downloaded models", "Nothing you type or say"),):
            for word in words:
                self.assertIn(word, en)
        for word in ("micrófono", "nunca guarda el audio", "desactivado hasta", "solo si lo aceptas",
                     "Nunca se hace con una pantalla HDMI", "se cierran", "los modelos descargados se quedan",
                     "nada de lo que escribes o dices"):
            self.assertIn(word, es)

    def test_never_says_the_wifi_is_slower(self):
        for text in (self.store["description"], self.store["locales"]["es"]["description"]):
            self.assertIsNone(re.search(r"slow|lent[oa]", text, re.I))

    def test_docs_and_screens_never_say_the_wifi_is_slower(self):
        # No paragraph of the user docs, and no on-screen text, that names the
        # WiFi says slow / lento (the dictation's "slow" lines never name it).
        import glob
        from airkeys.i18n import TEXTS
        wifi, slow = re.compile(r"wi-?fi", re.I), re.compile(r"slow|lent[oa]s?\b", re.I)
        names = ["README.md", "README.es.md", "CHANGELOG.md", "SECURITY.md"]
        paths = [os.path.join(ROOT, n) for n in names] + sorted(
            glob.glob(os.path.join(ROOT, "docs", "*.md")))
        self.assertGreaterEqual(len(paths), 6)
        for path in paths:
            with open(path, encoding="utf-8") as f:
                for para in re.split(r"\n\s*\n", f.read()):
                    if wifi.search(para):
                        self.assertIsNone(slow.search(para), (os.path.basename(path), para[:80]))
        for lang, table in TEXTS.items():
            for key, text in table.items():
                if wifi.search(text):
                    self.assertIsNone(slow.search(text), (lang, key))

    def test_screenshots(self):
        import struct
        shots = self.store["screenshots"]
        self.assertLessEqual(len(shots), 6)
        # czdev flattens them to screenshots/<file name>: names must differ.
        self.assertEqual(len({os.path.basename(p) for p in shots}), len(shots))
        for rel in shots:
            with open(os.path.join(ROOT, rel), "rb") as f:
                head = f.read(24)
            self.assertEqual(head[:8], b"\x89PNG\r\n\x1a\n", rel)
            self.assertEqual(struct.unpack(">II", head[16:24]), (320, 170), rel)


@unittest.skipUnless(os.name == "posix" and hasattr(__import__("socket"), "AF_UNIX"),
                     "needs Unix sockets")
class FakeDaemonTest(unittest.TestCase):
    """scripts/fake_daemon.py (the smoke test's airkeysd) answers typing
    batches as airkeysd does, so the device smoke test can dictate."""

    def setUp(self):
        import socket
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, "s")
        self.proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "scripts", "fake_daemon.py"),
                                      self.path, "20"])
        self.addCleanup(self.proc.wait, 5)
        self.addCleanup(self.proc.kill)
        for _ in range(100):
            if os.path.exists(self.path):
                break
            __import__("time").sleep(0.05)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(self.sock.close)
        self.sock.connect(self.path)
        self.sock.settimeout(5)

    def receive(self):
        import json
        msg = self.sock.recv(4096)
        self.assertEqual(msg[:1], b"J")
        return json.loads(msg[1:])

    def test_typing(self):
        from airkeys import ipc
        status = self.receive()
        self.assertEqual(status["features"], [ipc.FEATURE_TYPE])
        self.assertEqual(status["state"], "connected")
        press = bytes([0, 0, 4, 0, 0, 0, 0, 0])
        self.sock.send(ipc.typing(7, [press, bytes(8)] * 3))
        self.assertEqual(self.receive(), {"ev": ipc.TYPED, "id": 7, "result": ipc.TYPED_DONE,
                                          "sent": 6})
        # A malformed T gets no answer; type_stop cancels what is queued.
        self.sock.send(b"T\x01\x00" + bytes(5))
        self.sock.send(ipc.typing(8, [press, bytes(8)] * 250))
        self.sock.send(ipc.typing(9, [press, bytes(8)]))
        self.sock.send(ipc.command(ipc.TYPE_STOP))
        first, second = self.receive(), self.receive()
        self.assertEqual((first["id"], first["result"]), (8, ipc.TYPED_CANCELLED))
        self.assertLess(first["sent"], 500)
        self.assertEqual(second, {"ev": ipc.TYPED, "id": 9, "result": ipc.TYPED_CANCELLED,
                                  "sent": 0})
        # Any other key report cancels too.
        self.sock.send(ipc.typing(10, [press, bytes(8)] * 250))
        self.sock.send(b"K" + bytes(8))
        self.assertEqual(self.receive()["result"], ipc.TYPED_CANCELLED)


if __name__ == "__main__":
    unittest.main()
