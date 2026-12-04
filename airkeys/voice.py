"""App side of voice dictation: the worker process, the memory guard and the
typing batches. All of it is testable off the device: nothing here loads the
speech library (only the worker does, see voice_worker.py) or draws.

The worker (/usr/lib/airkeys-zero/airkeys-zero-voice) is a separate process
that holds the speech model, owns the microphone while a dictation runs and
answers in JSON lines (the protocol is in voice_worker.py's docstring). The
app:
- starts it from its main thread (the worker's PR_SET_PDEATHSIG follows the
  thread that started it), in its own process group (APPLaunch's Esc-hold
  kill of the group then reaches it), with only stdin, stdout and stderr;
- reads its events without ever blocking, and keeps a short tail of its
  stderr for the log (Kaldi's messages, never recognized text), logged only
  when something went wrong;
- kills it when the microphone does not close in time after stop or cancel,
  and on exit (stdin closed, SIGTERM, SIGKILL soon after).

Recognized text is never logged here: not in an error, not in a protocol
complaint (the line itself is never printed).

AIRKEYS_VOICE_TEST (the same variable voicemodels.py reads) replaces the
worker with FakeWorker and the memory readings with fixed ones, for
screenshots and smoke tests: no microphone, no model, nothing typed that was
really said. Words in it, besides voicemodels' own: "worker:slow" (a long
load), "worker:mic" (the microphone fails), "worker:engine" (the recognizer
fails while loading), "worker:old" (a worker from another AirKeys version),
"mem:tight" and "mem:refuse" (less free memory).
"""

import json
import os
import signal
import subprocess
import sys
import time

from . import __version__, btsetup, keymap, voicemodels

WORKER = "/usr/lib/airkeys-zero/airkeys-zero-voice"
LIB = "/usr/lib/airkeys-zero/libvosk.so"
PROTO = 1
ENGINE = "vosk"
IDLE_S = 300                # the worker's keep-warm after the last dictation
COMMANDS = ("listen", "stop", "cancel", "flush", "quit")
# The worker's exit statuses (voice_worker.EXIT_*; that module is not
# imported here: it imports the speech library's binding).
EXIT_OK, EXIT_USAGE, EXIT_ENGINE, EXIT_VERSION = 0, 2, 3, 4
TEST_ENV = voicemodels.TEST_ENV

MAX_EVENT = 64 * 1024       # bytes per event line: anything longer is a broken worker
ERR_TAIL = 4096             # bytes of the worker's stderr kept for the log
READS_PER_POLL = 16         # reads per pipe per poll(), so one poll never takes long
# s for "mic_closed" after stop or cancel: the worker closes the recorder
# within 1 s; past this the microphone may still be open, so it is killed.
# (No deadline on "idle": decoding what was said may take a while.)
STOP_DEADLINE = 2.0
QUIT_WAIT = 2.0             # s after "quit" before SIGTERM (voice off, language change)
KILL_WAIT = 0.5             # s after SIGTERM before SIGKILL

# --------------------------------------------------------------- memory guard
# Every number is MiB. The model's own need (voicemodels.MODELS[lang]
# ["need_mb"]: 125 es, 150 en) sets the levels: "ok" from need + OK_MARGIN,
# "tight" (works by pushing other programs into zram, slower) from need -
# FLOOR_MARGIN with enough zram free. Measured on the device on 2026-12-03:
# 96 free with the HDMI desktop running (es works, slowly), 142 with it
# paused. All of them are to be calibrated on the device.
OK_MARGIN = 15
FLOOR_MARGIN = 35
ZRAM_MIN_FREE = 64          # free zram needed to accept "tight"
DESKTOP_FREES = 45          # what pausing the desktop gave back (96 -> 142)
PSI_BUSY = 10.0             # /proc/pressure/memory "full avg10" (%) that rules out ok/tight
# While the worker runs (checked every few seconds): stop dictation when
DISK_SWAP_GROWTH = 16       # SD-card swap use grew this much since the start,
PSI_FULL_STOP = 20.0        # the whole system stalls on memory this much,
AVAIL_STOP = 24             # MemAvailable got this low (before the OOM killer acts),
LAG_STOP = 3.0              # or recognition is this far (s) behind the voice.
LAG_SLOW = 1.5              # s behind: only "it is slow" on the screen
# The microphone opens before the model loads (7.5-10 s on the device), so at
# "ready" the worker holds all of that audio: a backlog it reports as lag
# until it is decoded. It is not judged as lag while the decoder works through
# it at this many seconds of backlog per second (a real-time factor up to
# about 0.67; the device decodes at 0.44-0.63): see _Tracker.live_lag.
CATCHUP_RATE = 0.5
LEVELS = ("refuse", "tight", "ok")

# Fixed readings for AIRKEYS_VOICE_TEST (see the module docstring).
TEST_MEMORY = {"ok": 200.0, "tight": 96.0, "refuse": 60.0}


def log(*args):
    print("voice:", *args, file=sys.stderr, flush=True)


def meminfo(path="/proc/meminfo"):
    """{field: MiB} of /proc/meminfo, or {} if it cannot be read."""
    out = {}
    try:
        with open(path) as f:
            for line in f:
                key, _, rest = line.partition(":")
                parts = rest.split()
                if parts and parts[0].isdigit():
                    out[key] = int(parts[0]) / 1024.0      # kB -> MiB
    except OSError:
        return {}
    return out


def swaps(path="/proc/swaps"):
    """[(name, "zram"|"disk", size, used)] in MiB."""
    out = []
    try:
        with open(path) as f:
            next(f, None)                                   # the header
            for line in f:
                p = line.split()
                if len(p) < 5:
                    continue
                kind = "zram" if p[0].startswith("/dev/zram") else "disk"
                try:
                    out.append((p[0], kind, int(p[2]) / 1024.0, int(p[3]) / 1024.0))
                except ValueError:
                    continue
    except OSError:
        pass
    return out


def psi_full_avg10(path="/proc/pressure/memory"):
    """'full avg10' of the memory pressure, or None (no PSI in this kernel)."""
    try:
        with open(path) as f:
            for line in f:
                if line.startswith("full "):
                    for field in line.split()[1:]:
                        key, _, value = field.partition("=")
                        if key == "avg10":
                            return float(value)
    except (OSError, ValueError):
        pass
    return None


def snapshot(proc="/proc"):
    """The memory as the guard sees it, or None when /proc cannot be read
    (then nothing is known, and nothing is refused)."""
    m = meminfo(os.path.join(proc, "meminfo"))
    if "MemAvailable" not in m:
        return None
    sw = swaps(os.path.join(proc, "swaps"))
    return {
        "avail": m["MemAvailable"],
        "zram_free": sum(size - used for _, kind, size, used in sw if kind == "zram"),
        "disk_used": sum(used for _, kind, _, used in sw if kind == "disk"),
        "has_zram": any(kind == "zram" for _, kind, _, _ in sw),
        "psi_full": psi_full_avg10(os.path.join(proc, "pressure", "memory")),
    }


def test_snapshot(words):
    level = "tight" if "mem:tight" in words else "refuse" if "mem:refuse" in words else "ok"
    return {"avail": TEST_MEMORY[level], "zram_free": 300.0, "disk_used": 0.0,
            "has_zram": True, "psi_full": 0.0}


def guard_snapshot(environ=None, proc="/proc"):
    """snapshot(), or a fixed one under AIRKEYS_VOICE_TEST."""
    env = os.environ if environ is None else environ
    value = env.get(TEST_ENV)
    if value:
        return test_snapshot(value.replace(",", " ").split())
    return snapshot(proc)


def _level(snap, avail, need):
    pressured = snap["psi_full"] is not None and snap["psi_full"] >= PSI_BUSY
    zram_ok = snap["has_zram"] and snap["zram_free"] >= ZRAM_MIN_FREE
    if avail >= need + OK_MARGIN and not pressured:
        return "ok"
    if avail >= need - FLOOR_MARGIN and zram_ok and not pressured:
        return "tight"
    return "refuse"


def verdict(snap, need, pause_possible=False):
    """(level, pause_helps) before loading a model that needs `need` MiB.

    level: "ok" (load it, nothing to say), "tight" (it works, slowly: say so),
    "refuse" (it could freeze the device: do not load it). pause_helps:
    pausing the desktop would give a better level (only when one is
    possible). An unknown snapshot (None) is "ok": nothing to go on."""
    if snap is None:
        return "ok", False
    now = _level(snap, snap["avail"], need)
    if not pause_possible:
        return now, False
    after = _level(snap, snap["avail"] + DESKTOP_FREES, need)
    return now, LEVELS.index(after) > LEVELS.index(now)


def must_stop(start, snap, lag=0.0):
    """While the worker runs: why dictation must stop now, or None.
    "swap_disk" (the SD card is being used as memory), "pressure" (the
    system stalls on memory), "low_memory", or "lag" (recognition can no
    longer keep up)."""
    if snap is not None:
        if start is not None and snap["disk_used"] - start["disk_used"] >= DISK_SWAP_GROWTH:
            return "swap_disk"
        if snap["psi_full"] is not None and snap["psi_full"] >= PSI_FULL_STOP:
            return "pressure"
        if snap["avail"] < AVAIL_STOP:
            return "low_memory"
    if lag > LAG_STOP:
        return "lag"
    return None


# ------------------------------------------------------------------ the worker
def worker_argv(model, listen, lib=LIB, idle=IDLE_S, worker=WORKER):
    """The worker's fixed command line: only the model folder (from
    voicemodels, never from the user) varies."""
    argv = [worker, "--model", os.path.abspath(model), "--lib", lib]
    if listen:
        argv.append("--listen")
    return argv + ["--idle", "%d" % idle, "--proto", "%d" % PROTO, "--engine", ENGINE]


def worker_env(environ=None):
    """What the worker needs from the app's environment: the launcher keeps
    only XDG_RUNTIME_DIR and HOME (pw-record finds the user's PipeWire with
    them) and sets its own PATH and locale."""
    env = os.environ if environ is None else environ
    out = {"PATH": "/usr/bin:/bin"}
    for key in ("XDG_RUNTIME_DIR", "HOME"):
        if os.path.isabs(env.get(key, "")):
            out[key] = env[key]
    return out


class _Tracker:
    """What the app needs to know about a worker, kept up to date from its
    events: loaded, the microphone, open dictations, the level and the lag.
    Shared by WorkerClient and FakeWorker."""

    def __init__(self, lang, model, clock):
        self.lang, self.model, self.clock = lang, model, clock
        self.started_at = clock()
        self.hello = None               # the hello event, once checked
        self.loaded = False             # "ready" came
        self.mic = False                # between "listening" and "mic_closed"
        self.sessions = 0               # listens not yet answered with "idle"
        self.level, self.lag = 0, 0.0
        self.backlog = 0.0              # s of audio recorded while the model loaded
        self.ready_at = None            # when "ready" came
        self.gone = False               # the process has exited (the "exit" event)
        self.quitting = False           # quit or kill asked: no more commands
        self.error = None               # the last error code
        self._stop_at = None            # when stop/cancel asked the mic to close

    @property
    def session(self):
        return self.sessions > 0

    def note(self, ev):
        """Update the state from one event (already checked to be a dict)."""
        kind = ev.get("ev")
        if kind == "listening":
            self.mic = True
        elif kind == "mic_closed":
            self.mic = False
            self._stop_at = None
            # No live audio left to keep up with (the "audio" events end
            # here): what is left is only decoded, however long it takes.
            self.lag = 0.0
        elif kind == "ready":
            self.loaded = True
            self.ready_at = self.clock()
            backlog = ev.get("backlog_s")
            if isinstance(backlog, (int, float)) and not isinstance(backlog, bool):
                self.backlog = max(0.0, float(backlog))
        elif kind == "audio":
            level = ev.get("level")
            if isinstance(level, int) and not isinstance(level, bool):
                self.level = max(0, min(8, level))
            lag = ev.get("lag_s")
            if self.loaded and isinstance(lag, (int, float)) and not isinstance(lag, bool):
                self.lag = max(0.0, float(lag))
        elif kind == "idle":
            self.sessions = max(0, self.sessions - 1)
            self.level, self.lag = 0, 0.0
        elif kind == "error":
            self.error = ev.get("code")
        elif kind == "exit":
            self.gone, self.mic, self.sessions = True, False, 0

    def live_lag(self, now):
        """The lag that says the recognizer cannot keep up: the reported
        lag minus what is left of the load's backlog, if it were decoded at
        CATCHUP_RATE from "ready". A decoder fast enough (as on the device)
        gives 0 while it catches up; a slow one shows up within seconds."""
        if not self.loaded or self.ready_at is None:
            return 0.0
        left = max(0.0, self.backlog - (now - self.ready_at) * CATCHUP_RATE)
        return max(0.0, self.lag - left)

    def _asked_stop(self):
        if self.mic and self._stop_at is None:
            self._stop_at = self.clock()


class WorkerClient(_Tracker):
    """The real worker process. Never blocks the caller except close().

    popen, read and kill are replaced in the tests. read(fd) returns bytes,
    b"" at the end of the stream, or None when nothing is there yet."""

    def __init__(self, lang, model, listen, popen=subprocess.Popen, clock=time.monotonic,
                 read=None, environ=None, worker=WORKER, lib=LIB):
        _Tracker.__init__(self, lang, model, clock)
        self._read = read or _read_fd
        # From the main thread, in the app's process group (no new session),
        # no other descriptor inherited: not the keyboard grab, not the
        # daemon's socket.
        self.proc = popen(worker_argv(model, listen, lib, worker=worker),
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, close_fds=True, env=worker_env(environ))
        for pipe in (self.proc.stdout, self.proc.stderr):
            try:
                os.set_blocking(pipe.fileno(), False)
            except (OSError, AttributeError, ValueError):
                pass                    # (Windows, in the tests: read is replaced)
        self._out = b""
        self._err = b""
        self._out_eof = self._err_eof = False
        self._exit_sent = False
        self._quit_at = self._term_at = None
        self._killed = False
        if listen:
            self.sessions = 1

    # ------------------------------------------------------------ commands
    def send(self, cmd):
        """One command; False if the worker can no longer take it."""
        if cmd not in COMMANDS or self.gone or self.quitting:
            return False
        try:
            self.proc.stdin.write(json.dumps({"cmd": cmd}).encode("ascii") + b"\n")
            self.proc.stdin.flush()
        except (OSError, ValueError):
            return False
        return True

    def listen(self):
        if self.send("listen"):
            self.sessions += 1
            return True
        return False

    def stop(self):
        self._asked_stop()
        return self.send("stop")

    def cancel(self):
        self._asked_stop()
        return self.send("cancel")

    def flush(self):
        return self.send("flush")

    def quit(self):
        """Ask it to exit (voice off, another language, an update): SIGTERM
        if it has not after QUIT_WAIT s, SIGKILL KILL_WAIT s later."""
        if self.gone or self.quitting:
            return
        self.send("quit")
        self.quitting = True
        self._quit_at = self.clock()

    def kill(self):
        """At once (the microphone did not close in time, memory ran out)."""
        self.quitting = True
        self._signal(getattr(signal, "SIGKILL", signal.SIGTERM))
        self._killed = True

    def close(self, wait=KILL_WAIT, sleep=time.sleep):
        """On app exit: end of input, SIGTERM, then SIGKILL after `wait` s.
        Blocks at most about twice `wait`."""
        self.quitting = True
        for pipe in (self.proc.stdin,):
            try:
                pipe.close()
            except (OSError, ValueError, AttributeError):
                pass
        if self.proc.poll() is None:
            self._signal(signal.SIGTERM)
            deadline = time.monotonic() + wait
            while self.proc.poll() is None and time.monotonic() < deadline:
                sleep(0.02)
            if self.proc.poll() is None:
                self._signal(getattr(signal, "SIGKILL", signal.SIGTERM))
                try:
                    self.proc.wait(timeout=wait)
                except subprocess.TimeoutExpired:
                    pass
        for pipe in (self.proc.stdout, self.proc.stderr):
            try:
                pipe.close()
            except (OSError, ValueError, AttributeError):
                pass
        self.gone = True

    def _signal(self, sig):
        try:
            self.proc.send_signal(sig)
        except (OSError, ProcessLookupError, ValueError):
            pass

    # ------------------------------------------------------------- reading
    def fds(self):
        """The descriptors the app's select() should watch."""
        out = []
        if not self._out_eof:
            out.append(self.proc.stdout)
        if not self._err_eof:
            out.append(self.proc.stderr)
        return out

    def poll(self, now=None):
        """The events that arrived (dicts), in order. Synthesizes
        {"ev": "error", ...} for a broken or mismatched worker (which is
        then killed) and {"ev": "exit", "code": rc} once it is gone."""
        now = self.clock() if now is None else now
        events = []
        if not self._err_eof:
            for _ in range(READS_PER_POLL):
                data = self._read(self.proc.stderr.fileno())
                if data is None:
                    break
                if not data:
                    self._err_eof = True
                    break
                self._err = (self._err + data)[-ERR_TAIL:]
        if not self._out_eof:
            for _ in range(READS_PER_POLL):
                data = self._read(self.proc.stdout.fileno())
                if data is None:
                    break
                if not data:
                    self._out_eof = True
                    break
                self._out += data
                if b"\n" not in data and len(self._out) > MAX_EVENT:
                    break
            events += self._parse()
        for ev in events:
            self.note(ev)
        late = self._deadlines(now)
        if late is not None:
            self.note(late)
            events.append(late)
        if not self._exit_sent and self._out_eof and self.proc.poll() is not None:
            self._exit_sent = True
            exit_ev = {"ev": "exit", "code": self.proc.returncode}
            self.note(exit_ev)
            events.append(exit_ev)
        return events

    def _parse(self):
        events = []
        while True:
            line, sep, rest = self._out.partition(b"\n")
            if not sep:
                if len(self._out) > MAX_EVENT:
                    self._out = b""
                    events.append(self._broken("protocol", "an event line is too long"))
                return events
            self._out = rest
            if not line.strip():
                continue
            try:
                ev = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                ev = None
            if not (isinstance(ev, dict) and isinstance(ev.get("ev"), str)):
                # (Never the line itself in the log: it may hold dictated words.)
                events.append(self._broken("protocol", "an event that is not JSON"))
                return events
            if self.hello is None:
                if not (ev.get("ev") == "hello" and ev.get("proto") == PROTO
                        and ev.get("version") == __version__):
                    events.append(self._broken("version", "the worker is from another version"))
                    return events
                self.hello = ev
            events.append(ev)

    def _broken(self, code, why):
        log("worker %s: %s" % (code, why))
        self.kill()
        self._out_eof = True        # nothing more is read from it
        return {"ev": "error", "code": code, "msg": why}

    def _deadlines(self, now):
        """The timed kills. Returns the {"ev": "error"} event that says why
        when the microphone did not close in time (the dictation it ends
        is never left without a word), else None."""
        if self.gone:
            return None
        late = None
        if self._stop_at is not None and self.mic and now - self._stop_at > STOP_DEADLINE:
            why = "the microphone did not close in time"
            log(why + ": stopping the worker")
            self._stop_at = None
            self.kill()
            late = {"ev": "error", "code": "engine", "msg": why}
        if self._quit_at is not None and not self._killed:
            if self._term_at is None and now - self._quit_at > QUIT_WAIT:
                self._signal(signal.SIGTERM)
                self._term_at = now
            elif self._term_at is not None and now - self._term_at > KILL_WAIT:
                self.kill()
        return late

    def err_tail(self):
        """The worker's last stderr lines, for the log after a failure."""
        return btsetup.log_tail(self._err.decode("utf-8", "replace"))


def _read_fd(fd):
    try:
        return os.read(fd, 65536)
    except (BlockingIOError, InterruptedError):
        return None
    except OSError:
        return b""


class FakeWorker(_Tracker):
    """A pretend worker for AIRKEYS_VOICE_TEST: it "hears" fixed phrases,
    never the microphone, and answers the commands as the real one does."""

    PHRASES = {
        "es": ("hola coma esto es una prueba de dictado por voz punto",
               "el teclado escribe en el ordenador lo que yo digo punto"),
        "en": ("hello comma this is a test of voice dictation period",
               "the keyboard types on the computer what i say period"),
    }
    LOAD_S = 2.0
    SLOW_LOAD_S = 9.0
    WORD_S = 0.35               # one word "heard" this often
    PAUSE_S = 1.2               # silence after a phrase, then its final
    EVERY = 0.5                 # audio and partial events

    def __init__(self, lang, model, listen, clock=time.monotonic, words=()):
        _Tracker.__init__(self, lang, model, clock)
        self.words = set(words)
        now = clock()
        self.queue = []
        self._active = self._mic_open = self._ended = False
        self.load_until = now + (self.SLOW_LOAD_S if "worker:slow" in self.words else self.LOAD_S)
        self.idle_since = now
        self.phrases = list(self.PHRASES.get(lang, self.PHRASES["en"]))
        self.heard = []             # words of the phrase being "said"
        self.next_word = None       # when the next word is heard
        self.next_event = now
        self.last_partial = ""
        if "worker:old" in self.words:
            # (What WorkerClient makes of a hello from another version.)
            self.queue.append({"ev": "error", "code": "version",
                               "msg": "the worker is from another version"})
            self._end(EXIT_VERSION)
            return
        self.hello = {"ev": "hello", "proto": PROTO, "version": __version__, "engine": ENGINE}
        self.queue.append(dict(self.hello))
        if listen:
            self.sessions = 1
            self._listen(now)
        self.queue.append({"ev": "loading", "mem_available_mb": 200})

    def fds(self):
        return []

    def send(self, cmd):
        if cmd not in COMMANDS or self.gone or self.quitting or self._ended:
            return False
        now = self.clock()
        if cmd == "listen":
            if not self._active:
                self._listen(now)
        elif cmd in ("stop", "cancel"):
            if self._active:
                self._close_mic()
                if cmd == "stop" and self.heard:
                    self.queue.append(self._final(" ".join(self.heard)))
                self.heard, self.last_partial = [], ""
                self._active = False
                self.idle_since = now
            self.queue.append({"ev": "idle", "reason": cmd, "rss_mb": 120, "lost_s": 0.0})
        elif cmd == "flush":
            self.queue.append(dict(self._final(" ".join(self.heard)), flush=True))
            self.heard, self.last_partial = [], ""
        elif cmd == "quit":
            self._close_mic()
            self.queue.append({"ev": "unloaded", "reason": "quit"})
            self._end(EXIT_OK)
        return True

    def listen(self):
        if self.send("listen"):
            self.sessions += 1
            return True
        return False

    def stop(self):
        return self.send("stop")

    def cancel(self):
        return self.send("cancel")

    def flush(self):
        return self.send("flush")

    def quit(self):
        if not (self.gone or self.quitting):
            self.send("quit")
            self.quitting = True

    def kill(self):
        if not self._ended:
            self._close_mic()
            self._end(-9)
        self.quitting = True

    def close(self, wait=KILL_WAIT, sleep=time.sleep):
        self.kill()
        self.gone = True

    def err_tail(self):
        return ""

    def _listen(self, now):
        if "worker:mic" in self.words:
            self.queue.append({"ev": "error", "code": "mic", "msg": "the microphone failed"})
            self.queue.append({"ev": "idle", "reason": "mic", "rss_mb": 120, "lost_s": 0.0})
            return
        self._active = self._mic_open = True
        self.queue.append({"ev": "listening", "recorder": "fake"})
        self.heard = []
        self.next_word = now + 1.0

    def _close_mic(self):
        if self._mic_open:
            self._mic_open = False
            self.queue.append({"ev": "mic_closed"})

    @staticmethod
    def _final(text):
        return {"ev": "final", "text": text, "conf": [0.95] * len(text.split())}

    def _end(self, code):
        self._ended = True
        self.queue.append({"ev": "exit", "code": code})

    def poll(self, now=None):
        now = self.clock() if now is None else now
        if not self._ended:
            self._run(now)
        events, self.queue = self.queue, []
        for ev in events:
            self.note(ev)
        return events

    def _run(self, now):
        if not self.loaded and now >= self.load_until and not any(
                e.get("ev") == "ready" for e in self.queue):
            if "worker:engine" in self.words:
                self._close_mic()
                self.queue.append({"ev": "error", "code": "engine",
                                   "msg": "the speech engine failed"})
                self._end(EXIT_ENGINE)
                return
            self.queue.append({"ev": "ready", "load_s": round(now - self.started_at, 2),
                               "rss_mb": 120, "hwm_mb": 125, "backlog_s": 0.0, "lost_s": 0.0})
            self.ready_at = now
        if not self._active and now - self.idle_since >= IDLE_S:
            self.queue.append({"ev": "unloaded", "reason": "idle"})
            self._end(EXIT_OK)
            return
        if not self._mic_open or now < self.next_event:
            return
        self.next_event = now + self.EVERY
        speaking = bool(self.phrases) and self.next_word is not None
        self.queue.append({"ev": "audio", "level": 5 if speaking else 1, "lag_s": 0.2})
        if self.ready_at is None or not self.phrases or self.next_word is None:
            return
        target = self.phrases[0].split()
        while now >= self.next_word and len(self.heard) < len(target):
            self.heard.append(target[len(self.heard)])
            self.next_word += self.WORD_S
        partial = " ".join(self.heard)
        if len(self.heard) == len(target):
            if now >= self.next_word + self.PAUSE_S:
                self.queue.append(self._final(partial))
                self.phrases.pop(0)
                self.heard, self.last_partial = [], ""
                self.next_word = now + 1.0 if self.phrases else None
        elif partial != self.last_partial:
            self.last_partial = partial
            self.queue.append({"ev": "partial", "text": partial})


def spawn(lang, model, listen, environ=None, clock=time.monotonic, popen=subprocess.Popen):
    """The worker for this dictation language: the real one, or FakeWorker
    under AIRKEYS_VOICE_TEST."""
    env = os.environ if environ is None else environ
    value = env.get(TEST_ENV)
    if value:
        return FakeWorker(lang, model, listen, clock=clock, words=value.replace(",", " ").split())
    return WorkerClient(lang, model, listen, popen=popen, clock=clock, environ=env)


# ------------------------------------------------------------------ typing
class Typer:
    """Dictated phrases on their way to the PC through airkeysd's T messages.

    start() turns one phrase's characters (keymap.text_strokes) into batches
    of at most ipc.MAX_TYPE_REPORTS reports (cut between characters) with
    their ids; typed() takes the daemon's typed events and says when a
    phrase is over, and how: "done" when every batch was, else the first
    other result, with the characters that went out complete and the
    reports left of a character cut in the middle (a dead key typed without
    its letter: keymap.cut_rest)."""

    MAX_REPORTS = 500           # ipc.MAX_TYPE_REPORTS
    MAX_ID = 0xFFFF

    def __init__(self):
        self.next_id = 1
        self.phrases = []           # [_Phrase] in order, oldest first
        self.by_id = {}

    @property
    def busy(self):
        return bool(self.phrases)

    def batches(self, chars):
        """[[report, ...], ...]: at most MAX_REPORTS each, never splitting a
        character (unless one alone is longer, which none is)."""
        out, cur = [], []
        for char in chars:
            if cur and len(cur) + len(char) > self.MAX_REPORTS:
                out.append(cur)
                cur = []
            cur.extend(char)
        if cur:
            out.append(cur)
        return out

    def start(self, chars, tag=None):
        """[(batch id, reports)] to send for one phrase. tag: the caller's
        own (e.g. the Formatter's token and the phrase's text), handed back
        by typed()."""
        phrase = _Phrase(chars, tag)
        out = []
        for reports in self.batches(chars):
            batch_id = self.next_id
            self.next_id = self.next_id % self.MAX_ID + 1
            phrase.ids.append(batch_id)
            phrase.sizes[batch_id] = len(reports)
            self.by_id[batch_id] = phrase
            out.append((batch_id, reports))
        if out:
            self.phrases.append(phrase)
        return out

    def typed(self, ev):
        """A typed event: (tag, result, sent_chars, rest) when its phrase is
        over, else None. rest: the reports after the cut of the character
        typed in part, () when the cut fell between characters."""
        batch_id, result, sent = ev.get("id"), ev.get("result"), ev.get("sent")
        phrase = self.by_id.pop(batch_id, None)
        if phrase is None:
            return None
        if not isinstance(sent, int) or isinstance(sent, bool):
            sent = 0
        phrase.results[batch_id] = (result if isinstance(result, str) else "lost",
                                    max(0, min(sent, phrase.sizes[batch_id])))
        if len(phrase.results) < len(phrase.ids):
            return None
        return self._finish(phrase)

    def fail_all(self, result="lost"):
        """The daemon went away: every phrase in flight ended with `result`.
        [(tag, result, sent_chars, rest)] in order."""
        out = []
        for phrase in list(self.phrases):
            for batch_id in phrase.ids:
                if batch_id not in phrase.results:
                    self.by_id.pop(batch_id, None)
                    phrase.results[batch_id] = (result, 0)
            out.append(self._finish(phrase))
        return out

    def _finish(self, phrase):
        if phrase in self.phrases:
            self.phrases.remove(phrase)
        result, sent = "done", 0
        for batch_id in phrase.ids:
            r, n = phrase.results[batch_id]
            if r != "done" and result == "done":
                result = r
        # Reports count from the phrase's start, in order, up to the first
        # batch that did not go out whole.
        for batch_id in phrase.ids:
            n = phrase.results[batch_id][1]
            sent += n
            if n < phrase.sizes[batch_id]:
                break
        return (phrase.tag, result, keymap.chars_sent(phrase.chars, sent),
                keymap.cut_rest(phrase.chars, sent))


class _Phrase:
    __slots__ = ("chars", "tag", "ids", "sizes", "results")

    def __init__(self, chars, tag):
        self.chars, self.tag = chars, tag
        self.ids, self.sizes, self.results = [], {}, {}
