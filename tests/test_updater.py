"""App side of updates: bookkeeping, cadence, the check, the sudo runner and
the test backend. No network, sudo or dpkg: fakes, or Python children that
play sudo."""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys import __version__, btsetup, store, update_root, updater  # noqa: E402

V = "0.2.1"
URL = store.URL_PINS[0].format(v=V, a="all")
OFFER = {"version": V, "url": URL, "sha256": "a" * 64, "size": 61540}


def catalog(version=V, url=None):
    return json.dumps({"apps": [{
        "share_code": "AIRK", "version": version, "review": {"status": "approved"},
        "download": {"type": "deb", "package": "airkeys-zero",
                     "url": url or store.URL_PINS[0].format(v=version, a="all"), "sha256": "a" * 64,
                     "md5": "b" * 32, "size": 61540}}]}).encode()


class StateTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "sub", "update.json")

    def test_round_trip(self):
        st = updater.load_state(self.path)
        self.assertEqual(st, {"last_ok": None, "last_attempt": None, "offered": None,
                              "store_only": None, "notified": None, "store_notified": None,
                              "rejected": [], "updating_to": None})
        st.update(last_ok=100.5, last_attempt=200, offered=dict(OFFER), store_only="0.3.0",
                  notified=V, store_notified="0.3.0", rejected=["0.2.0"], updating_to=V)
        updater.save_state(self.path, st)
        self.assertEqual(updater.load_state(self.path), dict(st, last_attempt=200.0))
        self.assertFalse(os.path.exists(self.path + ".tmp"))

    def test_damaged_files(self):
        os.makedirs(os.path.dirname(self.path))
        for content in ("not json", "[]", "3", '{"last_ok": "yesterday", "offered": {"version": "0.2.1"},'
                        ' "notified": "../x", "rejected": "0.2.1", "updating_to": 5,'
                        ' "store_only": "0.3.0; rm -rf /", "store_notified": ["0.3.0"]}',
                        '{"offered": {"version": "0.2.1", "url": "https://evil.example/x.deb",'
                        ' "sha256": "' + "a" * 64 + '", "size": 1}, "last_attempt": true}',
                        '{"rejected": ["0.2.1", 3, null, "1:0.2"]}'):
            with open(self.path, "w") as f:
                f.write(content)
            st = updater.load_state(self.path)
            self.assertIsNone(st["offered"], content)
            self.assertIsNone(st["store_only"], content)
            self.assertIsNone(st["store_notified"], content)
            self.assertIsNone(st["last_ok"])
            self.assertIsNone(st["last_attempt"])
            self.assertIn(st["rejected"], ([], ["0.2.1"]))

    def test_arm64_offer_is_kept(self):
        # An offer at the Store's arm64 address (0.3.0 ships native code).
        os.makedirs(os.path.dirname(self.path))
        offer = dict(OFFER, version="0.3.0", url=store.URL_PINS[1].format(v="0.3.0", a="arm64"))
        updater.save_state(self.path, {"offered": offer})
        self.assertEqual(updater.load_state(self.path)["offered"], offer)
        offer["url"] = offer["url"].replace("_arm64.deb", "_armhf.deb")
        updater.save_state(self.path, {"offered": offer})
        self.assertIsNone(updater.load_state(self.path)["offered"])

    def test_huge_file_is_ignored(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w") as f:
            f.write('{"notified": "0.2.1", "pad": "%s"}' % ("x" * updater.MAX_STATE))
        self.assertIsNone(updater.load_state(self.path)["notified"])

    def test_unwritable_place_is_only_logged(self):
        blocker = os.path.join(self.dir, "file")
        with open(blocker, "w"):
            pass
        with mock.patch.object(updater, "log") as log:
            updater.save_state(os.path.join(blocker, "update.json"), {})
        log.assert_called_once()


class DueTest(unittest.TestCase):
    def test_cadence(self):
        day, hour = updater.DAY, updater.RETRY
        now = 1_000_000.0
        cases = [({}, True),
                 ({"last_ok": now - day + 10}, False),
                 ({"last_ok": now - day - 10}, True),
                 ({"last_ok": now - day - 10, "last_attempt": now - 60}, False),
                 ({"last_ok": None, "last_attempt": now - hour + 5}, False),
                 ({"last_ok": None, "last_attempt": now - hour - 5}, True),
                 ({"last_ok": now + 2 * hour}, True),          # clock set back
                 ({"last_ok": now + 60}, False),               # small jump: still fresh
                 ({"last_attempt": now + 5 * hour}, True)]     # attempt "in the future"
        for st, want in cases:
            self.assertEqual(updater.due(st, now), want, st)


class RouteTest(unittest.TestCase):
    def proc(self, route=None, ipv6=None):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        os.makedirs(os.path.join(d, "net"))
        for name, text in (("route", route), ("ipv6_route", ipv6)):
            if text is not None:
                with open(os.path.join(d, "net", name), "w") as f:
                    f.write(textwrap.dedent(text))
        return d

    HEADER = "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"

    def test_ipv4(self):
        default = self.HEADER + "wlan0\t00000000\t0101A8C0\t0003\t0\t0\t600\t00000000\t0\t0\t0\n"
        local = self.HEADER + "wlan0\t0001A8C0\t00000000\t0001\t0\t0\t600\t00FFFFFF\t0\t0\t0\n"
        down = self.HEADER + "wlan0\t00000000\t0101A8C0\t0002\t0\t0\t600\t00000000\t0\t0\t0\n"
        self.assertTrue(updater.has_default_route(self.proc(default)))
        self.assertFalse(updater.has_default_route(self.proc(local)))
        self.assertFalse(updater.has_default_route(self.proc(down)))
        self.assertFalse(updater.has_default_route(self.proc()))

    def test_ipv6(self):
        zero = "0" * 32
        lo = "%s 00 %s 00 %s ffffffff 00000001 00000000 00200200       lo\n" % (zero, zero, zero)
        wan = "%s 00 %s 00 fe800000000000000000000000000001 00000400 00000001 00000000 00000003  wlan0\n" % (zero, zero)
        self.assertFalse(updater.has_default_route(self.proc(self.HEADER, lo)))
        self.assertTrue(updater.has_default_route(self.proc(self.HEADER, lo + wan)))


class RestartTest(unittest.TestCase):
    def test_restart_env(self):
        env = updater.restart_env("0.2.0", {"HOME": "/home/u", "AIRKEYS_UPDATED_FROM": "x"})
        self.assertEqual(env, {"HOME": "/home/u", "AIRKEYS_UPDATED_FROM": "0.2.0"})

    def test_reexec(self):
        execve = mock.Mock()
        updater.reexec({"A": "1"}, execve=execve)
        execve.assert_called_once_with("/usr/bin/airkeys-zero", ["/usr/bin/airkeys-zero"], {"A": "1"})
        with mock.patch.object(updater, "log") as log:
            updater.reexec({}, execve=mock.Mock(side_effect=OSError(2, "gone")))
        log.assert_called_once()


class SecretAndTaskTest(unittest.TestCase):
    def test_secret_never_shows(self):
        s = updater.Secret("hunter2")
        for text in (repr(s), str(s), "%s" % s, "%r" % [s]):
            self.assertNotIn("hunter2", text)
        self.assertEqual(s.take(), "hunter2")
        self.assertIsNone(s.take())

    def test_task_logs_only_the_exception(self):
        secret = updater.Secret("hunter2")

        def boom():
            secret                              # in the closure, like the app's job
            raise ValueError("bad thing")
        with mock.patch.object(updater, "log") as log:
            t = updater.Task(boom)
            for _ in range(100):
                if t.done:
                    break
                time.sleep(0.01)
        self.assertTrue(t.done)
        self.assertIsNone(t.result)
        text = " ".join(str(a) for call in log.call_args_list for a in call.args)
        self.assertIn("ValueError: bad thing", text)
        self.assertNotIn("hunter2", text)

    def test_task_result(self):
        t = updater.Task(lambda: 42)
        for _ in range(100):
            if t.done:
                break
            time.sleep(0.01)
        self.assertEqual(t.result, 42)


class BackendCheckTest(unittest.TestCase):
    def backend(self, answers, installed="0.2.0", zone="Europe/Madrid"):
        self.calls = []

        def fetch(url):
            self.calls.append(url)
            answer = answers.get(url, store.FetchError("offline", "x"))
            if isinstance(answer, Exception):
                raise answer
            return answer
        return updater.Backend(fetch=fetch, installed=lambda: installed, zone=lambda: zone)

    def test_available(self):
        res = self.backend({store.CATALOG_DEFAULT: catalog()}).check()
        self.assertEqual(res, {"result": "available", "offer": OFFER, "installed": "0.2.0"})
        self.assertEqual(self.calls, [store.CATALOG_DEFAULT])

    def test_current(self):
        for installed in ("0.2.1", "0.3.0", "0.2.1-0"):
            res = self.backend({store.CATALOG_DEFAULT: catalog()}, installed).check()
            self.assertEqual(res["result"], "current", installed)
        res = self.backend({store.CATALOG_DEFAULT: b'{"apps": []}'}).check()
        self.assertEqual(res["result"], "current")

    def test_china(self):
        res = self.backend({store.CATALOG_CN: catalog(url=store.URL_PINS[1].format(v=V, a="all"))},
                           zone="Asia/Shanghai").check()
        self.assertEqual(res["offer"]["url"], store.URL_PINS[1].format(v=V, a="all"))
        self.assertEqual(self.calls, [store.CATALOG_CN])

    def test_same_catalog_order_as_root(self):
        # The app's TZ must not pick another catalog than the root helper,
        # which has no environment (they could disagree for a while).
        self.assertIs(updater.Backend().zone, store.system_timezone)
        self.assertIs(update_root.Helper().zone, store.system_timezone)

    def test_failures(self):
        self.assertEqual(self.backend({}).check()["result"], "offline")
        self.assertEqual(self.backend({store.CATALOG_DEFAULT: b"junk",
                                       store.CATALOG_CN: b"junk"}).check()["result"], "error")

    def test_unpinned_entries_are_logged_once(self):
        bad = catalog(url="https://evil.example/airkeys-zero_0.2.1_all.deb")
        b = self.backend({store.CATALOG_DEFAULT: bad})
        updater._logged.clear()
        with mock.patch.object(updater, "log") as log:
            self.assertEqual(b.check()["result"], "store_only")
            b.check()
        self.assertEqual(log.call_count, 1)

    def test_arm64_release(self):
        for url in (store.URL_PINS[0].format(v="0.3.0.rc1", a="arm64"),    # GitHub's "~" -> "."
                    store.URL_PINS[1].format(v="0.3.0~rc1", a="arm64")):
            res = self.backend({store.CATALOG_DEFAULT: catalog("0.3.0~rc1", url)}).check()
            self.assertEqual((res["result"], res["offer"]["url"]), ("available", url))

    def test_store_only(self):
        # Newer, approved, AIRK, a .deb of airkeys-zero, but at an address
        # AirKeys does not pin (here: an architecture it does not know):
        # "store_only", never an offer (nothing for sudo).
        armhf = store.URL_PINS[0].format(v="0.3.0", a="armhf")
        updater._logged.clear()
        with mock.patch.object(updater, "log"):
            res = self.backend({store.CATALOG_DEFAULT: catalog("0.3.0", armhf)}).check()
            self.assertEqual(res, {"result": "store_only", "offer": None, "installed": "0.2.0",
                                   "version": "0.3.0"})
            # Not newer than the installed version: up to date.
            for installed in ("0.3.0", "0.3.1"):
                res = self.backend({store.CATALOG_DEFAULT: catalog("0.3.0", armhf)}, installed).check()
                self.assertEqual(res["result"], "current", installed)
            # A pinned release newer than the installed one is offered first.
            both = json.dumps({"apps": [json.loads(catalog("0.3.0", armhf))["apps"][0],
                                        json.loads(catalog("0.2.1"))["apps"][0]]}).encode()
            res = self.backend({store.CATALOG_DEFAULT: both}).check()
            self.assertEqual((res["result"], res["offer"]["version"]), ("available", "0.2.1"))
            res = self.backend({store.CATALOG_DEFAULT: both}, "0.2.1").check()
            self.assertEqual((res["result"], res["version"]), ("store_only", "0.3.0"))

    def test_install_refuses_in_a_smoke_test(self):
        root = mock.Mock()
        b = updater.Backend(root=root)
        with mock.patch.dict(os.environ, {btsetup.TEST_STATE_ENV: "ready"}):
            self.assertEqual(b.install(V, None, None, None), "error")
        root.assert_not_called()

    def test_installed_version_falls_back(self):
        def run(argv, **kw):
            raise FileNotFoundError(argv[0])
        self.assertEqual(updater.installed_version(run), __version__)


class FakeBackendTest(unittest.TestCase):
    def test_selection(self):
        for value, cls, disabled in ((None, updater.Backend, False), ("", updater.Backend, False),
                                     ("none", updater.FakeBackend, True),
                                     ("available:9.9.9", updater.FakeBackend, False),
                                     ("store:9.9.9", updater.FakeBackend, False),
                                     ("store:../x", updater.FakeBackend, True),
                                     ("fail:verify", updater.FakeBackend, False),
                                     # (no helper result: "store:<version>" shows that state)
                                     ("fail:store_only", updater.FakeBackend, True),
                                     ("available:../x", updater.FakeBackend, True),
                                     ("fail:ok", updater.FakeBackend, True),
                                     ("yes please", updater.FakeBackend, True)):
            env = {} if value is None else {updater.TEST_ENV: value}
            with mock.patch.object(updater, "log"):
                b = updater.backend(env)
            self.assertIsInstance(b, cls, value)
            self.assertEqual(b.disabled, disabled, value)

    def test_never_touches_the_system(self):
        events = []
        with mock.patch.object(subprocess, "Popen", side_effect=AssertionError("Popen")), \
                mock.patch.object(subprocess, "run", side_effect=AssertionError("run")), \
                mock.patch.object(store, "fetch_catalog", side_effect=AssertionError("net")):
            fake = updater.FakeBackend("9.9.9", sleep=lambda s: None)
            self.assertEqual(fake.check()["offer"]["version"], "9.9.9")
            self.assertEqual(fake.install("9.9.9", None, lambda *e: events.append(e), None), "password")
            self.assertEqual(fake.install("9.9.9", updater.Secret("x"), lambda *e: None, None), "badpass")
            fail = updater.FakeBackend("9.9.9", fail="install", sleep=lambda s: None)
            self.assertEqual(fail.install("9.9.9", None, lambda *e: events.append(e), None), "install")
            self.assertEqual(updater.FakeBackend(None, sleep=lambda s: None).check()["result"], "current")
            only = updater.FakeBackend("9.9.9", sleep=lambda s: None, store_only=True).check()
            self.assertEqual((only["result"], only["offer"], only["version"]), ("store_only", None, "9.9.9"))
        self.assertIn(("started", None), events)
        self.assertIn(("pct", 100), events)


class ParseLineTest(unittest.TestCase):
    def test_lines(self):
        events = []
        add = lambda k, v: events.append((k, v))     # noqa: E731
        for line in ("AIRKEYS_ROOT\tstarted", "PHASE\tdownload", "PROGRESS\t42", "PROGRESS\t420",
                     "PHASE\trm -rf", "PROGRESS\t-1", "APT\tUnpacking", "RESULT\tfail\tbusy"):
            self.assertFalse(updater.parse_line(line, add))
        self.assertTrue(updater.parse_line("RESULT\tok\t0.2.1", add))
        self.assertEqual(events, [("started", None), ("phase", "download"), ("pct", 42), ("pct", 100)])


class FakeSudo:
    """Popen stand-in: records the call, plays a scripted sudo + helper."""

    def __init__(self, out=(), err="", rc=0):
        self.out, self.err, self.rc = out, err, rc
        self.calls = []

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        proc = mock.Mock()
        proc.pid = 12345
        proc.stdin = io.BytesIO()
        proc.stdin.close = lambda: None
        proc.stdout = io.BytesIO("".join(l + "\n" for l in self.out).encode())
        proc.stderr = io.BytesIO(self.err.encode())
        proc.wait.return_value = self.rc
        proc.poll.return_value = self.rc
        self.proc = proc
        return proc


class RunRootTest(unittest.TestCase):
    def run_root(self, sudo, secret=None, events=None, **kw):
        with mock.patch.object(updater, "log") as self.log:
            return updater.run_root(V, secret, events or (lambda k, v: None), None, popen=sudo,
                                    exists=lambda p: True, **kw)

    def test_commands(self):
        sudo = FakeSudo(["AIRKEYS_ROOT\tstarted", "RESULT\tok\t" + V])
        self.assertEqual(self.run_root(sudo), "ok")
        argv, kw = sudo.calls[0]
        self.assertEqual(argv, ["/usr/bin/sudo", "-n", "/usr/bin/airkeys-zero-update", "install", V])
        self.assertIs(kw["stdin"], subprocess.DEVNULL)
        self.assertEqual(kw["env"], {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"})
        self.assertTrue(kw["start_new_session"])
        sudo = FakeSudo(["AIRKEYS_ROOT\tstarted", "RESULT\tok\t" + V])
        secret = updater.Secret("pa ss")
        self.assertEqual(self.run_root(sudo, secret), "ok")
        argv, kw = sudo.calls[0]
        self.assertEqual(argv, ["/usr/bin/sudo", "-S", "-k", "-p", "", "/usr/bin/airkeys-zero-update",
                                "install", V])
        self.assertIs(kw["stdin"], subprocess.PIPE)
        self.assertEqual(sudo.proc.stdin.getvalue(), b"pa ss\n")
        self.assertIsNone(secret.take())                # used up

    def test_sudo_answers(self):
        cases = [("sudo: a password is required\n", None, "password"),
                 ("sudo: a password is required\n", "pw", "error"),
                 ("Sorry, try again.\nsudo: 1 incorrect password attempt\n", "pw", "badpass"),
                 ("bob is not in the sudoers file.\n", None, "denied"),
                 ("sudo: account validation failure, is your account locked?\n", "pw", "expired"),
                 ("something odd\n", None, "error")]
        for err, pw, want in cases:
            secret = updater.Secret(pw) if pw else None
            self.assertEqual(self.run_root(FakeSudo([], err, 1), secret), want, err)

    def test_helper_exit_codes(self):
        for rc, want in ((2, "error"), (3, "busy"), (4, "gone"), (5, "verify"), (6, "download"),
                         (7, "install"), (1, "error"), (99, "error"), (0, "error")):
            sudo = FakeSudo(["AIRKEYS_ROOT\tstarted", "RESULT\tfail\tx"], "airkeys-zero-update: no", rc)
            self.assertEqual(self.run_root(sudo), want, rc)

    def test_progress_events(self):
        events = []
        sudo = FakeSudo(["AIRKEYS_ROOT\tstarted", "PHASE\tdownload", "PROGRESS\t50",
                         "PHASE\tinstall", "APT\tSetting up airkeys-zero", "RESULT\tok\t" + V])
        self.run_root(sudo, events=lambda k, v: events.append((k, v)))
        self.assertEqual(events, [("started", None), ("phase", "download"), ("pct", 50),
                                  ("phase", "install")])

    def test_missing(self):
        sudo = FakeSudo()
        for exists in (lambda p: p != updater.SUDO, lambda p: p != updater.HELPER):
            self.assertEqual(updater.run_root(V, None, None, None, popen=sudo, exists=exists), "missing")
        self.assertEqual(sudo.calls, [])
        self.assertEqual(updater.run_root("../x", popen=sudo, exists=lambda p: True), "error")
        self.assertEqual(sudo.calls, [])

    def test_password_is_never_logged(self):
        for err in ("Sorry, try again.\nsudo: 3 incorrect password attempts\n", "weird failure\n"):
            buf = io.StringIO()
            with mock.patch.object(sys, "stderr", buf):
                updater.run_root(V, updater.Secret("s3cret-pw"), lambda k, v: None, None,
                                 popen=FakeSudo([], err, 1), exists=lambda p: True)
            self.assertNotIn("s3cret-pw", buf.getvalue())


FAKE_SUDO = textwrap.dedent("""
    import sys, time
    mode = sys.argv[1]
    if mode == "stuck":                 # PAM hangs before the helper starts
        time.sleep(60)
    if mode == "chatty":                # lots of output on both pipes
        sys.stderr.write("e" * 300000)
        sys.stderr.flush()
    print("AIRKEYS_ROOT\\tstarted", flush=True)
    if mode == "chatty":
        for i in range(5000):
            print("APT\\tline %d %s" % (i, "x" * 60))
        sys.stdout.flush()
    if mode == "slow":
        time.sleep(1.0)
    print("RESULT\\tok\\t0.2.1", flush=True)
""")


class RunRootProcessTest(unittest.TestCase):
    """Real child processes (any OS): a Python script plays sudo."""

    def setUp(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        self.script = os.path.join(d, "sudo.py")
        with open(self.script, "w") as f:
            f.write(FAKE_SUDO)

    def popen(self, mode):
        def popen(argv, **kw):
            return subprocess.Popen([sys.executable, self.script, mode], **kw)
        return popen

    def run_root(self, mode, cancel=None, auth_timeout=30, events=None):
        with mock.patch.object(updater, "log"):
            return updater.run_root(V, None, events or (lambda k, v: None), cancel,
                                    popen=self.popen(mode), exists=lambda p: True,
                                    auth_timeout=auth_timeout, poll=0.05)

    def test_ok(self):
        self.assertEqual(self.run_root("ok"), "ok")

    def test_no_deadlock_with_lots_of_output(self):
        self.assertEqual(self.run_root("chatty"), "ok")

    def test_stuck_sudo_times_out(self):
        start = time.monotonic()
        self.assertEqual(self.run_root("stuck", auth_timeout=0.5), "timeout")
        self.assertLess(time.monotonic() - start, 10)

    def test_cancel_before_the_helper_starts(self):
        cancel = threading.Event()
        threading.Timer(0.3, cancel.set).start()
        start = time.monotonic()
        self.assertEqual(self.run_root("stuck", cancel=cancel), "cancelled")
        self.assertLess(time.monotonic() - start, 10)

    def test_no_cancel_once_it_started(self):
        cancel = threading.Event()
        self.assertEqual(self.run_root("slow", cancel=cancel,
                                       events=lambda k, v: k == "started" and cancel.set()), "ok")


if __name__ == "__main__":
    unittest.main()
