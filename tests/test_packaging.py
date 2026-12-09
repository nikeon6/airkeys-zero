"""The Debian maintainer scripts and what the package ships, as the
CardputerZero Store's checks see them, plus the Bluetooth chip check that
postinst schedules after an update and the WiFi/Bluetooth coexistence
service with its root helper actions (0.2.1). The shell parts run only on
POSIX, against stand-in commands: nothing here talks to systemd or a chip."""

import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys import btcoex, btsetup  # noqa: E402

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

    def test_bluetooth_is_restarted_after_a_reinstall_too(self):
        # Removed and installed again, dpkg gives postinst the old version.
        # AirKeys' service not running before tells that bluetoothd has the
        # HID channels first (seen with real systemd and dpkg: without this,
        # no PC could connect until the next restart).
        text = read("postinst")
        asked = text.index("systemctl is-active --quiet airkeys-zero.service || ran=no")
        restarted = text.index("deb-systemd-invoke restart airkeys-zero.service")
        used = text.index('{ [ "$ran" = no ] || dpkg --compare-versions "${2:-}" lt 0.3.1; }')
        self.assertLess(asked, restarted)
        self.assertLess(restarted, used)
        self.assertLess(used, text.index("try-restart bluetooth.service", used))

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

    def test_enable_ends_with_the_own_service_and_disable_never_touches_it(self):
        # Both ways "enable" succeeds (already applied, and just applied).
        body = branch("enable")
        self.assertEqual(body.count("echo enabled\n"), 2)
        self.assertEqual(len(re.findall(r"^ *echo enabled\n *own_service \|\| exit 4\n", body, re.M)), 2)
        self.assertEqual(helper_text().count("own_service ||"), 2)
        self.assertEqual(btsetup.HELPER_NO_SERVICE, 4)      # (its own status: see btsetup)
        self.assertEqual(helper_value("UNIT"), "airkeys-zero.service")
        self.assertIn('"AIRKEYS_SOCKET", "%s"' % helper_value("SOCKET"), read_file("airkeys", "ipc.py"))
        self.assertNotIn("UNIT", branch("disable"))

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
class HelperEnableTest(unittest.TestCase):
    """The helper's "enable" and "disable", run with sh: its /etc, /run and
    /proc paths moved into a temporary directory, the real BlueZ option parser
    (airkeys/btsetup.py), and a systemctl stand-in that keeps the two services'
    state in files and logs every call."""

    OWN, BT = "airkeys-zero.service", "bluetooth.service"
    RUNNING = "enabled\nAirKeys' service is running\n"
    LATER = "enabled\nAirKeys' service starts when Bluetooth does\n"
    ENABLE, START = "--quiet enable " + OWN, "start " + OWN

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = os.path.join(self.tmp, "bin")
        self.conf = self.tmp + "/etc/systemd/system/bluetooth.service.d/airkeys-zero.conf"
        self.daemon = os.path.join(self.tmp, "bluetoothd")
        self.socket = self.tmp + "/run/airkeys-zero/hid.sock"
        for d in (self.bin, self.tmp + "/run/systemd/system", self.tmp + "/proc/77",
                  os.path.dirname(self.socket)):
            os.makedirs(d)
        # A real socket file: the stand-in airkeysd makes its own by linking it.
        with socket.socket(socket.AF_UNIX) as s:
            s.bind(self.tmp + "/sock")
        self.log = os.path.join(self.tmp, "calls")
        self.sleeps = os.path.join(self.tmp, "sleeps")
        self.tool(self.daemon, "exit 0")
        self.tool("id", "echo 0")
        self.tool("flock", "exit 0")
        self.tool("stat", "echo 0")                 # the fake bluetoothd is root's
        self.tool("sleep", 'echo "$*" >> "%s"' % self.sleeps)
        # A file per service and fact: own.enabled holds is-enabled's word,
        # own.active and bt.active exist while they run, and "refuse" holds
        # the calls that fail. With "broken", airkeysd ends before it makes its
        # socket. A Bluetooth restart runs the saved setting.
        self.tool("systemctl", r"""
cd "%(tmp)s"; echo "$*" >> calls
! grep -qxF -- "$*" refuse 2>/dev/null || { echo refused >&2; exit 1; }
argv="%(daemon)s"; [ ! -e "%(conf)s" ] || argv="$argv --noplugin=input"
[ ! -e override ] || argv="%(daemon)s -d"
case "$*" in
"is-enabled airkeys-zero.service") cat own.enabled; grep -q enabled own.enabled ;;
"is-active --quiet airkeys-zero.service") [ -e own.active ] ;;
"is-active --quiet bluetooth.service") [ -e bt.active ] ;;
"show -p LoadState --value bluetooth.service") cat bt.load ;;
"show -p ExecStart --value bluetooth.service") echo "{ path=x ; argv[]=$argv ; ignore_errors=no }" ;;
"is-failed --quiet bluetooth.service") exit 1 ;;
"try-restart bluetooth.service") [ ! -e bt.active ] || echo "$argv" | tr ' ' '\000' > proc/77/cmdline ;;
"--quiet enable airkeys-zero.service") echo enabled > own.enabled ;;
"start airkeys-zero.service") : > own.active; [ -e broken ] || ln -f sock "%(socket)s" ;;
esac""" % {"tmp": self.tmp, "conf": self.conf, "daemon": self.daemon, "socket": self.socket})
        self.put("proc/77/comm", "bluetoothd\n")
        self.put("proc/77/cmdline", self.daemon + "\0")
        self.put("bt.load", "loaded\n")
        self.put("bt.active")
        self.own("disabled", False)             # as Gh0st OS left 0.3.0

    def tool(self, name, body):
        path = os.path.join(self.bin, name)     # (an absolute name stays as it is)
        with open(path, "w") as f:
            f.write("#!/bin/sh\n%s\n" % body)
        os.chmod(path, 0o755)

    def put(self, name, text=""):
        with open(os.path.join(self.tmp, name), "w") as f:
            f.write(text)

    def own(self, enabled, active):
        self.put("own.enabled", enabled + "\n")
        for path in (self.tmp + "/own.active", self.socket):
            if os.path.lexists(path):
                os.remove(path)
        if active:
            self.put("own.active")
            os.link(self.tmp + "/sock", self.socket)

    def helper(self, action):
        """(exit status, stdout, stderr); self.calls: the systemctl calls."""
        text = helper_text()
        for old, new in (("\nPATH=/usr/sbin:/usr/bin:/sbin:/bin\n", "\nPATH=%s:/usr/bin:/bin\n" % self.bin),
                         ("/usr/libexec/bluetooth/bluetoothd", self.daemon),
                         ("/usr/bin/python3", sys.executable),
                         ("/usr/lib/airkeys-zero", os.path.abspath(ROOT)),
                         ("/proc/", self.tmp + "/proc/"), ("/run/", self.tmp + "/run/"),
                         ("/etc/", self.tmp + "/etc/")):
            self.assertIn(old, text)
            text = text.replace(old, new)
        for path in (self.log, self.sleeps):
            if os.path.exists(path):
                os.remove(path)
        r = subprocess.run([shutil.which("sh"), "-c", text, "airkeys-zero-bluetooth", action],
                           capture_output=True, text=True, timeout=60)
        self.calls = []
        if os.path.exists(self.log):
            with open(self.log) as f:
                self.calls = f.read().splitlines()
        return r.returncode, r.stdout, r.stderr

    def own_state(self):
        with open(self.tmp + "/own.enabled") as f:
            return f.read().strip(), os.path.exists(self.tmp + "/own.active")

    def restarts(self):
        return [c for c in self.calls if re.search(r"(^|-)restart |^stop |^daemon-reload", c)]

    def waited(self):
        """How many times, and how many seconds in all, the helper waited."""
        if not os.path.exists(self.sleeps):
            return 0, 0
        with open(self.sleeps) as f:
            naps = [float(l) for l in f.read().split()]
        return len(naps), sum(naps)

    def test_one_command_is_enough(self):
        self.assertEqual(self.helper("enable"), (0, self.RUNNING, ""))
        self.assertTrue(os.path.exists(self.conf))
        self.assertEqual(self.own_state(), ("enabled", True))
        # AirKeys' service last, once Bluetooth runs with the setting.
        self.assertLess(self.calls.index("try-restart bluetooth.service"), self.calls.index(self.ENABLE))
        self.assertLess(self.calls.index(self.ENABLE), self.calls.index(self.START))

    def test_already_applied_but_the_service_is_not_running(self):
        self.helper("enable")
        for enabled in ("disabled", "enabled"):
            self.own(enabled, False)
            self.assertEqual(self.helper("enable"), (0, self.RUNNING, ""), enabled)
            self.assertEqual(self.own_state(), ("enabled", True), enabled)
            self.assertEqual(self.restarts(), [], enabled)      # no connection is dropped
            self.assertEqual(self.ENABLE in self.calls, enabled == "disabled")
            # (a start limit hit before would refuse the start)
            self.assertEqual(self.calls[self.calls.index(self.START) - 1], "reset-failed " + self.OWN)

    def test_running_until_the_next_restart_only(self):
        self.helper("enable")
        for word in ("disabled", "enabled-runtime"):
            self.own(word, True)
            self.assertEqual(self.helper("enable"), (0, self.RUNNING, ""), word)
            self.assertEqual(self.own_state(), ("enabled", True), word)
            self.assertNotIn(self.START, self.calls)

    def test_all_in_place_changes_nothing(self):
        self.helper("enable")
        self.assertEqual(self.helper("enable"), (0, self.RUNNING, ""))
        self.assertEqual(self.restarts(), [])
        self.assertEqual([c for c in self.calls if c in (self.ENABLE, self.START)], [])

    def test_a_masked_service_stays_masked(self):
        for word in ("masked", "masked-runtime"):
            self.own(word, False)
            rc, out, err = self.helper("enable")
            self.assertEqual((rc, out), (4, "enabled\n"), err)
            self.assertIn("AirKeys' service is masked: sudo systemctl unmask airkeys-zero, "
                          "then run this again", err)
            self.assertEqual(self.own_state(), (word, False))
            self.assertFalse([c for c in self.calls if c in (self.ENABLE, self.START)
                              or c.startswith("unmask")], self.calls)

    def test_bluetooth_stopped(self):
        # AirKeys' service starts along with Bluetooth, just before it.
        os.remove(self.tmp + "/bt.active")
        self.assertEqual(self.helper("enable"), (0, self.LATER, ""))
        self.assertEqual(self.own_state(), ("enabled", False))
        self.assertTrue(os.path.exists(self.conf))

    def test_without_systemd(self):
        # A chroot or image build: files only, ready for its first boot.
        os.rmdir(self.tmp + "/run/systemd/system")
        self.assertEqual(self.helper("enable"), (0, self.LATER, ""))
        self.assertEqual(self.calls, ["is-enabled airkeys-zero.service", self.ENABLE])
        self.assertTrue(os.path.exists(self.conf))

    def test_problems_with_the_service(self):
        # The setting stays; the exit status says that the service does not run.
        for refused, said in ((self.ENABLE, "could not be enabled"), (self.START, "did not start")):
            self.own("disabled", False)
            self.put("refuse", refused + "\n")
            rc, out, err = self.helper("enable")
            self.assertEqual((rc, out), (4, "enabled\n"), err)
            self.assertIn("Bluetooth is set up, but AirKeys' service " + said, err)
            self.assertTrue(os.path.exists(self.conf))

    def test_never_says_running_when_airkeysd_ended_at_once(self):
        # "systemctl start" succeeds as soon as airkeysd is launched
        # (Type=simple), and "is-active" too while systemd keeps restarting
        # it: only its socket shows that it runs.
        self.put("broken")
        for started in (True, False):
            rc, out, err = self.helper("enable")
            self.assertEqual((rc, out), (4, "enabled\n"), err)
            self.assertIn("AirKeys' service did not start (see: systemctl status airkeys-zero)", err)
            self.assertEqual(self.START in self.calls, started)
            self.assertEqual(self.waited()[1], 15)      # (the app gives the helper 60 s)

    def test_a_refused_start_is_said_at_once(self):
        self.put("refuse", self.START + "\n")
        self.assertIn("did not start", self.helper("enable")[2])
        self.assertEqual(self.waited(), (0, 0))

    def test_a_slow_start(self):
        self.put("broken")
        self.tool("sleep", 'echo "$*" >> "%s"\n[ "$(wc -l < "%s")" -lt 5 ] || ln -f "%s/sock" "%s"'
                  % (self.sleeps, self.sleeps, self.tmp, self.socket))
        self.assertEqual(self.helper("enable"), (0, self.RUNNING, ""))
        self.assertEqual(self.waited()[0], 5)

    def test_the_service_is_left_alone_when_the_setting_fails(self):
        for prepare, status in ((lambda: self.put("bt.load", "masked\n"), 1),
                                (lambda: (self.put("bt.load", "loaded\n"), self.put("override")), 3)):
            prepare()
            rc, out, err = self.helper("enable")
            self.assertEqual((rc, out), (status, ""), err)
            self.assertEqual(self.own_state(), ("disabled", False))
            self.assertFalse(os.path.exists(self.conf))

    def test_disable_is_only_the_undo_of_the_setting(self):
        # The package's prerm runs it: AirKeys' service must stay enabled for
        # a later reinstall (and an admin's "disabled" stays too).
        for state in (("enabled", True), ("disabled", False)):
            self.helper("enable")
            self.own(*state)
            self.assertEqual(self.helper("disable"), (0, "disabled\n", ""))
            self.assertFalse(os.path.exists(self.conf))
            self.assertEqual(self.own_state(), state)
            self.assertEqual([c for c in self.calls if self.OWN in c], ["reset-failed " + self.OWN])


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


# Moonshine Voice (0.3.0's "Accurate" engine): its two native libraries,
# installed flat where the worker loads them by absolute path (D8).
MOONSHINE_DIR = "/usr/lib/airkeys-zero/moonshine"
MOONSHINE_LIBS = ("libmoonshine.so", "libonnxruntime-ab8c4363.so.1")
MOONSHINE_FILES = tuple(MOONSHINE_DIR + "/" + name for name in MOONSHINE_LIBS)
MOONSHINE_RELEASE = "https://github.com/nikeon6/airkeys-zero/releases/download/voice-models-2/"
# fetch-moonshine.sh's pins: PyPI's JSON for the wheel, the wheel's RECORD for
# the two libraries inside it.
MOONSHINE_PINS = {
    "WHEEL_URL": "https://files.pythonhosted.org/packages/83/88/"
                 "c2088ad66599aa81db816a4c0f1d25d00d40d1d9781c76a132990a86bedd/"
                 "moonshine_voice-0.1.6-py3-none-manylinux_2_34_aarch64.whl",
    "WHEEL_SIZE": "18744603",
    "WHEEL_SHA256": "41bfd82ca61f1878e4681c25cf1a6c8f2692a14c2ca88a6840ffa00c452891fe",
    "LIBMOONSHINE_SIZE": "12377585",
    "LIBMOONSHINE_SHA256": "f87ab5b01ffaa94cbd409bff96265024a44b8b4742e493ae43c8927ee7b17dff",
    "LIBORT_SIZE": "18764337",
    "LIBORT_SHA256": "29f74af77fb522994054ad6c4f5094997d8e6dd3ca2968eb5586f4bee25ccff4",
}
MEMBERS = {"LIBMOONSHINE": "moonshine_voice/libmoonshine.so",
           "LIBORT": "moonshine_voice.libs/libonnxruntime-ab8c4363.so.1"}
# ONNX Runtime 1.23.2's ThirdPartyNotices.txt, kept with LF line endings; the
# upstream file (CRLF) is the second digest.
ORT_NOTICES = ("packaging", "licenses", "onnxruntime-ThirdPartyNotices.txt")
ORT_NOTICES_GZ = "onnxruntime-ThirdPartyNotices.txt.gz"
ORT_NOTICES_SHA256 = "e9e90971a8e75a9a8ac0c6412e29c1202d079998389915aa485f46c816c3b4cc"
ORT_NOTICES_CRLF_SHA256 = "e00f828e0a33de591a355ae6606d2625f5758da7d2c844db7821c9dd3e3647b6"
# Moonshine's LICENSE at v0.1.6, lines 1-2, 2-5 and 19-20 (whitespace joined).
MOONSHINE_LICENCE_CODE = ("The code in this repo (https://github.com/moonshine-ai/moonshine), apart "
                          "from the source in core/third-party, is licensed under the MIT License.")
MOONSHINE_LICENCE_LINES = (
    "Moonshine models are released under the MIT License by default, in every language and at "
    "every size. This includes all streaming speech-to-text models and all English-language models.",
    "Any speech-to-text model not named in that list is MIT, including every streaming model and "
    "the English Tiny and Base models.")


def fetch_moonshine():
    return read_file("scripts", "fetch-moonshine.sh")


def moonshine_pins():
    """fetch-moonshine.sh's pins and URL, {name: value}: the one place they are kept."""
    return dict(re.findall(r"^((?:WHEEL|LIBMOONSHINE|LIBORT)_(?:URL|SIZE|SHA256))=(\S+)$",
                           fetch_moonshine(), re.M))


def sha256_of(data):
    import hashlib
    return hashlib.sha256(data).hexdigest()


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
        self.assertEqual(f["Architecture"], "arm64")       # the speech libraries are aarch64 code
        depends = [d.strip() for d in f["Depends"].split(",")]
        # What the speech libraries need, all part of every Debian 13 system:
        # installable offline. libvosk.so: GLIBC_2.17, GLIBCXX_3.4.18,
        # GCC_4.2.0; libmoonshine.so: GLIBC_2.34 and GLIBCXX_3.4.29 (GCC 11's
        # libstdc++); its ONNX Runtime: GLIBC_2.27, GLIBCXX_3.4.22. Not
        # libatomic1 (fetch-vosk.sh drops that need), nor any audio package.
        for dep in ("libc6 (>= 2.34)", "libgcc-s1", "libstdc++6 (>= 11)"):
            self.assertIn(dep, depends)
        self.assertEqual(len([d for d in depends if d.startswith("libc6")]), 1)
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
                     ("scripts", "fetch-vosk.sh"), ("scripts", "fetch-moonshine.sh"),
                     ("scripts", "device_smoke_test.sh")):
            shell = "sh" if path[-1] == "airkeys-zero-desktop" else "bash"
            if not shutil.which(shell):
                continue
            r = subprocess.run([shell, "-n", os.path.join(ROOT, *path)],
                               capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, (path, r.stderr))


class NoticesTest(unittest.TestCase):
    """THIRD-PARTY-NOTICES: what Apache-2.0, MPL-2.0, MIT, CC BY 4.0 and the
    BSD licences ask for, and the libraries' provenance as fetch-vosk.sh and
    fetch-moonshine.sh pin it."""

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
        releases = set(getattr(voicemodels, "RELEASES", {}).values()) | {voicemodels.RELEASE}
        releases.add(MOONSHINE_RELEASE)
        for release in releases:
            self.assertIn(release.replace("/download/", "/tag/").rstrip("/"), self.text)
        self.assertEqual(getattr(voicemodels, "MOONSHINE_RELEASE", MOONSHINE_RELEASE),
                         MOONSHINE_RELEASE)
        self.assertNotIn("alphacephei.com", self.text)
        self.assertNotIn("download.moonshine.ai", self.text)

    # 0.3.0's second engine (D6): Moonshine Voice, ONNX Runtime and the code
    # built into libmoonshine.so.
    def test_moonshine_provenance(self):
        pins = moonshine_pins()
        self.assertEqual(len(pins), 7)
        for name, value in pins.items():
            self.assertIn(value, self.text, name)
        for path in MOONSHINE_FILES:
            self.assertIn(path, self.text)
        self.assertIn("d8d8fa29d05ca67441a7719e70099f9f48917a93", self.text)    # tag v0.1.6
        self.assertIn("Both files are shipped unchanged, byte for byte", self.text)
        self.assertIn("scripts/fetch-moonshine.sh", self.text)

    def test_moonshine_components(self):
        for word in ("Moonshine Voice 0.1.6", "Copyright (c) 2025 Useful Sensors, Inc. (dba Moonshine AI)",
                     "Copyright (c) 2025\nMoonshine AI",                 # the wheel's own LICENSE
                     "Copyright (c) 2026 Useful Sensors, Inc. (dba Moonshine AI)",   # cpp-annote
                     "ONNX Runtime 1.23.2", "Copyright (c) Microsoft Corporation",
                     "Eigen 3.4.0", "kaldi-native-fbank v1.22.3", "kissfft",
                     "Copyright (c) 2003-2010 Mark Borgerding", "nlohmann/json 3.11.3",
                     "Copyright (c) 2013-2022 Niels Lohmann", "utf8proc 2.9.0",
                     "Public Software Group e. V.", "Copyright (c) 1991-2007 Unicode, Inc.",
                     "speaker-diarization-community-1", "CC BY 4.0",
                     "https://creativecommons.org/licenses/by/4.0/"):
            self.assertIn(word, self.text)

    def test_licence_texts_in_full(self):
        # MPL-2.0 (Eigen) and BSD-3-Clause (kissfft) in full; Apache-2.0
        # (kaldi-native-fbank, Vosk, Kaldi) stays the last section, as the
        # Vosk notice says.
        mpl = self.text.index("Mozilla Public License Version 2.0\n==================================")
        self.assertIn("Exhibit B - \"Incompatible With Secondary Licenses\" Notice", self.text[mpl:])
        self.assertLess(mpl, self.text.index("Apache License, Version 2.0 (full text)"))
        self.assertTrue(self.text.rstrip().endswith("END OF TERMS AND CONDITIONS"))
        self.assertIn("3. Neither the name of the copyright holder nor the names of its", self.text)
        self.assertGreaterEqual(self.text.count("Permission is hereby granted, free of charge"), 6)

    def test_eigen_source_is_named(self):
        # MPL-2.0 section 3.2(a): say where the Source Code Form is.
        self.assertIn("https://github.com/moonshine-ai/moonshine/tree/v0.1.6/core/third-party/Eigen",
                      self.text)
        self.assertIn("https://gitlab.com/libeigen/eigen", self.text)
        self.assertIn("section 3.2(a)", self.text)

    def test_onnxruntime_notices_are_named(self):
        self.assertIn(ORT_NOTICES_GZ, self.text)
        self.assertIn(ORT_NOTICES_CRLF_SHA256, self.text)

    def test_moonshine_licence_lines(self):
        # The lines of Moonshine's LICENSE (v0.1.6) that make the streaming
        # models (and the code outside core/third-party) MIT, quoted alike in
        # the notices and in fetch-moonshine.sh.
        script = " ".join(read_file("scripts", "fetch-moonshine.sh").replace("#", " ").split())
        text = " ".join(self.text.split())
        for line in MOONSHINE_LICENCE_LINES:
            self.assertIn(line, script)
            self.assertIn(line, text)
        self.assertIn(MOONSHINE_LICENCE_CODE, script)


def fetch_python():
    """The Python that fetch-moonshine.sh runs on the wheel (its heredoc)."""
    m = re.search(r"<<'PY'\n(.*?\n)PY\n", fetch_moonshine(), re.S)
    if not m:
        raise AssertionError("no Python heredoc in fetch-moonshine.sh")
    return m.group(1)


# What a stand-in wheel holds besides the two libraries: Python code (it must
# never run: it would leave a file behind), metadata and another library.
WHEEL_EXTRAS = {
    "moonshine_voice/__init__.py": b"open('RAN', 'w').close()\n",
    "moonshine_voice/transcriber.py": b"open('RAN', 'w').close()\n",
    "moonshine_voice-0.1.6.dist-info/RECORD": b"x\n",
    "moonshine_voice-0.1.6.dist-info/licenses/LICENSE": b"MIT\n",
    "moonshine_voice.libs/libother.so.1": b"\x7fELF other\n",
}


def make_wheel(path, libs, extras=True):
    """A zip laid out like the moonshine_voice wheel; libs: {member: bytes}."""
    import zipfile
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in sorted(dict(libs, **(WHEEL_EXTRAS if extras else {})).items()):
            z.writestr(name, data)
    with open(path, "rb") as f:
        data = f.read()
    return str(len(data)), sha256_of(data)


FAKE_LIBS = {MEMBERS["LIBMOONSHINE"]: b"\x7fELF libmoonshine stand-in\n" * 50,
             MEMBERS["LIBORT"]: b"\x7fELF onnxruntime stand-in\n" * 70}


def fake_pins(wheel_size, wheel_sha, libs=FAKE_LIBS):
    """fetch-moonshine.sh's pin names with values for a stand-in wheel."""
    pins = {"WHEEL_SIZE": wheel_size, "WHEEL_SHA256": wheel_sha}
    for key, member in MEMBERS.items():
        pins[key + "_SIZE"] = str(len(libs[member]))
        pins[key + "_SHA256"] = sha256_of(libs[member])
    return pins


class MoonshineFetchTest(unittest.TestCase):
    """scripts/fetch-moonshine.sh: its pins, and that it takes the two
    libraries and nothing else from the wheel, running none of its code. The
    script's own Python runs here against stand-in wheels."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.out = os.path.join(self.tmp, "out")
        os.mkdir(self.out)
        self.wheel = os.path.join(self.tmp, "w.whl")

    def run_python(self, pins):
        args = [self.wheel, self.out, pins["WHEEL_SIZE"], pins["WHEEL_SHA256"]]
        for key in ("LIBMOONSHINE", "LIBORT"):
            args += [MEMBERS[key], pins[key + "_SIZE"], pins[key + "_SHA256"]]
        # cwd: where a wheel's code would leave its mark if it ever ran.
        return subprocess.run([sys.executable, "-I", "-"] + args, input=fetch_python(),
                              capture_output=True, text=True, cwd=self.tmp, timeout=60)

    def test_pins(self):
        self.assertEqual(moonshine_pins(), MOONSHINE_PINS)
        text = fetch_moonshine()
        for key, member in MEMBERS.items():
            self.assertIn("\n%s=%s\n" % (key, member), text)
        self.assertIn("\nOUT=.cache/moonshine\n", text)
        self.assertTrue(MOONSHINE_PINS["WHEEL_URL"].startswith("https://files.pythonhosted.org/"))
        self.assertEqual([os.path.basename(m) for m in MEMBERS.values()], list(MOONSHINE_LIBS))

    def test_script_text(self):
        with open(os.path.join(ROOT, "scripts", "fetch-moonshine.sh"), "rb") as f:
            raw = f.read()
        self.assertNotIn(b"\r", raw)
        self.assertTrue(raw.startswith(b"#!/usr/bin/env bash\n"))
        text = raw.decode("ascii")
        self.assertIn("\nset -euo pipefail\n", text)
        code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
        # One download, over HTTPS only, of a bounded size; Python always
        # isolated (-I); nothing of the wheel is imported, installed or
        # unpacked as a whole.
        self.assertEqual(code.count("curl "), 1)
        self.assertIn("--proto =https", code)
        self.assertIn("--max-filesize", code)
        self.assertEqual(code.count("python3 "), code.count("python3 -I "))
        for word in ("pip", "extractall", "LD_LIBRARY_PATH", "unzip", "patchelf"):
            self.assertIsNone(re.search(r"\b%s\b" % word, code), word)
        self.assertIsNone(re.search(r"import\s+moonshine|from\s+moonshine", code))

    def test_takes_only_the_two_libraries(self):
        pins = fake_pins(*make_wheel(self.wheel, FAKE_LIBS))
        r = self.run_python(pins)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(os.listdir(self.out)), sorted(MOONSHINE_LIBS))
        for member, data in FAKE_LIBS.items():
            with open(os.path.join(self.out, os.path.basename(member)), "rb") as f:
                self.assertEqual(f.read(), data)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "RAN")))

    def test_refuses_another_wheel(self):
        size, sha = make_wheel(self.wheel, FAKE_LIBS)
        for pins in (fake_pins(size, "0" * 64), fake_pins(str(int(size) + 1), sha)):
            r = self.run_python(pins)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("is not the pinned wheel", r.stderr)
            self.assertEqual(os.listdir(self.out), [])

    def test_refuses_libraries_that_do_not_match(self):
        size, sha = make_wheel(self.wheel, FAKE_LIBS)
        pins = fake_pins(size, sha)
        # A size other than the pin is refused before anything is unpacked.
        bad = dict(pins, LIBMOONSHINE_SIZE=str(int(pins["LIBMOONSHINE_SIZE"]) - 1))
        r = self.run_python(bad)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("libmoonshine.so is %s bytes, not" % pins["LIBMOONSHINE_SIZE"], r.stderr)
        self.assertEqual(os.listdir(self.out), [])
        # (The script unpacks into a temporary folder that goes on any error:
        # see MoonshineFetchScriptTest.)
        bad = dict(pins, LIBORT_SHA256="0" * 64)
        r = self.run_python(bad)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("libonnxruntime-ab8c4363.so.1 does not match its pin", r.stderr)

    def test_refuses_a_wheel_without_them(self):
        libs = {MEMBERS["LIBMOONSHINE"]: FAKE_LIBS[MEMBERS["LIBMOONSHINE"]],
                "moonshine_voice/libonnxruntime-ab8c4363.so.1": FAKE_LIBS[MEMBERS["LIBORT"]]}
        pins = fake_pins(*make_wheel(self.wheel, libs), libs=dict(FAKE_LIBS))
        r = self.run_python(pins)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("the wheel has no moonshine_voice.libs/libonnxruntime-ab8c4363.so.1", r.stderr)


@unittest.skipUnless(os.name == "posix" and shutil.which("bash"), "needs bash")
class MoonshineFetchScriptTest(unittest.TestCase):
    """fetch-moonshine.sh as a whole, run by bash in a copy of its folder
    layout, with its pins swapped for a stand-in wheel's and a stand-in curl
    first on PATH: never the network."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.tree = os.path.join(self.tmp, "tree")
        os.makedirs(os.path.join(self.tree, "scripts"))
        self.wheel = os.path.join(self.tmp, "w.whl")
        self.pins = fake_pins(*make_wheel(self.wheel, FAKE_LIBS))
        self.write_script(self.pins)
        self.cache = os.path.join(self.tree, ".cache", "moonshine")
        self.bin = os.path.join(self.tmp, "bin")
        os.mkdir(self.bin)
        self.log = os.path.join(self.tmp, "curl.log")
        # The stand-in curl logs its arguments and "downloads" the stand-in
        # wheel to its -o path.
        with open(os.path.join(self.bin, "curl"), "w") as f:
            f.write('#!/bin/sh\necho "$*" >> "%s"\nout=\nwhile [ $# -gt 0 ]; do\n'
                    '    [ "$1" = -o ] && out=$2\n    shift\ndone\ncp "%s" "$out"\n'
                    % (self.log, self.wheel))
        os.chmod(os.path.join(self.bin, "curl"), 0o755)

    def write_script(self, pins):
        text = fetch_moonshine()
        for name, value in pins.items():
            text, n = re.subn(r"^%s=\S+$" % name, "%s=%s" % (name, value), text, flags=re.M)
            self.assertEqual(n, 1, name)
        with open(os.path.join(self.tree, "scripts", "fetch-moonshine.sh"), "w") as f:
            f.write(text)

    def fetch(self, *args):
        env = dict(os.environ, PATH=self.bin + os.pathsep + os.environ.get("PATH", ""))
        return subprocess.run(["bash", os.path.join(self.tree, "scripts", "fetch-moonshine.sh")]
                              + list(args), capture_output=True, text=True, env=env, timeout=120)

    def cached(self):
        return sorted(os.listdir(self.cache)) if os.path.isdir(self.cache) else []

    def check_cache(self):
        self.assertEqual(self.cached(), sorted(MOONSHINE_LIBS))       # no tmp.* left behind
        for member, data in FAKE_LIBS.items():
            path = os.path.join(self.cache, os.path.basename(member))
            with open(path, "rb") as f:
                self.assertEqual(f.read(), data)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o644)

    def test_from_a_local_wheel(self):
        r = self.fetch("--from", self.wheel)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.check_cache()
        self.assertFalse(os.path.exists(self.log))

    def test_download(self):
        r = self.fetch()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.check_cache()
        with open(self.log) as f:
            calls = f.read().splitlines()
        self.assertEqual(len(calls), 1)
        self.assertIn("--proto =https", calls[0])
        self.assertTrue(calls[0].endswith(" " + MOONSHINE_PINS["WHEEL_URL"]), calls[0])

    def test_cached_copies_are_kept(self):
        self.assertEqual(self.fetch("--from", self.wheel).returncode, 0)
        r = self.fetch()
        self.assertEqual((r.returncode, r.stdout), (0, ".cache/moonshine already matches the pins\n"))
        self.assertFalse(os.path.exists(self.log))

    def test_a_changed_cached_copy_is_replaced(self):
        self.assertEqual(self.fetch("--from", self.wheel).returncode, 0)
        with open(os.path.join(self.cache, MOONSHINE_LIBS[1]), "ab") as f:
            f.write(b"tampered")
        r = self.fetch("--from", self.wheel)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.check_cache()

    def test_a_wrong_wheel_changes_nothing(self):
        other = os.path.join(self.tmp, "other.whl")
        make_wheel(other, {m: d + b"!" for m, d in FAKE_LIBS.items()})
        r = self.fetch("--from", other)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("is not the pinned wheel", r.stderr)
        self.assertEqual(self.cached(), [])
        # A wheel that matches but a library that does not: nothing either.
        self.write_script(dict(self.pins, LIBORT_SHA256="0" * 64))
        r = self.fetch("--from", self.wheel)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.cached(), [])

    def test_usage(self):
        for args in (("--bogus",), ("x",)):
            self.assertEqual(self.fetch(*args).returncode, 2, args)
        self.assertEqual(self.cached(), [])


def build_text():
    return read_file("scripts", "build-deb.sh")


class MoonshineBuildTest(unittest.TestCase):
    """build-deb.sh with Moonshine Voice: the two libraries flat in
    /usr/lib/airkeys-zero/moonshine/ (0644, root's), checked against their
    pins once more, nothing else from the wheel, and the licence texts."""

    def installs(self):
        lines = [l.strip() for l in logical_lines(build_text())]
        return [l.split() for l in lines if l.startswith("install -")]

    def where(self, word):
        found = [(words[2], words[-1]) for words in self.installs()
                 if words[1] == "-m" and word in words]
        self.assertEqual(len(found), 1, word)
        return found[0]

    def test_installed_flat(self):
        text = build_text()
        self.assertIn("\nMOONSHINE_LIB=.cache/moonshine/libmoonshine.so\n", text)
        self.assertIn("\nORT_LIB=.cache/moonshine/libonnxruntime-ab8c4363.so.1\n", text)
        for var in ('"$MOONSHINE_LIB"', '"$ORT_LIB"'):
            self.assertEqual(self.where(var), ("644", '"$ROOT%s/"' % MOONSHINE_DIR))
        dirs = [w for words in self.installs() if words[1] == "-d" for w in words[2:]]
        self.assertIn('"$ROOT%s"' % MOONSHINE_DIR, dirs)
        # The package is still built root-owned (dpkg-deb --root-owner-group)
        # and for arm64 only.
        self.assertIn("dpkg-deb --root-owner-group", text)
        self.assertEqual(control_fields()["Architecture"], "arm64")

    def test_store_install_paths(self):
        # install_path_policy.py: under usr/lib a directory named after the
        # package; usr/share/doc/ is free.
        for path in MOONSHINE_FILES:
            parts = path.lstrip("/").split("/")
            self.assertEqual(parts[:2], ["usr", "lib"])
            self.assertTrue(named_after_the_package(parts[2]), path)

    def test_only_the_pinned_libraries_are_packaged(self):
        text = build_text()
        fetch = text.index("bash scripts/fetch-moonshine.sh\n")
        self.assertIn('bash scripts/fetch-moonshine.sh --from "$MOONSHINE_FROM"\n', text)
        loop = text.index('for lib in "$MOONSHINE_LIB=LIBMOONSHINE_SHA256" "$ORT_LIB=LIBORT_SHA256"; do\n')
        install = text.index('install -m 644 "$MOONSHINE_LIB" "$ORT_LIB"')
        self.assertLess(fetch, loop)
        self.assertLess(loop, install)
        self.assertIn("pin=$(sed -n \"s/^${lib#*=}=//p\" scripts/fetch-moonshine.sh)\n", text)
        for name in ("LIBMOONSHINE_SHA256", "LIBORT_SHA256"):
            self.assertIn(name, moonshine_pins())
        # Nothing else from the wheel or its cache folder.
        code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
        self.assertEqual(sorted(set(re.findall(r"\.cache/moonshine/[^\s\"]*", code))),
                         sorted(".cache/moonshine/" + n for n in MOONSHINE_LIBS))
        self.assertNotIn("moonshine_voice", code)

    def test_every_python_module_ships(self):
        # airkeys/moonshinelib.py (the ctypes binding) like every module.
        self.assertEqual(self.where("airkeys/*.py"), ("644", '"$ROOT/usr/lib/airkeys-zero/airkeys/"'))

    def test_code_names_only_shipped_files(self):
        # Whatever path the app or the worker uses for Moonshine's libraries
        # is one the package installs.
        import glob
        for path in glob.glob(os.path.join(ROOT, "airkeys", "*.py")):
            with open(path, encoding="utf-8") as f:
                text = f.read()
            for found in re.findall(r"[\"'](%s[^\"']*)[\"']" % re.escape(MOONSHINE_DIR), text):
                self.assertIn(found, (MOONSHINE_DIR, MOONSHINE_DIR + "/") + MOONSHINE_FILES, path)
            for found in re.findall(r"[\"'](libonnxruntime[^\"']*)[\"']", text):
                self.assertEqual(found, MOONSHINE_LIBS[1], path)

    def test_licence_files_ship(self):
        text = build_text()
        self.assertEqual(self.where("packaging/THIRD-PARTY-NOTICES"),
                         ("644", '"$ROOT/usr/share/doc/airkeys-zero/"'))
        lines = [l.strip() for l in logical_lines(text)]
        gz = "gzip -9n -c packaging/licenses/onnxruntime-ThirdPartyNotices.txt > " \
             '"$ROOT/usr/share/doc/airkeys-zero/%s"' % ORT_NOTICES_GZ
        self.assertIn(gz, lines)
        self.assertIn('chmod 644 "$ROOT/usr/share/doc/airkeys-zero/%s"' % ORT_NOTICES_GZ, lines)
        # Before Installed-Size and md5sums are worked out.
        self.assertLess(text.index("gzip -9n"), text.index("SIZE=$("))

    def test_onnxruntime_notices_text(self):
        with open(os.path.join(ROOT, *ORT_NOTICES), "rb") as f:
            raw = f.read()
        self.assertEqual(sha256_of(raw), ORT_NOTICES_SHA256)
        # Upstream's file, complete: only its CRLF line endings were changed.
        self.assertNotIn(b"\r", raw)
        self.assertEqual(sha256_of(raw.replace(b"\n", b"\r\n")), ORT_NOTICES_CRLF_SHA256)
        self.assertTrue(raw.startswith(b"THIRD PARTY SOFTWARE NOTICES AND INFORMATION\n"))
        raw.decode("utf-8")
        # Nothing else in packaging/licenses (everything else is in
        # THIRD-PARTY-NOTICES).
        self.assertEqual(os.listdir(os.path.join(ROOT, "packaging", "licenses")),
                         [ORT_NOTICES[-1]])

    @unittest.skipUnless(os.name == "posix" and shutil.which("bash") and shutil.which("sha256sum"),
                         "needs bash and sha256sum")
    def test_pin_check_stops_the_build(self):
        # The check loop itself, against libraries in .cache/moonshine/ and
        # a fetch-moonshine.sh whose pins are the stand-ins'.
        text = build_text()
        start = text.index("MOONSHINE_LIB=.cache/moonshine/libmoonshine.so\n")
        loop = text.index("for lib in ", start)
        block = text[start:text.index("\ndone\n", loop) + 6]
        # Without the fetch itself (": " keeps the if/else valid).
        block = "\n".join("    :" if l.strip().startswith("bash scripts/fetch-moonshine.sh") else l
                          for l in block.splitlines())
        self.assertEqual(block.count("    :"), 2)
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        os.makedirs(os.path.join(tmp, "scripts"))
        cache = os.path.join(tmp, ".cache", "moonshine")
        os.makedirs(cache)
        script = fetch_moonshine()
        for name, value in fake_pins("1", "0" * 64).items():
            script = re.sub(r"^%s=\S+$" % name, "%s=%s" % (name, value), script, flags=re.M)
        with open(os.path.join(tmp, "scripts", "fetch-moonshine.sh"), "w") as f:
            f.write(script)

        def put(name, data):
            path = os.path.join(cache, name)
            if os.path.lexists(path):
                os.remove(path)
            with open(path, "wb") as f:
                f.write(data)

        def check():
            r = subprocess.run(["bash", "-c", "set -euo pipefail\n" + block + "\necho ok\n"],
                               capture_output=True, text=True, cwd=tmp, timeout=60)
            return r.returncode, r.stdout + r.stderr

        for member, data in FAKE_LIBS.items():
            put(os.path.basename(member), data)
        self.assertEqual(check(), (0, "ok\n"))
        put(MOONSHINE_LIBS[1], FAKE_LIBS[MEMBERS["LIBORT"]] + b"x")
        self.assertEqual(check(), (1, ".cache/moonshine/libonnxruntime-ab8c4363.so.1 does not "
                                      "match its pin\n"))
        os.remove(os.path.join(cache, MOONSHINE_LIBS[1]))
        rc, out = check()
        self.assertEqual(rc, 1, out)
        # A link to the right bytes is refused too.
        real = os.path.join(tmp, "real")
        with open(real, "wb") as f:
            f.write(FAKE_LIBS[MEMBERS["LIBORT"]])
        os.symlink(real, os.path.join(cache, MOONSHINE_LIBS[1]))
        self.assertEqual(check()[0], 1)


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
            # Two lines of the store's cards hold about 60: "... for Windows/Linux
            # PCs" was cut there.
            self.assertLessEqual(len(summary.strip()), 60, summary)

    def test_disclosures(self):
        # What users must know before installing, said plainly (0.3.0: the
        # owner asked for a short, sectioned text without the technical
        # detail the README holds: hosts, mirrors, helpers, licences).
        from airkeys import voicemodels
        en = self.store["description"]
        es = self.store["locales"]["es"]["description"]
        sizes = [m["zip_mb"] for c in voicemodels.CATALOGS.values() for m in c.values()]
        self.assertIn("%d to %d MB" % (min(sizes), max(sizes)), en)
        self.assertIn("de %d a %d MB" % (min(sizes), max(sizes)), es)
        for text in (en, es):
            for word in ("Ctrl+Alt+V", "Ctrl+Alt+M", "Ctrl+Alt+Esc", "Moonshine", "Vosk", "HDMI",
                         "MIT"):
                self.assertIn(word, text)
            # Other packages are not named (the README lists them), nor
            # the technical detail the owner asked to leave to the README.
            for word in ("RaspyJack", "caddy", "Desk Mode", "lldpd", "China", "HTTPS", "sudo",
                         "ONNX", "THIRD-PARTY", "release-assets", "airkeys-zero-desktop",
                         "alphacephei", "Kaldi", "**", "#"):
                self.assertNotIn(word, text)
            # Sections of bullets, not one block.
            self.assertGreaterEqual(text.count("\n\n"), 3)
            self.assertGreaterEqual(text.count("\n\u2022 "), 10)
        for word in ("The microphone is only on while", "Off by default", "only if you accept",
                     "until you close AirKeys", "Apps open on that desktop close",
                     "Audio and text are never saved", "Nothing you type or say", "password",
                     "classic Bluetooth keyboards", "also while the app is closed",
                     "services of other apps", "as a Bluetooth speaker"):
            self.assertIn(word, en)
        for word in ("El micrófono solo está abierto mientras", "Viene desactivado",
                     "solo si lo aceptas", "hasta que cierres AirKeys",
                     "Las apps abiertas en él se cierran", "nunca se guardan",
                     "nada de lo que escribes o dices", "contraseña", "Bluetooth clásicos",
                     "también con la app cerrada", "servicios de otras apps",
                     "como altavoz Bluetooth"):
            self.assertIn(word, es)
        # Short enough to be read (0.3.0: the owner asked for it twice).
        for text in (en, es):
            self.assertLessEqual(len(text), 2200)

    def test_tap_only_and_the_pause_until_exit(self):
        # 0.3.0: Ctrl+Alt+V is pressed to start and again to finish (no
        # push-to-talk), and the desktop pause lasts until AirKeys closes.
        en = self.store["description"]
        es = self.store["locales"]["es"]["description"]
        for text in (en, es):
            for old in ("hold it to talk", "mantenlo pulsado", "minutes after you stop",
                        "minutos después", "While a speech model is loaded",
                        "Mientras hay un modelo de voz cargado"):
                self.assertNotIn(old, text)
        self.assertIn("press Ctrl+Alt+V to start and again to finish", en)
        self.assertIn("until you close AirKeys", en)
        self.assertIn("pulsa Ctrl+Alt+V para empezar y otra vez para terminar", es)
        self.assertIn("hasta que cierres AirKeys", es)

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


class DocsClaimsTest(unittest.TestCase):
    """What the user docs promise about dictation matches what the code
    does (each claim here was once wrong)."""

    DOCS = ["README.md", "README.es.md", "CHANGELOG.md", os.path.join("docs", "TROUBLESHOOTING.md"),
            os.path.join("docs", "TROUBLESHOOTING.es.md")]

    def items(self, name):
        """Paragraphs, list items and table rows, each on one line."""
        with open(os.path.join(ROOT, name), encoding="utf-8") as f:
            text = f.read()
        out = []
        for block in re.split(r"\n\s*\n", text):
            for item in re.split(r"\n(?=\s*(?:- |\| |\d+\. ))", block):
                out.append(" ".join(item.split()))
        return out

    def test_confidence_rules_are_lights_only(self):
        # Moonshine gives no per-word confidence: a lone unsure word is
        # dropped, and an unsure command typed as words, only with Light.
        sure = re.compile(r"unsure|not sure|no está seguro", re.I)
        seen = 0
        for name in self.DOCS:
            for item in self.items(name):
                if sure.search(item):
                    seen += 1
                    self.assertRegex(item, r"\*(Light|Ligero)\*", (name, item[:90]))
        self.assertGreaterEqual(seen, 8)

    def test_other_apps_free_memory_not_the_processor(self):
        # Pausing them changed nothing measurable in the processor's use.
        turn_on = re.compile(r"(turn on|activa) \*\*(Also pause other apps|Pausar también otras apps)")
        for name in self.DOCS + ["SECURITY.md"]:
            for item in self.items(name):
                if re.search(r"processor|procesador", item):
                    self.assertIsNone(turn_on.search(item), (name, item[:90]))
                self.assertNotRegex(item, r"12 MB[^.]*while dictating", name)
        with open(os.path.join(ROOT, "packaging", "bin", "airkeys-zero-desktop"), encoding="utf-8") as f:
            self.assertNotRegex(" ".join(f.read().split()), r"12 MB[^.]*while dictating")

    def test_low_ram_advice_needs_the_desktop_pause(self):
        # "Also pause other apps" only ever acts with the desktop's pause.
        for name, low, extra, pause in (
                (os.path.join("docs", "TROUBLESHOOTING.md"), "Low free RAM", "Also pause other apps",
                 "Pause desktop"),
                (os.path.join("docs", "TROUBLESHOOTING.es.md"), "Poca RAM libre",
                 "Pausar también otras apps", "Pausar escritorio")):
            items = [i for i in self.items(name) if low in i and extra in i]
            self.assertTrue(items, name)
            for item in items:
                self.assertIn(pause, item, name)

    def test_m5stack_is_not_said_to_be_measured(self):
        # Only Cardputer and AirKeys were heard wrong in our tests.
        claim = re.compile(r"(get|got|escriben mal) \*Cardputer\*, \*AirKeys\* (and|y) \*M5Stack\*")
        for name in self.DOCS:
            for item in self.items(name):
                self.assertIsNone(claim.search(item), (name, item[:90]))

    def test_the_falling_behind_notice_is_quoted_as_shown(self):
        from airkeys.i18n import TEXTS
        for name, lang in (("README.md", "en"), ("README.es.md", "es"),
                           (os.path.join("docs", "TROUBLESHOOTING.es.md"), "es")):
            with open(os.path.join(ROOT, name), encoding="utf-8") as f:
                text = " ".join(f.read().split())
            notice = TEXTS[lang]["v_i_behind"]
            self.assertIn("*%s*" % notice, text, name)
            self.assertNotIn("Ligero del menú", text, name)

    def test_the_list_the_pause_screens_point_to(self):
        # The screens only say "other apps' services" and send you to the
        # README: its "Also pause other apps" section names every unit.
        from airkeys import desktop
        for name, heading in (("README.md", "### Also pause other apps"),
                              ("README.es.md", "### Pausar también otras apps")):
            with open(os.path.join(ROOT, name), encoding="utf-8") as f:
                text = f.read()
            self.assertIn("\n%s\n" % heading, text, name)
            section = text.split("\n%s\n" % heading, 1)[1].split("\n#", 1)[0]
            for unit in desktop.EXTRA_UNITS:
                self.assertIn("`%s`" % unit[:-len(".service")], section, (name, unit))


class ExecBitTest(unittest.TestCase):
    """What is run directly (its header says how) keeps its exec bit in git.
    On a Windows checkout (core.filemode=false) a plain "git add" records a
    new script as 100644, and a Linux clone then refuses to run it: add one
    with "git add --chmod=+x". Read from the index, never from the disk (a
    Windows tree, or its copy in a container, has no real bits)."""

    @unittest.skipUnless(os.path.exists(os.path.join(ROOT, ".git")) and shutil.which("git"),
                         "needs the git checkout")
    def test_tracked_scripts_are_executable(self):
        r = subprocess.run(["git", "ls-files", "-s", "--", "scripts", "packaging/bin",
                            "packaging/debian"], cwd=ROOT, capture_output=True, text=True,
                           timeout=60)
        if "not a git repository" in r.stderr:
            self.skipTest("a git worktree away from its repository (e.g. copied to a container)")
        self.assertEqual(r.returncode, 0, r.stderr)
        modes = {line.split("\t", 1)[1]: line.split()[0] for line in r.stdout.splitlines()}
        scripts = [path for path in modes if path.endswith(".sh")
                   or path.startswith("packaging/bin/")
                   or os.path.basename(path) in ("postinst", "postrm", "prerm")]
        self.assertIn("scripts/fetch-vosk.sh", scripts)
        for path in scripts:
            self.assertEqual(modes[path], "100755", path)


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
        self.assertIn(ipc.FEATURE_TYPE, status["features"])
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
