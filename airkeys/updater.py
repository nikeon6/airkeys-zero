"""App side of the update check and "Update now" (runs as the desktop user).

- The check reads the Store's public catalog over HTTPS (airkeys/store.py)
  at most once a day while AirKeys is open (an hour after an attempt that
  failed), or when the user asks, in a background thread: typing and
  pointing are never blocked. airkeysd has no network access and gets none.
- "Update now" runs the root helper through sudo, the same way the Bluetooth
  setup does (btsetup.run_helper): first "sudo -n" with stdin from /dev/null;
  only if sudo needs a password, the app asks for it and runs
  "sudo -S -k -p ''" with it on stdin. The helper is passed nothing but the
  version: it fetches, checks and installs everything itself.
- Until the helper prints its first line, sudo may still be asking PAM: the
  app can cancel it (Esc) and gives up after AUTH_TIMEOUT. After that line the
  install is never stopped from here.
- After a successful install the app re-executes itself (same PID, so the
  launcher keeps waiting) and the new version says "Updated to X".

Bookkeeping lives in ~/.config/airkeys-zero/update.json (not a setting):
last_ok (a catalog was read), last_attempt, offered (the release on offer),
store_only (a newer release only the Store app may install, e.g. at an
address AirKeys does not pin: AirKeys just says so), notified and
store_notified (the one-time notice of that offer, or of that store_only
version, was seen), rejected (versions whose download failed the checks:
never offered again) and updating_to (to say "Updated to X" even if the app
was closed during the install).

AIRKEYS_UPDATE_TEST=none|available:<version>|store:<version>|fail:<code>
selects FakeBackend (screenshots, smoke tests): it never touches the
network, sudo or dpkg.
"""

import json
import math
import os
import queue
import signal
import subprocess
import sys
import threading
import time

from . import __version__, btsetup, store

SUDO = "/usr/bin/sudo"
HELPER = "/usr/bin/airkeys-zero-update"
APP_BIN = "/usr/bin/airkeys-zero"
TEST_ENV = "AIRKEYS_UPDATE_TEST"
UPDATED_ENV = "AIRKEYS_UPDATED_FROM"

# Cadence of automatic checks (seconds).
DAY = 24 * 3600          # a catalog read successfully counts for a day
RETRY = 3600             # after a failed attempt
FIRST_DELAY = 20         # first look after the app starts
EVAL_EVERY = 1800        # then this often while it is open
NO_ROUTE_RETRY = 120     # no network yet (e.g. just after boot)
BUSY_RETRY = 60          # in mouse mode, on another screen...
FRESH = 600              # a check this recent is good enough for Update now

AUTH_TIMEOUT = 90        # s for sudo (and PAM) before the helper starts
KILL_GRACE = 5           # s between SIGTERM and SIGKILL for a stuck sudo
MAX_PASSWORD = btsetup.MAX_PASSWORD
MAX_STATE = 64 * 1024

# Exit status of the root helper (update_root.py) -> result code.
HELPER_CODES = {1: "error", 2: "error", 3: "busy", 4: "gone", 5: "verify", 6: "download",
                7: "install"}

# Result code -> i18n key of the error screen, and of its hint line.
# ("store_only": Update now's own check found that the newest release is one
# only the Store app may install.)
ERROR_KEYS = {"offline": "e_upd_offline", "gone": "e_upd_gone", "busy": "e_upd_busy",
              "download": "e_upd_download", "verify": "e_upd_verify", "install": "e_upd_install",
              "timeout": "e_upd_timeout", "battery": "e_upd_battery", "badpass": "e_badpass",
              "denied": "e_denied", "expired": "e_expired", "missing": "e_missing",
              "store_only": "e_upd_gone", "error": "e_upd_error"}
HINT_KEYS = {"offline": "upd_retry_hint", "busy": "upd_retry_hint", "download": "upd_retry_hint",
             "timeout": "upd_retry_hint", "error": "upd_retry_hint",
             "verify": "upd_store_hint", "install": "upd_store_hint", "missing": "upd_store_hint",
             "store_only": "upd_store_hint"}


def log(*args):
    print("update:", *args, file=sys.stderr, flush=True)


_logged = set()


def log_once(message):
    """For what a catalog says: logged once per run, not at every check."""
    if message not in _logged:
        _logged.add(message)
        log(message)


# ------------------------------------------------------------------ bookkeeping
def _number(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def clean_offer(offer):
    """An offer from update.json, or None if it is not one we would make."""
    if not isinstance(offer, dict):
        return None
    version, url, sha256, size = (offer.get(k) for k in ("version", "url", "sha256", "size"))
    if (store.pinned(url, version) and isinstance(sha256, str) and len(sha256) == 64
            and isinstance(size, int) and not isinstance(size, bool) and size > 0):
        return {"version": version, "url": url, "sha256": sha256, "size": size}
    return None


def clean_state(raw):
    raw = raw if isinstance(raw, dict) else {}
    rejected = raw.get("rejected")
    rejected = [v for v in rejected if store.valid_version(v)][-10:] if isinstance(rejected, list) else []
    return {"last_ok": _number(raw.get("last_ok")),
            "last_attempt": _number(raw.get("last_attempt")),
            "offered": clean_offer(raw.get("offered")),
            "store_only": raw.get("store_only") if store.valid_version(raw.get("store_only")) else None,
            "notified": raw.get("notified") if store.valid_version(raw.get("notified")) else None,
            "store_notified": (raw.get("store_notified")
                               if store.valid_version(raw.get("store_notified")) else None),
            "rejected": rejected,
            "updating_to": raw.get("updating_to") if store.valid_version(raw.get("updating_to")) else None}


def load_state(path):
    """update.json, cleaned. A missing, damaged or huge file is just empty
    bookkeeping (at worst a check runs again)."""
    try:
        if os.path.getsize(path) > MAX_STATE:
            return clean_state({})
        with open(path, encoding="utf-8") as f:
            return clean_state(json.load(f))
    except (OSError, ValueError):
        return clean_state({})


def save_state(path, state):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(clean_state(state), f, indent=1)
        os.replace(tmp, path)
    except OSError as e:
        log("update.json:", e)


def due(state, now):
    """Is an automatic check due? Not within RETRY of the last attempt, nor
    within a DAY of the last successful one (a time far in the future, after
    the clock was set back, does not count)."""
    attempt, ok = state.get("last_attempt"), state.get("last_ok")
    if attempt is not None and 0 <= now - attempt < RETRY:
        return False
    if ok is None:
        return True
    age = now - ok
    return age >= DAY or age < -RETRY


def has_default_route(proc="/proc"):
    """Is there a default route (IPv4 or IPv6)? A cheap look, no network."""
    try:
        with open(os.path.join(proc, "net", "route")) as f:
            next(f, None)
            for line in f:
                fields = line.split()
                if len(fields) > 3 and fields[1] == "00000000" and int(fields[3], 16) & 1:
                    return True
    except (OSError, ValueError):
        pass
    try:
        with open(os.path.join(proc, "net", "ipv6_route")) as f:
            for line in f:
                fields = line.split()
                if (len(fields) >= 10 and fields[0] == "0" * 32 and fields[1] == "00"
                        and fields[9] != "lo"):
                    return True
    except OSError:
        pass
    return False


def installed_version(run=subprocess.run):
    """airkeys-zero's version as dpkg has it; this code's own if dpkg can't say."""
    return store.dpkg_installed(run) or __version__


def restart_env(old, environ=None):
    """The environment for the new version: ours plus the version we were."""
    env = dict(os.environ if environ is None else environ)
    env[UPDATED_ENV] = old
    return env


def reexec(env, path=APP_BIN, execve=os.execve):
    """Become the new version in the same process (APPLaunch keeps waiting on
    this PID and never flashes its home screen). Returns only on failure."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except (OSError, ValueError):
            pass
    try:
        execve(path, [path], env)
    except OSError as e:
        log("restart failed:", e)


# ------------------------------------------------------------------ jobs
class Secret:
    """The sudo password on its way to sudo's stdin: never shown by repr()
    or str() (so no log or traceback can contain it), cleared once used."""

    __slots__ = ("_value",)

    def __init__(self, value):
        self._value = value

    def take(self):
        value, self._value = self._value, None
        return value

    def __repr__(self):
        return "Secret(***)"

    __str__ = __repr__


class Task:
    """fn() in a background thread; the main loop polls .done. An exception
    is logged by type and message only (never arguments or locals)."""

    def __init__(self, fn):
        self.done, self.result = False, None
        threading.Thread(target=self._run, args=(fn,), daemon=True).start()

    def _run(self, fn):
        try:
            self.result = fn()
        except Exception as e:
            log("job failed: %s: %s" % (type(e).__name__, e))
        finally:
            self.done = True


def kill_group(proc, sig):
    """Signal sudo's process group (it was started in its own session)."""
    try:
        if hasattr(os, "killpg"):
            os.killpg(proc.pid, sig)
        else:
            proc.kill()
    except OSError:
        pass


# ------------------------------------------------------------------ progress
# "Update now" shows ONE bar, 0-100 % across the whole update. Each phase
# owns a slice of it: (phase, weight in %, expected seconds). The weights
# follow how long each phase takes on a CardputerZero when dpkg alone
# installs (update_root.py's fast path), so the bar moves at about one speed:
# measured in the update 0.2.1~test2 -> 0.2.1 of 2026-12-04, the helper's
# check of the Store (a 1.3 MB catalog over HTTPS), the 140 KB download and
# its checks took about 4 s together, and dpkg's own unpack and configure
# about 15 s (5 s of it systemd's daemon-reload, then the services'
# restarts in the postinst), plus a few seconds for dpkg to read its
# database first. "check" is the app's own look at the Store before sudo
# (skipped when one ran in the last FRESH seconds: the bar then starts at
# the next slice), "recheck" the helper's, "preparing" from its last
# version check to the installer's first status line. "restart" has no
# slice: once installed the bar is full, and the app re-executes itself at
# once (the new version then draws its own screen); the reconnection to
# the PC happens on the main screen, as at any start.
PLAN = (("check", 10, 3.0), ("auth", 4, 1.5), ("recheck", 10, 3.0), ("download", 4, 1.5),
        ("verify", 2, 1.0), ("preparing", 7, 3.0), ("install", 63, 18.0), ("restart", 0, 1.0))
# When the helper says apt-get installs (a dependency is missing...): apt-get
# first reads every package list (22-30 s measured, with nothing to show) and
# runs its hooks after dpkg (another 30 s measured). Only the slices from
# "preparing" on change, and the helper says so before any of it is shown.
# (The helper scales apt-get's own percentage to 0-60, update_root.APT_SHARE:
# its last line comes before those hooks, so the bar is then at about 3/4
# and still has room to creep while they run; the helper's 100 fills it.)
APT_PLAN = {"preparing": (25, 25.0), "install": (45, 45.0)}
CREEP = 0.9             # without news, the bar creeps up to this share of a slice
SLOW_FACTOR = 2.0       # a phase this many times its expected time is "slow"
SLOW_MIN = 10.0         # s: but never before this
# A phase whose real progress (download or install %) stopped this long ago
# is "slow" too, however long it was expected to take in all: e.g. apt-get's
# hooks after its last status line (~30 s), a stalled download.
SLOW_QUIET = 20.0


class Progress:
    """The update screen's overall bar. Real progress (the download's or
    the installer's percentage) maps linearly into the phase's slice; with
    none the bar creeps on its own, easing out toward CREEP of the slice
    (never past it): it covers the remaining distance like 1 - e^(-2t/T),
    T the phase's expected time, so by then it is ~78 % of the way through
    the slice and still moving. A real event or the next phase jumps it
    forward; it never moves back. Every method takes the time (a monotonic
    clock) and may be called from the install job's thread."""

    def __init__(self):
        self.lock = threading.Lock()
        self.reset(0.0)

    def reset(self, now):
        with self.lock:
            self.pos, self.phase, self.since, self.last = 0.0, None, now, now
            self.news = None        # when the current phase's real progress last came
            self.plan = {name: (weight, expected) for name, weight, expected in PLAN}

    def _slice(self, phase):
        """(start, end, expected seconds) of phase, in %."""
        start = 0.0
        for name, _, _ in PLAN:
            weight, expected = self.plan[name]
            if name == phase:
                return start, start + weight, expected
            start += weight
        return None

    def _advance(self, now):
        dt, self.last = now - self.last, max(self.last, now)
        if self.phase is None or dt <= 0:
            return
        start, end, expected = self._slice(self.phase)
        cap = start + CREEP * (end - start)
        if self.pos < cap:
            self.pos = cap - (cap - self.pos) * math.exp(-2.0 * dt / max(expected, 0.1))

    def enter(self, phase, now):
        """A new phase (an unknown one only advances the time)."""
        with self.lock:
            self._advance(now)
            if self._slice(phase) is None:
                return
            self.phase, self.since, self.news = phase, now, None
            self.pos = max(self.pos, 100.0 if phase == "restart" else self._slice(phase)[0])

    def real(self, pct, now):
        """The current phase's own percentage (0-100)."""
        with self.lock:
            self._advance(now)
            if self.phase is not None:
                self.news = now
                start, end, _ = self._slice(self.phase)
                self.pos = max(self.pos, start + (end - start) * max(0, min(100, pct)) / 100.0)

    def installer(self, kind, now):
        """The helper chose its installer ("dpkg" or "apt"): before the
        install shows anything, so only slices still ahead change."""
        with self.lock:
            self._advance(now)
            if self.phase in ("install", "restart"):
                return
            self.plan.update(APT_PLAN if kind == "apt" else
                             {name: (w, e) for name, w, e in PLAN if name in APT_PLAN})

    def value(self, now):
        """The overall percentage now (a float, 0-100)."""
        with self.lock:
            self._advance(now)
            return min(100.0, self.pos)

    def slow(self, now, slack=0.0):
        """Has the current phase run well past its expected time, or its
        real progress stopped SLOW_QUIET s ago?"""
        with self.lock:
            if self.phase is None:
                return False
            expected = self._slice(self.phase)[2]
            if now - self.since >= max(SLOW_MIN, SLOW_FACTOR * expected) - slack:
                return True
            return self.news is not None and now - self.news >= SLOW_QUIET - slack


def parse_line(line, events):
    """One stdout line of the helper -> events(kind, value). Returns True for
    its final "RESULT ok" line."""
    parts = line.split("\t")
    if line == "AIRKEYS_ROOT\tstarted":
        events("started", None)
    elif parts[0] == "PHASE" and len(parts) == 2 and parts[1] in (
            "check", "download", "verify", "preparing", "install"):
        events("phase", parts[1])
    elif parts[0] == "INSTALLER" and len(parts) == 2 and parts[1] in ("dpkg", "apt"):
        events("installer", parts[1])
    elif parts[0] == "PROGRESS" and len(parts) == 2 and parts[1].isdigit():
        events("pct", min(100, int(parts[1])))
    elif parts[:2] == ["RESULT", "ok"]:
        return True
    return False


def run_root(version, secret=None, events=lambda kind, value: None, cancel=None,
             popen=subprocess.Popen, kill=kill_group, exists=os.path.exists,
             auth_timeout=AUTH_TIMEOUT, clock=time.monotonic, poll=0.2):
    """Run "airkeys-zero-update install <version>" as root through sudo.

    Returns "ok", "password" (sudo needs one), "badpass", "denied", "expired",
    "missing" (no sudo or helper), "cancelled", "timeout" (sudo stuck before
    the helper started), or the helper's failure: "busy", "gone", "verify",
    "download", "install", "error"."""
    if not store.valid_version(version):
        return "error"
    if not (exists(SUDO) and exists(HELPER)):
        return "missing"
    if secret is None:
        argv = [SUDO, "-n", HELPER, "install", version]
    else:
        argv = [SUDO, "-S", "-k", "-p", "", HELPER, "install", version]
    try:
        proc = popen(argv, stdin=subprocess.DEVNULL if secret is None else subprocess.PIPE,
                     stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                     env={"PATH": store.SAFE_PATH, "LC_ALL": "C"}, start_new_session=True)
    except OSError:
        return "missing"
    if secret is not None:
        try:
            proc.stdin.write((secret.take() + "\n").encode("utf-8"))
        except (OSError, AttributeError, TypeError):
            pass
        try:
            proc.stdin.close()
        except OSError:
            pass
    lines, err = queue.Queue(), []

    def read_out():
        for raw in iter(proc.stdout.readline, b""):
            lines.put(raw.decode("utf-8", "replace").rstrip("\r\n"))
        lines.put(None)

    def read_err():         # the last 64 KB: sudo's verdict comes at the end
        size = 0
        for raw in iter(proc.stderr.readline, b""):
            err.append(raw.decode("utf-8", "replace"))
            size += len(raw)
            while size > 64 * 1024 and len(err) > 1:
                size -= len(err.pop(0).encode("utf-8"))

    readers = [threading.Thread(target=f, daemon=True) for f in (read_out, read_err)]
    for t in readers:
        t.start()
    started, ok, stopped = False, False, None
    tail = []
    begin = clock()
    killed_at = None
    while True:
        try:
            line = lines.get(timeout=poll)
        except queue.Empty:
            line = ""
        if line is None:
            break
        if line:
            tail = (tail + [line])[-20:]
            if parse_line(line, events):
                ok = True
            if line == "AIRKEYS_ROOT\tstarted":
                started = True
        if started:
            continue        # from here on, never stopped by the app
        if killed_at is None:
            if cancel is not None and cancel.is_set():
                stopped = "cancelled"
            elif auth_timeout and clock() - begin > auth_timeout:
                stopped = "timeout"
            if stopped:
                kill(proc, signal.SIGTERM)
                killed_at = clock()
        elif proc.poll() is not None or clock() - killed_at > 2 * KILL_GRACE:
            break           # don't wait for a pipe some leftover may hold
        elif clock() - killed_at > KILL_GRACE:
            kill(proc, getattr(signal, "SIGKILL", signal.SIGTERM))
    try:
        rc = proc.wait(timeout=2 * KILL_GRACE if stopped else None)
    except subprocess.TimeoutExpired:
        rc = None
    for t, pipe in zip(readers, (proc.stdout, proc.stderr)):
        t.join(1.0)
        if not t.is_alive():        # (a leftover child may still hold a pipe)
            pipe.close()
    errtext = "".join(err)
    if stopped and not started:
        return stopped
    if ok and rc == 0:
        return "ok"
    if not started:
        result = btsetup.classify_sudo_error(errtext)
        if result == "password" and secret is not None:
            result = "error"        # sudo still wants one: never loop on the prompt
    else:
        result = HELPER_CODES.get(rc, "error")
    if result not in ("password", "badpass"):
        # sudo never prints the password; the helper prints only its own lines.
        log("helper exit %s: %s" % (rc, btsetup.log_tail(errtext or "\n".join(tail))))
    return result


# ------------------------------------------------------------------ backends
class Backend:
    """The real thing: the Store's catalog over HTTPS, sudo and the helper."""

    disabled = False            # automatic checks allowed
    first_delay = FIRST_DELAY
    needs_route = True

    def __init__(self, fetch=store.fetch_catalog, installed=installed_version,
                 zone=store.system_timezone, root=run_root):
        self.fetch, self.installed, self.zone, self.root = fetch, installed, zone, root

    def check(self):
        """{"result": "available"|"store_only"|"current"|"offline"|"error",
        "offer", "installed"} (and "version" for "store_only": a newer
        release only the Store app may install, when no pinned one is newer
        than the installed version). Runs in a background thread."""
        installed = self.installed()
        status, entry, problems, store_only = store.find_release(
            store.catalog_urls(self.zone()), self.fetch)
        for problem in problems:
            log_once("catalog entry ignored: " + problem)
        if status != "ok":
            return {"result": status, "offer": None, "installed": installed}
        if entry and store.is_newer(entry["version"], installed):
            offer = {k: entry[k] for k in ("version", "url", "sha256", "size")}
            return {"result": "available", "offer": offer, "installed": installed}
        if store_only and store.is_newer(store_only, installed):
            return {"result": "store_only", "offer": None, "installed": installed,
                    "version": store_only}
        return {"result": "current", "offer": None, "installed": installed}

    def install(self, version, secret, events, cancel):
        if os.environ.get(btsetup.TEST_STATE_ENV):
            return "error"      # a smoke-test run must never change the system
        return self.root(version, secret, events, cancel)


class FakeBackend:
    """For screenshots and smoke tests (AIRKEYS_UPDATE_TEST): pretends, never
    touches the network, sudo or dpkg, and never "installs" anything.

    version None: nothing on offer and no automatic checks. store_only: the
    version is one only the Store app may install. fail: the result "Update
    now" ends with (after a pretend download for helper failures); without
    it, sudo "asks" for a password and then calls it wrong."""

    first_delay = 1.0
    needs_route = False

    def __init__(self, version=None, fail=None, sleep=time.sleep, store_only=False):
        self.version, self.fail, self.sleep = version, fail, sleep
        self.store_only = store_only
        self.disabled = version is None

    def check(self):
        self.sleep(1.0)
        if self.version is None:
            return {"result": "current", "offer": None, "installed": __version__}
        if self.store_only:
            return {"result": "store_only", "offer": None, "installed": __version__,
                    "version": self.version}
        offer = {"version": self.version, "url": store.URL_PINS[0].format(v=self.version, a="all"),
                 "sha256": "0" * 64, "size": 61540}
        return {"result": "available", "offer": offer, "installed": __version__}

    def install(self, version, secret, events, cancel):
        code = self.fail or ("password" if secret is None else "badpass")
        if secret is not None:
            secret.take()
        if code in ("password", "badpass", "denied", "expired", "missing", "timeout", "cancelled"):
            self.sleep(0.5)
            return code
        events("started", None)
        events("phase", "check")
        self.sleep(0.5)
        events("phase", "download")
        for pct in range(0, 101, 10):
            events("pct", pct)
            self.sleep(0.2)
        events("phase", "verify")
        self.sleep(0.3)
        events("phase", "preparing")
        events("installer", "dpkg")
        self.sleep(1.5)
        events("phase", "install")
        for pct in (5, 20, 40, 45, 50):
            events("pct", pct)
            self.sleep(0.3)
        self.sleep(1.0)
        return code


# ("store_only" is no helper result: AIRKEYS_UPDATE_TEST=store:<version> shows it.)
FAKE_CODES = (set(ERROR_KEYS) - {"store_only"}) | {"password"}


def backend(environ=None):
    """The real Backend, or FakeBackend when AIRKEYS_UPDATE_TEST is set. Any
    value it does not understand still means the fake one, idle: a test run
    must never reach the network or sudo by a typo."""
    value = (os.environ if environ is None else environ).get(TEST_ENV)
    if not value:
        return Backend()
    kind, _, arg = value.partition(":")
    if kind == "available" and store.valid_version(arg):
        return FakeBackend(arg)
    if kind == "store" and store.valid_version(arg):
        return FakeBackend(arg, store_only=True)
    if kind == "fail" and arg in FAKE_CODES - {"battery"}:
        return FakeBackend("9.9.9", fail=arg)
    if value != "none":
        log("%s=%r not understood: no updates in this run" % (TEST_ENV, value))
    return FakeBackend(None)
