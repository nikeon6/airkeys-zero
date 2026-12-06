"""App side of the desktop pause for voice dictation (runs as the desktop user).

With the CardputerZero's own HDMI desktop running (LightDM, labwc, the panel
and the file manager), the speech model fell seconds behind the voice; with
it paused, recognition kept up. The root helper /usr/bin/airkeys-zero-desktop
pauses it inside a transient systemd unit, and systemd itself starts it
again as soon as the helper's standard input closes. So the app holds a pipe
for exactly as long as the pause should last: from the first dictation that
pauses it until AirKeys closes (the model may unload and load again
meanwhile), or earlier when an HDMI display is plugged in or "Pause desktop"
is set to Never. Every way AirKeys can end (exit, crash, SIGKILL, re-exec
after an update: the pipe is close-on-exec) brings the desktop back.

The pause has no time limit ("pause alive"): instead the app writes a sign
of life to that pipe, one newline every ALIVE_EVERY s, from its main loop
(poll(), never a thread), and the helper ends the pause when none came for
HELPER_ALIVE_SECONDS: an AirKeys that hangs with the pipe open does not keep
the desktop off. Only once the helper said "paused": before that the pipe's
reader is sudo, which may be reading a password, and nothing but that one
line may ever reach it. The write never blocks (a full pipe skips it) and a
closed pipe is ignored.

- The helper runs through sudo the same way as the Bluetooth setup and the
  updater (btsetup.run_helper, updater.run_root): "sudo -n" first; only if
  sudo needs a password, the app asks for it and runs "sudo -S -k -p ''",
  writing exactly one password line to the same pipe, which then stays open.
  No sudoers or polkit rule is installed.
- sudo is started in its own session, and its pipe is never inherited by any
  other child (Python creates pipes close-on-exec).
- sudo's messages are read as they arrive: a wrong password ("Sorry, try
  again") closes the pipe at once, so sudo never waits for another attempt
  and nothing the app writes later is ever taken for one.
- Pausing is refused while an HDMI display is connected (the helper checks
  it, and the app polls sysfs once a second while paused) and on images
  without LightDM. remote_viewer() adds what the helper cannot know: a VNC
  or RDP viewer connected to that desktop.
- start(extra=True) ("Also pause other apps", on by default, chosen by the
  user before the first pause: app.App.voice_pause) runs "pause
  extra alive": the same pause, plus the other packages' services of
  EXTRA_UNITS that are running, which come back with the desktop. The helper says
  "extra" first when it stops any (.extra_paused: the app names "other
  apps" only then). Its messages about them (one left running because
  other services depend on it, one that did not stop or start again) are
  logged.

AIRKEYS_DESKTOP_TEST=<state> (one of VIEWS, or "password") pretends that
state for screenshots and smoke tests: nothing runs sudo or the helper, and
a fake pause never changes the system.
"""

import glob
import os
import queue
import signal
import subprocess
import sys
import threading
import time

from . import btsetup

HELPER = "/usr/bin/airkeys-zero-desktop"
SUDO = "/usr/bin/sudo"
UNIT = "airkeys-zero-desktop-pause.service"     # the helper's transient unit
DRM = "/sys/class/drm"
PROC = "/proc"
SAFE_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
TEST_ENV = "AIRKEYS_DESKTOP_TEST"

PAUSE, STATUS = "pause", "status"   # the only helper actions the app runs
EXTRA = "extra"                     # "pause extra": also the other apps' services
ALIVE = "alive"                     # "pause [extra] alive": the sign of life, no time limit
PAUSED_LINE = "paused"              # what the helper prints once paused
EXTRA_LINE = "extra"                # ... and before it, when it stops extra units too

# What "pause extra" also stops, those installed and running, in this order
# (and starts again in the reverse one): the helper's EXTRA_UNITS, which
# decide; this copy is for the tests and EXTRA_TIMEOUT. No screen names them
# (they say "other apps' services"): the README's list, which the screens
# point to, does.
EXTRA_UNITS = ("raspyjack-webui.service", "raspyjack-device.service", "caddy.service",
               "cz-desk-mode.service", "lldpd.service")

# What the helper's "status" prints, plus the app's own views of it:
# "remote" (a VNC/RDP viewer is connected to the desktop) and "missing" (no
# helper installed).
STATES = ("paused", "available", "hdmi", "inactive", "unsupported")
VIEWS = STATES + ("remote", "missing")

# The helper's exit statuses that mean more than "failed".
EXIT_USAGE, EXIT_NOTHING, EXIT_HDMI, EXIT_BUSY = 2, 3, 4, 5
HELPER_CODES = {EXIT_NOTHING: "unsupported", EXIT_HDMI: "hdmi", EXIT_BUSY: "busy"}

# Why a pause did not start (DesktopPause.result after "failed"): "password"
# (sudo -n needs one), "badpass", "denied", "expired", "missing" (no sudo or
# helper), "unsupported", "hdmi", "busy" (a pause is already running),
# "timeout", "cancelled" (end() before it paused) or "error". After "resumed"
# it is "ok"; after "ended" (the pause ended without AirKeys asking: the
# "resume" command, the package's removal, no sign of life from the main
# loop for HELPER_ALIVE_SECONDS, sudo killed) it is "outside".
SUDO_RESULTS = ("password", "badpass", "denied", "expired")

# s for sudo, PAM and stopping LightDM before "paused". The helper's own
# limits fit inside it (its lock waits HELPER_LOCK_WAIT s, the pause unit's
# start HELPER_START_TIMEOUT s), so a stuck stop ends in the helper's own
# failure, never in a pause that goes on after the app gave up.
START_TIMEOUT = 30
HELPER_LOCK_WAIT = 5        # the helper's "flock -w"
HELPER_START_TIMEOUT = 20   # its unit's TimeoutStartSec= (LightDM's stop)
# "pause extra" stops each extra unit after that, waiting at most
# HELPER_EXTRA_STOP_WAIT s for each (the helper's EXTRA_STOP_WAIT: a slower
# one goes on stopping by itself), so the app waits EXTRA_TIMEOUT s more:
# those limits plus a second each to run them.
HELPER_EXTRA_STOP_WAIT = 4
EXTRA_TIMEOUT = len(EXTRA_UNITS) * (HELPER_EXTRA_STOP_WAIT + 1)
STATUS_TIMEOUT = 5      # s for "airkeys-zero-desktop status" (no root)
EXIT_WAIT = 5           # s to reap sudo once its output has ended
ERR_WAIT = 1.0          # s for its last messages once its output has ended
KILL_GRACE = 2          # s between SIGTERM and SIGKILL for a stuck sudo
HDMI_POLL = 1.0         # s between sysfs reads while paused
# s between signs of life while paused, and the helper's ALIVE_SECONDS, the
# silence after which it ends the pause: ten missed in a row, so a main loop
# held up for a while (a slow status read, a busy device) never ends it.
ALIVE_EVERY = 30.0
HELPER_ALIVE_SECONDS = 300
ALIVE_BYTE = b"\n"
ERR_TAIL = 4096         # bytes of sudo's and the helper's messages kept
MAX_PASSWORD = btsetup.MAX_PASSWORD
# Viewers of the desktop that HDMI does not show: wayvnc/RealVNC and xrdp.
REMOTE_PORTS = (5900, 3389)


def log(*args):
    print("desktop:", *args, file=sys.stderr, flush=True)


def _env():
    return {"PATH": SAFE_PATH, "LC_ALL": "C"}


def _test_state():
    value = os.environ.get(TEST_ENV, "")
    return value if value in VIEWS + ("password",) else None


# ------------------------------------------------------------ what can be done
def hdmi_connected(drm=DRM):
    """Is an HDMI display connected (sysfs, no root)?"""
    for path in glob.glob(os.path.join(drm, "card*-HDMI-A-*", "status")):
        try:
            with open(path) as f:
                if f.read().strip() == "connected":
                    return True
        except OSError:
            continue
    return False


def remote_viewer(proc=PROC, ports=REMOTE_PORTS):
    """Is a VNC or RDP viewer connected to this CardputerZero? An established
    TCP connection on one of those local ports (/proc/net/tcp and tcp6 are
    readable by any user). Pausing would close the desktop it is showing."""
    for name in ("tcp", "tcp6"):
        try:
            with open(os.path.join(proc, "net", name)) as f:
                lines = f.read().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            fields = line.split()
            if len(fields) < 4 or fields[3] != "01":      # 01: ESTABLISHED
                continue
            try:
                port = int(fields[1].rsplit(":", 1)[1], 16)
            except (IndexError, ValueError):
                continue
            if port in ports:
                return True
    return False


def status(run=subprocess.run, exists=os.path.exists, helper=HELPER,
           timeout=STATUS_TIMEOUT):
    """The helper's own view, without root: one of STATES, or "missing".
    Anything unexpected counts as "unsupported" (no pause is tried)."""
    forced = _test_state()
    if forced:
        return "available" if forced == "password" else forced
    if not exists(helper):
        return "missing"
    try:
        r = run([helper, STATUS], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, env=_env(), timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return "unsupported"
    word = r.stdout.decode("ascii", "replace").strip() if r.returncode == 0 else ""
    return word if word in STATES else "unsupported"


def view(run=subprocess.run, exists=os.path.exists, helper=HELPER, proc=PROC):
    """What the menu and the memory guard should assume, one of VIEWS. Only
    "available" means a pause can be started now. Runs a short subprocess:
    call it before a model load, not every frame."""
    state = status(run, exists, helper)
    if state == "available" and not _test_state() and remote_viewer(proc):
        return "remote"
    return state


# ------------------------------------------------------------------ the pause
def _signal_group(proc, sig):
    """Signal sudo's process group (it was started in its own session)."""
    try:
        if hasattr(os, "killpg"):
            os.killpg(proc.pid, sig)
        else:
            proc.kill()
    except OSError:
        pass


class _Run:
    """One sudo + helper run: its pipes, and what its reader threads saw.
    Each run has its own, so a late thread of an old run never touches the
    next one."""

    def __init__(self, proc):
        self.proc = proc
        self.events = queue.Queue()
        self.lock = threading.Lock()
        self.err, self.err_size = [], 0
        self.err_done = threading.Event()
        self.seen_paused = False        # the helper said "paused"
        self.seen_extra = False         # ... and "extra" before it

    def start_readers(self):
        for target in (self.read_out, self.read_err):
            threading.Thread(target=target, daemon=True).start()

    def read_out(self):
        """The helper's output, then sudo's exit status once it has ended."""
        try:
            for raw in iter(self.proc.stdout.readline, b""):
                self.events.put(("line", raw.decode("utf-8", "replace").strip()))
        except (OSError, ValueError):
            pass
        self.close(self.proc.stdout)
        try:
            rc = self.proc.wait(timeout=EXIT_WAIT)
        except subprocess.TimeoutExpired:
            rc = None
        # The messages written before the end are read first (they say how
        # it ended), but never waited for long: a leftover may hold that pipe.
        self.err_done.wait(ERR_WAIT)
        self.events.put(("exit", rc))

    def read_err(self):
        """sudo's and the helper's messages: a tail for the log, and sudo's
        verdict on the password as soon as it is printed."""
        try:
            for raw in iter(self.proc.stderr.readline, b""):
                with self.lock:
                    self.err.append(raw.decode("utf-8", "replace"))
                    self.err_size += len(raw)
                    while self.err_size > ERR_TAIL and len(self.err) > 1:
                        self.err_size -= len(self.err.pop(0).encode("utf-8"))
                if (not self.seen_paused and btsetup.classify_sudo_error(
                        raw.decode("utf-8", "replace")) in SUDO_RESULTS):
                    self.close_pipe()       # never a second attempt on this pipe
        except (OSError, ValueError):
            pass
        self.close(self.proc.stderr)
        self.err_done.set()

    @staticmethod
    def close(pipe):
        """Each reader closes its own pipe at its end: closing it from
        another thread would wait for the reader (a buffered file's lock),
        and a leftover holding the pipe could make that wait endless."""
        try:
            pipe.close()
        except (OSError, ValueError, AttributeError):
            pass

    def write_line(self, text):
        try:
            self.proc.stdin.write((text + "\n").encode("utf-8"))
            self.proc.stdin.flush()
        except (OSError, ValueError):
            pass        # sudo already gone: its exit says why

    def write_alive(self):
        """One sign of life to the helper's hold (only once it said
        "paused"). Straight to the descriptor, never blocking: with the pipe
        full (hold not reading) it is skipped, and a pipe already closed or
        broken (the pause is ending) is ignored. True if it was written."""
        with self.lock:
            pipe = self.proc.stdin
            if pipe is None or pipe.closed:
                return False
            try:
                fd = pipe.fileno()
                if hasattr(os, "set_blocking"):
                    os.set_blocking(fd, False)
                return os.write(fd, ALIVE_BYTE) == len(ALIVE_BYTE)
            except (OSError, ValueError, AttributeError):
                return False        # full (BlockingIOError), broken (EPIPE) or closed

    def close_pipe(self):
        """Close our end of the pipe (once; from any thread)."""
        with self.lock:
            pipe = self.proc.stdin
            if pipe is None or pipe.closed:
                return
            try:
                pipe.close()
            except OSError:
                pass

    def err_text(self):
        with self.lock:
            return "".join(self.err)

    def take_err(self):
        """The messages so far, which are then forgotten (each is logged once)."""
        with self.lock:
            text, self.err, self.err_size = "".join(self.err), [], 0
        return text


class DesktopPause:
    """One pause at a time, driven from the app's main loop.

    start() launches sudo and the helper and returns at once; poll() is then
    called every loop and returns at most one event per call:
      "paused"   the desktop is paused now
      "failed"   it never paused (.result says why)
      "resumed"  it ended because end() was called (.result "ok")
      "ended"    it ended without AirKeys asking (.result "outside")
    end() closes the pipe and never blocks: systemd starts the desktop again.
    .state is "off", "starting", "paused" or "ending" (end() was called and
    sudo has not exited yet). .extra says whether the last start() asked for
    the extra units too, .extra_paused whether the helper stopped any of
    them (until the next start()).
    """

    def __init__(self, popen=subprocess.Popen, exists=os.path.exists,
                 clock=time.monotonic, kill=_signal_group, hdmi=hdmi_connected,
                 sudo=SUDO, helper=HELPER, timeout=START_TIMEOUT, test=None):
        self.popen, self.exists, self.clock, self.kill = popen, exists, clock, kill
        self.hdmi, self.sudo, self.helper, self.timeout = hdmi, sudo, helper, timeout
        self.test = _test_state() if test is None else (test or None)
        self.state, self.result = "off", None
        self.extra = False
        self.run = None
        self._clear()

    def _clear(self):
        self.extra_paused = False       # the helper stopped extra units (it said "extra")
        self._limit = self.timeout      # s to wait for "paused" (more with extra)
        self._with_password = False
        self._asked = False             # end() was called
        self._reported = False          # poll() returned "paused"
        self._stopped = None            # "timeout": the app gave up on sudo
        self._stopped_at = None
        self._killed = False
        self._begin = 0.0
        self._next_hdmi = None
        self._next_alive = None         # the next sign of life (once paused)
        self._pending = None            # test mode: the event for the next poll()

    @property
    def active(self):
        """A pause is starting or running: its pipe is open."""
        return self.state in ("starting", "paused")

    # ---------------------------------------------------------------- start
    def start(self, secret=None, extra=False):
        """Start pausing; secret (an updater.Secret or a str) only after a
        start without one ended with result "password". extra: also the
        other apps' services ("pause extra alive"). Returns True when started
        (watch poll()), False when it failed at once (.result)."""
        if self.state != "off":
            self.result = "busy"
            return False
        self._clear()
        self.result = None
        self.extra = bool(extra)
        if self.extra:
            self._limit = self.timeout + EXTRA_TIMEOUT
        password = None
        if secret is not None:
            password = secret.take() if hasattr(secret, "take") else secret
            self._with_password = True
            if (not isinstance(password, str) or len(password) > MAX_PASSWORD
                    or "\n" in password or "\r" in password):
                self.result = "badpass"
                return False
        if self.test:
            return self._start_test()
        if not (self.exists(self.sudo) and self.exists(self.helper)):
            self.result = "missing"
            return False
        # Always "alive": the pause lasts until AirKeys closes or stops
        # answering, never a fixed time.
        action = [PAUSE, EXTRA, ALIVE] if self.extra else [PAUSE, ALIVE]
        if password is None:
            argv = [self.sudo, "-n", self.helper] + action
        else:
            argv = [self.sudo, "-S", "-k", "-p", "", self.helper] + action
        try:
            proc = self.popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=_env(),
                              start_new_session=True, close_fds=True)
        except OSError:
            self.result = "missing"
            return False
        self.run = _Run(proc)
        self.state, self._begin = "starting", self.clock()
        if password is not None:
            # Exactly one line, never anything else: from here on the pipe
            # only ever carries its end of file.
            self.run.write_line(password)
            password = None
        self.run.start_readers()
        return True

    def _start_test(self):
        if self.test == "password":
            self.result = "badpass" if self._with_password else "password"
            return False
        if self.test != "available":
            self.result = {"missing": "missing", "hdmi": "hdmi",
                           "paused": "busy"}.get(self.test, "unsupported")
            return False
        self.state, self._begin = "starting", self.clock()
        self._pending = "paused"
        return True

    # ----------------------------------------------------------------- poll
    def poll(self, now=None):
        """The next event, or None. Never blocks."""
        if self.state == "off":
            return None
        now = self.clock() if now is None else now
        if self.test:
            return self._poll_test(now)
        run = self.run
        if self.state == "paused" and now >= self._next_alive:
            # (From the main loop, as poll() is: a hung loop sends none.)
            self._next_alive = now + ALIVE_EVERY
            run.write_alive()
        while True:
            try:
                kind, value = run.events.get_nowait()
            except queue.Empty:
                break
            if kind == "line" and value == EXTRA_LINE and not run.seen_paused:
                run.seen_extra = True
            elif kind == "line" and value == PAUSED_LINE and not run.seen_paused:
                run.seen_paused = True
                if self.state == "starting":
                    self.state, self._reported = "paused", True
                    self.extra_paused = self.extra and run.seen_extra
                    self._next_hdmi = now
                    self._next_alive = now + ALIVE_EVERY
                    self._log_messages("paused")
                    return "paused"
            elif kind == "exit":
                return self._finish(value)
        if self.state == "starting" and now - self._begin > self._limit:
            self._give_up(now)
        elif self._stopped_at is not None:
            if now - self._stopped_at > 2 * KILL_GRACE + EXIT_WAIT:
                return self._finish(None)   # never wait for a pipe a leftover may hold
            if not self._killed and now - self._stopped_at > KILL_GRACE:
                self.kill(run.proc, getattr(signal, "SIGKILL", signal.SIGTERM))
                self._killed = True
        return None

    def _poll_test(self, now):
        event, self._pending = self._pending, None
        if event == "paused" and self.state == "starting":
            self.state, self._reported = "paused", True
            self.extra_paused = self.extra      # (pretended: as if they all ran)
            self._next_hdmi = now
            return "paused"
        if event == "resumed":
            self.state, self.result = "off", "ok"
            return "resumed"
        if event == "cancelled":
            self.state, self.result = "off", "cancelled"
            return "failed"
        return None

    def _give_up(self, now):
        """sudo or the helper is stuck before "paused": close the pipe (a
        pause that starts after all ends at once) and stop sudo."""
        self._stopped, self._stopped_at = "timeout", now
        self.state = "ending"
        self.run.close_pipe()
        self.kill(self.run.proc, signal.SIGTERM)

    def _finish(self, rc):
        """sudo has exited (or its output ended): the event that says how."""
        run = self.run
        self.state = "off"
        run.close_pipe()
        if self._reported:
            self.result = "ok" if self._asked else "outside"
            self._log_messages("ended")
            return "resumed" if self._asked else "ended"
        # It never paused as far as the app knows (a late "paused" after
        # end() or the timeout ended at once: the pipe was already closed).
        err = run.err_text()
        if self._stopped:
            result = self._stopped
        else:
            result = btsetup.classify_sudo_error(err)
            if result == "password" and self._with_password:
                result = "error"        # sudo still wants one: never loop on the prompt
            if result == "error":
                result = "cancelled" if self._asked else HELPER_CODES.get(rc, "error")
        self.result = result
        if result not in ("password", "badpass", "cancelled"):
            # sudo never prints the password; the helper prints only its own lines.
            log("pause %s (exit %s): %s" % (result, rc, btsetup.log_tail(err)))
        return "failed"

    def _log_messages(self, when):
        """Messages during a pause that worked: systemctl's (or timeout's)
        about a unit that did not stop, by "paused", or did not start again,
        by its end (when the app is still there to read them; systemd's
        journal has them too). Logged once, never shown; no password or
        dictated text is ever among them."""
        text = self.run.take_err()
        if text.strip():
            log("pause %s, with messages: %s" % (when, btsetup.log_tail(text, lines=8,
                                                                        limit=1000)))

    # ------------------------------------------------------------------ end
    def end(self):
        """End the pause (or the attempt): close the pipe and return at once.
        systemd starts the desktop again by itself; poll() then reports
        "resumed" (or "failed" with "cancelled" if it never paused). The app
        calls it only on exit, for an HDMI display, or for "Never"; a
        cancelled attempt may already have stopped LightDM, which then
        starts again too."""
        if not self.active:
            return
        self._asked = True
        self.state = "ending"
        if self.test:
            self._pending = "resumed" if self._reported else "cancelled"
            return
        self.run.close_pipe()

    def hdmi_plugged(self, now=None):
        """While paused, read sysfs at most every HDMI_POLL seconds: True
        when an HDMI display was plugged in. The app then stops the worker
        first and calls end(), so LightDM restarts with the memory back."""
        if self.state != "paused":
            return False
        now = self.clock() if now is None else now
        if self._next_hdmi is not None and now < self._next_hdmi:
            return False
        self._next_hdmi = now + HDMI_POLL
        return bool(self.hdmi())
