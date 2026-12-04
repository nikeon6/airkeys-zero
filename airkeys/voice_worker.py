"""AirKeys Zero's voice worker: speech to text on the CardputerZero, offline.

The app starts it (/usr/lib/airkeys-zero/airkeys-zero-voice) only while voice
dictation is on and only from its main thread, and talks to it in JSON lines:

    airkeys-zero-voice --model DIR [--lib PATH] [--listen] [--idle 300]
                       [--proto 1] [--engine vosk]

Commands, one per line on stdin (at most MAX_LINE bytes; exactly {"cmd": X}):

    listen   open the microphone and start a dictation (a "session")
    stop     close the microphone, type out the rest: final (if any), idle
    cancel   close the microphone at once and drop the rest: idle
    flush    decode what was heard so far and answer final{flush: true}
             (text may be ""), then keep listening
    quit     close everything and exit: unloaded{reason: "quit"}

Events, one per line on stdout ("ev" first):

    hello      {proto, version, engine}      always the first line
    listening  {recorder}                    the microphone is open
    loading    {mem_available_mb}            the model starts loading
    ready      {load_s, rss_mb, hwm_mb, backlog_s, lost_s}
    audio      {level 0-8, lag_s}            every AUDIO_EVERY s while the mic is open
    partial    {text}                        at most every PARTIAL_EVERY s, only when it changed
                                             ("" when a phrase ended with no words)
    final      {text, conf?, flush?}         a finished phrase (conf: per word, 0-1)
    mic_closed {}                            the recorder is gone
    idle       {reason, rss_mb, lost_s}      the session is over (stop|cancel|mic)
    unloaded   {reason}                      exiting (idle|quit)
    error      {code, msg}                   code: engine|mic|protocol|version

Order and promises:
- hello, then (with --listen) listening, then loading ... ready. The
  recorder starts before the model loads: what is said while it loads waits
  in memory (up to MAX_BACKLOG, ~32 s) and is decoded once it is ready.
- The model loads in a thread, so listen, stop, cancel, flush and quit are
  answered while it loads; stop and flush finish once it is ready.
- Every session ends with exactly one idle. stop and cancel with no session
  are answered with idle too, and flush with no session with an empty final.
- After stop, cancel, quit, a microphone error or end of input the recorder
  is gone within RECORDER_STOP_S, also while the model loads. mic_closed
  says so: the app's red microphone follows listening .. mic_closed.
- listen during a stop that is still being decoded starts the next session
  right after its idle.
- After IDLE_S without a session the worker exits (unloaded{reason: "idle"})
  and gives its memory (~120 MB) back. It exits too on end of input (the app
  closed or re-executed: its pipes are close-on-exec), on quit, and on its
  parent's death (PR_SET_PDEATHSIG; SIGTERM keeps its default action, which
  works even while libvosk is busy).
- Exit codes: 0 done, 2 usage, 3 engine error, 4 protocol version.

Privacy: the audio only goes from pw-record's pipe into memory and into the
recognizer; nothing is written to disk, logged or sent. Recognized text only
goes to stdout, to the app: error messages, stderr and exit codes never
carry it.

The recognizer sits behind a small Engine interface: Vosk (through
airkeys/vosklib.py) is the only engine; another one can be added to ENGINES
without changing the app or the protocol.

The module imports on Windows (the tests run there): fcntl, termios,
resource and prctl are only used inside functions.
"""

import argparse
import array
import collections
import json
import math
import operator
import os
import selectors
import signal
import socket
import subprocess
import sys
import threading
import time

from airkeys import __version__
from airkeys import vosklib

try:
    import fcntl
    import termios
except ImportError:             # Windows: the tests only
    fcntl = termios = None

PROTO = 1
RATE = vosklib.RATE                 # Hz, S16_LE mono
BYTES_PER_S = RATE * 2
CHUNK = 4000                        # bytes (0.125 s) per accept_waveform call
READ_SIZE = 65536                   # bytes per read from the recorder's pipe
PIPE_SIZE = 1 << 20                 # F_SETPIPE_SZ: ~32 s of audio in the kernel
MAX_BACKLOG = 1 << 20               # bytes of undecoded audio kept in memory (~32 s)
DECODE_STEP = 4                     # chunks (0.5 s of audio) decoded between reads of stdin
MAX_LINE = 4096                     # bytes per command line
IDLE_S = 300.0                      # keep-warm after the last dictation
SESSION_CAP_S = 60.0                # a fresh recognizer at an endpoint after this much audio
PARTIAL_EVERY = 0.5                 # s between partial results (CPU on the A53)
AUDIO_EVERY = 0.5                   # s between audio events
MIC_TIMEOUT = 3.0                   # s without audio from the recorder: error 'mic'
RECORDER_STOP_S = 1.0               # s for the recorder to flush after SIGTERM
LISTEN_TICK = 0.1                   # s: the loop's pace while the microphone is open
NICE = 10
OOM_SCORE_ADJ = 1000                # under memory pressure the kernel kills this first
LEVELS = 8
LEVEL_FLOOR_DB = -60.0              # level 0 below this (dBFS); one level per 6 dB
LEVEL_STEP_DB = 6.0
DEFAULT_LIB = "/usr/lib/airkeys-zero/libvosk.so"
# PipeWire only: through ALSA (arecord, plughw) the ES8389 gives pure noise.
# A fixed argv: nothing from the protocol or the environment chooses it.
PW_RECORD = ("/usr/bin/pw-record", "--rate", "16000", "--channels", "1",
             "--format", "s16", "--raw", "-")
COMMANDS = ("listen", "stop", "cancel", "flush", "quit")
EXIT_OK, EXIT_USAGE, EXIT_ENGINE, EXIT_VERSION = 0, 2, 3, 4
PR_SET_PDEATHSIG, PR_SET_DUMPABLE, PR_SET_NO_NEW_PRIVS = 1, 4, 38


# ------------------------------------------------------------------ engines
class EngineError(Exception):
    """A recognizer failure. The message is fixed text, never recognized text."""


class Engine:
    """What the worker needs from a speech recognizer.

    load() is slow (seconds) and runs in a thread; everything else runs in
    the worker's main thread, after load() returned."""

    name = ""

    def load(self):
        raise NotImplementedError

    def session(self):
        """A new Session: one per dictation (and per SESSION_CAP_S of audio)."""
        raise NotImplementedError


class Session:
    """One dictation's decoder. Phrases are (text, conf): conf is a list of
    per-word confidences (0-1) matching text.split(), or None."""

    def accept(self, pcm):
        """Feed S16_LE mono audio. True at an endpoint: call result()."""
        raise NotImplementedError

    def result(self):
        raise NotImplementedError

    def partial(self):
        """The text of the phrase in progress (str)."""
        raise NotImplementedError

    def final(self):
        """Decode everything fed so far and end the phrase."""
        raise NotImplementedError

    def close(self):
        raise NotImplementedError


class VoskEngine(Engine):
    name = "vosk"

    def __init__(self, lib_path, model_path, rate=RATE):
        self.lib_path, self.model_path, self.rate = lib_path, model_path, rate
        self.lib = self.model = None

    def load(self):
        try:
            self.lib = vosklib.Lib(self.lib_path)
            self.model = vosklib.Model(self.lib, self.model_path)
        except vosklib.VoskError as e:
            raise EngineError(str(e))

    def session(self):
        try:
            return VoskSession(vosklib.Recognizer(self.model, self.rate, words=True))
        except vosklib.VoskError as e:
            raise EngineError(str(e))


def _phrase(result):
    text = result.get("text")
    text = text.strip() if isinstance(text, str) else ""
    conf = None
    words = result.get("result")
    if text and isinstance(words, list) and len(words) == len(text.split()):
        try:
            conf = [round(float(w.get("conf", 0.0)), 2) for w in words]
        except (AttributeError, TypeError, ValueError):
            conf = None
    return text, conf


class VoskSession(Session):
    def __init__(self, rec):
        self.rec = rec

    def accept(self, pcm):
        try:
            return self.rec.accept(pcm)
        except vosklib.VoskError as e:
            raise EngineError(str(e))

    def _call(self, fn):
        try:
            return fn()
        except vosklib.VoskError as e:
            raise EngineError(str(e))

    def result(self):
        return _phrase(self._call(self.rec.result))

    def partial(self):
        p = self._call(self.rec.partial).get("partial")
        return p.strip() if isinstance(p, str) else ""

    def final(self):
        return _phrase(self._call(self.rec.final))

    def close(self):
        self.rec.close()            # frees it and calls malloc_trim(0)


def make_vosk(args):
    return VoskEngine(args.lib, args.model)


ENGINES = {"vosk": make_vosk}


# --------------------------------------------------------------- the system
def _prctl():
    """libc's prctl, or None (not Linux)."""
    if not sys.platform.startswith("linux"):
        return None
    import ctypes
    try:
        f = ctypes.CDLL("libc.so.6", use_errno=True).prctl
    except (OSError, AttributeError):
        return None
    f.argtypes = (ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong)
    f.restype = ctypes.c_int
    return f


def harden(prctl=None):
    """Called first thing at start-up on Linux. Returns False if the app is
    already gone. Each step is best effort: the worker still works without it."""
    prctl = prctl or _prctl()
    # SIGTERM (from PDEATHSIG, the app or APPLaunch) and SIGINT kill at once,
    # even in the middle of a libvosk call; the recorder dies with us through
    # its own PDEATHSIG.
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    if prctl:
        prctl(PR_SET_PDEATHSIG, int(signal.SIGTERM), 0, 0, 0)
        if os.getppid() == 1:                       # the app died before prctl
            return False
        prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)      # no sudo from here or the recorder
    for step in (lambda: os.nice(NICE),
                 lambda: os.sched_setscheduler(0, os.SCHED_BATCH, os.sched_param(0)),
                 _write_oom_score_adj, _no_core_dumps):
        try:
            step()
        except (OSError, AttributeError, ValueError):
            pass
    if prctl:
        # After oom_score_adj: a non-dumpable process's /proc files belong to
        # root. No core file and no same-user ptrace can read the audio.
        prctl(PR_SET_DUMPABLE, 0, 0, 0, 0)
    return True


def _write_oom_score_adj():
    with open("/proc/self/oom_score_adj", "w") as f:
        f.write(str(OOM_SCORE_ADJ))


def _no_core_dumps():
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))    # pw-record inherits it


def mem_available_mb():
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def memory_mb():
    """(VmRSS, VmHWM) of this process in MB, or Nones."""
    out = {}
    try:
        with open("/proc/self/status") as f:
            for line in f:
                key, _, value = line.partition(":")
                if key in ("VmRSS", "VmHWM"):
                    out[key] = round(int(value.split()[0]) / 1024, 1)
    except (OSError, ValueError, IndexError):
        pass
    return out.get("VmRSS"), out.get("VmHWM")


class FdReader:
    """A non-blocking pipe end (stdin, the recorder's stdout). read() gives
    bytes, b"" at end of file, or None when nothing is there yet."""

    def __init__(self, fd):
        self.fd = fd
        os.set_blocking(fd, False)

    def fileno(self):
        return self.fd

    def read(self, n):
        try:
            return os.read(self.fd, n)
        except (BlockingIOError, InterruptedError):
            return None


def fd_writer(fd):
    def write(data):
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
    return write


class MicError(Exception):
    """The microphone could not be opened. Fixed text only."""


class Recorder:
    """pw-record writing the microphone into a pipe. The worker builds it
    with PW_RECORD only; the tests give it another argv."""

    name = "pw-record"

    def __init__(self, argv=PW_RECORD):
        self.argv = tuple(argv)
        self.proc = self.reader = None

    def start(self):
        if not os.access(self.argv[0], os.X_OK):
            raise MicError("pw-record is not installed")
        parent, prctl = os.getpid(), _prctl()   # looked up before the fork

        def preexec():
            # Dies with the worker, even if the worker is SIGKILLed; and if the
            # worker already died between fork and prctl, it never starts.
            if prctl:
                prctl(PR_SET_PDEATHSIG, int(signal.SIGKILL), 0, 0, 0)
            if os.getppid() != parent:
                os._exit(127)

        try:
            self.proc = subprocess.Popen(
                list(self.argv), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, close_fds=True,
                preexec_fn=preexec if os.name == "posix" else None)
        except OSError:
            raise MicError("pw-record could not be started")
        fd = self.proc.stdout.fileno()
        if fcntl is not None and hasattr(fcntl, "F_SETPIPE_SZ"):
            try:
                fcntl.fcntl(fd, fcntl.F_SETPIPE_SZ, PIPE_SIZE)
            except OSError:
                pass                # above /proc/sys/fs/pipe-max-size: 64 KiB it is
        self.reader = FdReader(fd)

    def fileno(self):
        return self.reader.fileno()

    def read(self, n):
        return self.reader.read(n)

    def pending(self):
        """Bytes waiting in the pipe (FIONREAD), for the lag."""
        if fcntl is None:
            return 0
        buf = array.array("i", [0])
        try:
            fcntl.ioctl(self.fileno(), termios.FIONREAD, buf, True)
        except OSError:
            return 0
        return buf[0]

    def terminate(self):
        if self.proc.poll() is None:
            self.proc.terminate()

    def kill(self):
        if self.proc.poll() is None:
            self.proc.kill()

    def close(self):
        self.kill()
        try:
            self.proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass
        self.proc.stdout.close()


class AudioBuffer:
    """Audio read from the microphone and not decoded yet. Positions count
    bytes since the session started; samples start at even positions. Over
    `cap` bytes the oldest audio is dropped and counted in `lost`."""

    def __init__(self, cap=MAX_BACKLOG):
        self.cap = cap
        self.data = bytearray()
        self.off = 0                # bytes of data already taken
        self.start = 0              # position of data[off]
        self.lost = 0

    @property
    def end(self):
        return self.start + len(self.data) - self.off

    def size(self):
        """Whole samples' bytes waiting."""
        return (self.end & ~1) - self.start

    def append(self, chunk):
        self.data += chunk
        excess = len(self.data) - self.off - self.cap
        if excess > 0:
            excess += excess & 1
            self.off += excess
            self.start += excess
            self.lost += excess
        self._compact()

    def take(self, n):
        n = min(n, self.size()) & ~1
        chunk = bytes(self.data[self.off:self.off + n])
        self.off += n
        self.start += n
        self._compact()
        return chunk

    def _compact(self):
        if self.off > READ_SIZE:
            del self.data[:self.off]
            self.off = 0

    def reset(self):
        self.data, self.off, self.start, self.lost = bytearray(), 0, 0, 0


def level_of(rms):
    """The meter's 0-LEVELS bars for an RMS of S16 samples."""
    if rms < 1:
        return 0
    db = 20 * math.log10(rms / 32768.0)
    return max(0, min(LEVELS, int((db - LEVEL_FLOOR_DB) / LEVEL_STEP_DB)))


# ---------------------------------------------------------------- the worker
class Worker:
    """The worker's state and main loop.

    engine: an Engine. recorder: a factory for Recorder-like objects. app_in:
    a reader like FdReader (stdin). out: a function taking bytes (stdout)."""

    def __init__(self, engine, recorder, app_in, out, idle=IDLE_S, clock=time.monotonic):
        self.engine, self.new_recorder, self.app_in, self.out = engine, recorder, app_in, out
        self.idle_s, self.clock = idle, clock
        self.sel = selectors.DefaultSelector()
        self.sel.register(app_in, selectors.EVENT_READ, "app")
        self.wake_r, self.wake_w = socket.socketpair()
        self.wake_r.setblocking(False)
        self.sel.register(self.wake_r, selectors.EVENT_READ, "wake")
        self.inbuf = b""
        self.skipping = False           # inside an over-long command line
        self.exit_code = None
        self.ready = False
        self.load_error = None
        self.load_s = 0.0
        self.mic = None                 # the recorder, while the microphone is open
        self.active = False             # a session: from listen until its idle
        self.finishing = None           # stop|mic: no more audio, decode the rest
        self.listen_next = False        # listen asked for during finishing
        self.flushes = collections.deque()  # positions each pending flush decodes up to
        self.session = None
        self.buf = AudioBuffer()
        self.session_bytes = 0
        self.last_partial = ""
        self.next_partial = 0.0
        self.next_audio = 0.0
        self.mic_last = 0.0             # when the recorder last gave audio (or started)
        self.lvl_sum = self.lvl_n = 0
        self.last_active = clock()

    # ------------------------------------------------------------ output
    def emit(self, ev, **kw):
        line = json.dumps(dict(ev=ev, **kw), ensure_ascii=False, separators=(",", ":"))
        try:
            self.out((line + "\n").encode("utf-8"))
        except OSError:                 # the app is gone: nobody to type for
            self.exit_code = EXIT_OK
            self._drop_mic()
            os._exit(EXIT_OK)

    def fail(self, code, msg, exit_code=None):
        self.emit("error", code=code, msg=msg)
        if exit_code is not None:
            self._drop_mic()
            self.exit_code = exit_code

    # ------------------------------------------------------------- start
    def start(self, listen=False):
        self.emit("hello", proto=PROTO, version=__version__, engine=self.engine.name)
        if listen:
            self.cmd_listen()
        self.emit("loading", mem_available_mb=mem_available_mb())
        threading.Thread(target=self._load, name="load", daemon=True).start()

    def _load(self):
        t0 = self.clock()
        try:
            self.engine.load()
        except EngineError as e:
            self.load_error = str(e) or "the speech engine failed"
        except Exception as e:           # never let the thread die silently
            self.load_error = "the speech engine failed (%s)" % type(e).__name__
        self.load_s = self.clock() - t0
        self.wake_w.send(b"x")

    def _loaded(self):
        try:
            self.wake_r.recv(16)
        except (BlockingIOError, InterruptedError):
            return
        if self.ready or self.exit_code is not None:
            return
        if self.load_error:
            self.fail("engine", self.load_error, EXIT_ENGINE)
            return
        self.ready = True
        rss, hwm = memory_mb()
        self.emit("ready", load_s=round(self.load_s, 2), rss_mb=rss, hwm_mb=hwm,
                  backlog_s=self._seconds(self.buf.size()), lost_s=self._seconds(self.buf.lost))
        self.last_active = self.clock()
        if self.active:
            self._open_session()

    # ---------------------------------------------------------- commands
    def _read_app(self):
        data = self.app_in.read(MAX_LINE)
        if data is None:
            return
        if not data:                    # end of input: the app closed or re-executed
            self._drop_mic()
            self.exit_code = EXIT_OK
            return
        self.inbuf += data
        while self.exit_code is None:
            nl = self.inbuf.find(b"\n")
            if nl < 0:
                if len(self.inbuf) > MAX_LINE:
                    self.inbuf = b""
                    if not self.skipping:
                        self.skipping = True
                        self.fail("protocol", "command too long")
                return
            line, self.inbuf = self.inbuf[:nl], self.inbuf[nl + 1:]
            if self.skipping:           # the end of an over-long line
                self.skipping = False
            elif len(line) > MAX_LINE:
                self.fail("protocol", "command too long")
            else:
                self.command(line)

    def command(self, line):
        line = line.strip()
        if not line:
            return
        try:
            msg = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            msg = None
        if not (isinstance(msg, dict) and set(msg) == {"cmd"} and msg["cmd"] in COMMANDS):
            self.fail("protocol", "bad command")     # never echoes what came
            return
        getattr(self, "cmd_" + msg["cmd"])()

    def cmd_listen(self):
        if self.finishing:
            self.listen_next = True
            return
        if self.active:
            return
        rec = self.new_recorder()
        try:
            rec.start()
        except MicError as e:
            self.fail("mic", str(e))
            self.emit("idle", reason="mic", rss_mb=memory_mb()[0], lost_s=0.0)
            return
        self.mic, self.active = rec, True
        self.sel.register(rec, selectors.EVENT_READ, "mic")
        self.buf.reset()
        self.session_bytes = 0
        self.lvl_sum = self.lvl_n = 0
        self.last_partial = ""
        now = self.clock()
        self.mic_last, self.next_audio, self.next_partial = now, now + AUDIO_EVERY, now + PARTIAL_EVERY
        self.emit("listening", recorder=rec.name)
        if self.ready:
            self._open_session()

    def cmd_stop(self):
        if not self.active:
            self.emit("idle", reason="stop", rss_mb=memory_mb()[0], lost_s=0.0)
        elif not self.finishing:
            self._close_mic(graceful=True)
            self.finishing = "stop"

    def cmd_cancel(self):
        self._drop_mic()
        self.listen_next = False
        self._end_session("cancel")

    def cmd_flush(self):
        if not self.active:
            self.emit("final", text="", flush=True)
            return
        self._read_mic(everything=True)         # everything heard up to now
        self.flushes.append(self.buf.end & ~1)

    def cmd_quit(self):
        self._drop_mic()
        self.emit("unloaded", reason="quit")
        self.exit_code = EXIT_OK

    # -------------------------------------------------------- microphone
    def _read_mic(self, everything=False):
        while self.mic:
            data = self.mic.read(READ_SIZE)
            if data is None:
                return
            if not data:                # the recorder ended by itself
                self._mic_failed("the microphone stopped")
                return
            self._take_audio(data)
            if not everything:
                return

    def _take_audio(self, data):
        pos = self.buf.end
        self.buf.append(data)
        self.mic_last = self.clock()
        if pos & 1:
            data = data[1:]
        if len(data) & 1:
            data = data[:-1]
        samples = array.array("h")
        samples.frombytes(data)
        if sys.byteorder == "big":
            samples.byteswap()
        samples = samples[::4]          # a quarter of the samples is plenty for a meter
        self.lvl_sum += sum(map(operator.mul, samples, samples))
        self.lvl_n += len(samples)

    def _mic_failed(self, msg):
        self.fail("mic", msg)
        self._close_mic(graceful=False)
        self.finishing = "mic"

    def _close_mic(self, graceful):
        """Stop the recorder; with graceful, keep what it still flushes
        (SIGTERM, then up to RECORDER_STOP_S of reading, then SIGKILL)."""
        rec, self.mic = self.mic, None
        if rec is None:
            return
        self.sel.unregister(rec)
        if graceful:
            rec.terminate()
            deadline = time.monotonic() + RECORDER_STOP_S
            probe = selectors.DefaultSelector()
            probe.register(rec, selectors.EVENT_READ)
            try:
                while True:
                    left = deadline - time.monotonic()
                    if left <= 0 or not probe.select(left):
                        break
                    data = rec.read(READ_SIZE)
                    if data == b"":
                        break
                    if data:
                        self._take_audio(data)
            finally:
                probe.close()
        rec.close()
        self.emit("mic_closed")

    def _drop_mic(self):
        """Close the microphone at once, without keeping anything."""
        if self.mic is not None:
            try:
                self.sel.unregister(self.mic)
            except (KeyError, ValueError):
                pass
            rec, self.mic = self.mic, None
            rec.close()
            if self.exit_code is None:
                self.emit("mic_closed")

    # ---------------------------------------------------------- decoding
    def _open_session(self):
        if self.session is None:
            try:
                self.session = self.engine.session()
            except EngineError as e:
                self.fail("engine", str(e) or "the recognizer failed", EXIT_ENGINE)
            self.session_bytes = 0

    def _decode(self, budget=DECODE_STEP):
        """Feed waiting audio to the recognizer, at most `budget` chunks."""
        while self.session and self.exit_code is None:
            if self.flushes and self.buf.start >= self.flushes[0]:
                self._flush_done()
                continue
            if budget <= 0:
                break
            if self.flushes:            # exactly up to the flush, then its final
                limit = min(CHUNK, self.flushes[0] - self.buf.start)
            elif self.finishing or self.buf.size() >= CHUNK:
                limit = CHUNK
            else:
                break
            n = min(limit, self.buf.size())
            if n <= 0:
                break
            self._accept(self.buf.take(n))
            budget -= 1

    def _accept(self, pcm):
        try:
            endpoint = self.session.accept(pcm)
            self.session_bytes += len(pcm)
            if not endpoint:
                return
            text, conf = self.session.result()
            if text:
                self._final(text, conf)
            elif self.last_partial:
                # The phrase ended with nothing (a cough the partial took for
                # a word): the app still shows that partial. last_partial is
                # always what the app was last told.
                self.emit("partial", text="")
            self.last_partial = ""
            if self.session_bytes >= SESSION_CAP_S * BYTES_PER_S:
                # A long dictation keeps growing the decoder (a 66 s session
                # peaked at 175 MB): a fresh recognizer at a phrase boundary.
                self.session.close()
                self.session = None
                self._open_session()
        except EngineError as e:
            self.fail("engine", str(e) or "the recognizer failed", EXIT_ENGINE)

    def _final(self, text, conf, flush=False):
        kw = {"text": text}
        if conf is not None:
            kw["conf"] = conf
        if flush:
            kw["flush"] = True
        self.emit("final", **kw)

    def _flush_done(self):
        self.flushes.popleft()
        try:
            text, conf = self.session.final()
        except EngineError as e:
            self.fail("engine", str(e) or "the recognizer failed", EXIT_ENGINE)
            return
        self.last_partial = ""
        self._final(text, conf if text else None, flush=True)

    def _finish(self):
        """The audio of a stopped session is all decoded: its last words."""
        while self.flushes and self.exit_code is None:     # flushes asked during the stop
            self._flush_done()
        if self.exit_code is not None:
            return
        try:
            text, conf = self.session.final()
        except EngineError as e:
            self.fail("engine", str(e) or "the recognizer failed", EXIT_ENGINE)
            return
        if text:
            self._final(text, conf)
        self._end_session(self.finishing)

    def _end_session(self, reason):
        if self.session is not None:
            self.session.close()
            self.session = None
        lost = self.buf.lost
        self.buf.reset()
        self.flushes.clear()
        self.active, self.finishing = False, None
        self.last_active = self.clock()
        self.emit("idle", reason=reason, rss_mb=memory_mb()[0], lost_s=self._seconds(lost))
        if self.listen_next and self.exit_code is None:
            self.listen_next = False
            self.cmd_listen()

    # -------------------------------------------------------------- loop
    def tick(self):
        """Everything timed: the mic watchdog, audio events, decoding,
        partials, the end of a stop and the keep-warm limit."""
        now = self.clock()
        if self.mic and now - self.mic_last >= MIC_TIMEOUT:     # never started, or stalled
            self._mic_failed("no audio from the microphone")
        if self.mic and now >= self.next_audio:
            rms = math.sqrt(self.lvl_sum / self.lvl_n) if self.lvl_n else 0.0
            self.lvl_sum = self.lvl_n = 0
            lag = self.mic.pending() + self.buf.size()
            self.emit("audio", level=level_of(rms), lag_s=self._seconds(lag))
            self.next_audio = now + AUDIO_EVERY
        if not self.ready or self.exit_code is not None:
            return
        self._decode()
        if self.exit_code is not None:
            return
        if self.mic and self.session and now >= self.next_partial:
            try:
                partial = self.session.partial()
            except EngineError as e:
                self.fail("engine", str(e) or "the recognizer failed", EXIT_ENGINE)
                return
            if partial != self.last_partial:
                self.emit("partial", text=partial)
                self.last_partial = partial
            self.next_partial = now + PARTIAL_EVERY
        if self.finishing and self.session and self.buf.size() == 0:
            self._finish()
        elif not self.active and now - self.last_active >= self.idle_s:
            self.emit("unloaded", reason="idle")
            self.exit_code = EXIT_OK

    def timeout(self):
        """How long the next select may wait."""
        if not self.ready:
            return LISTEN_TICK if self.mic else None
        if self.session and (self.finishing or self.flushes or self.buf.size() >= CHUNK):
            return 0.0
        if self.mic or self.active:
            return LISTEN_TICK
        return max(0.0, self.last_active + self.idle_s - self.clock())

    def step(self, wait=None):
        """One turn of the loop: wait for input (at most `wait` seconds, or
        timeout()), handle it, then tick()."""
        limit = self.timeout()
        if wait is not None:
            limit = wait if limit is None else min(limit, wait)
        for key, _ in self.sel.select(limit):
            if self.exit_code is not None:
                break
            if key.data == "app":
                self._read_app()
            elif key.data == "wake":
                self._loaded()
            elif key.data == "mic" and self.mic is not None:
                self._read_mic()
        if self.exit_code is None:
            self.tick()

    def run(self, listen=False):
        self.start(listen)
        while self.exit_code is None:
            self.step()
        return self.exit_code

    def close(self):
        self._drop_mic()
        self.sel.close()
        self.wake_r.close()
        self.wake_w.close()

    @staticmethod
    def _seconds(nbytes):
        return round(nbytes / BYTES_PER_S, 2)


# --------------------------------------------------------------- entry point
def parse_args(argv):
    p = argparse.ArgumentParser(prog="airkeys-zero-voice", add_help=False)
    p.add_argument("--model", required=True)
    p.add_argument("--lib", default=DEFAULT_LIB)
    p.add_argument("--listen", action="store_true")
    p.add_argument("--idle", type=float, default=IDLE_S)
    p.add_argument("--proto", type=int, default=PROTO)
    p.add_argument("--engine", default="vosk")
    return p.parse_known_args(argv)


def main(argv=None, out=None, app_in=None):
    """The worker process. Returns its exit code (the launcher exits with it)."""
    if sys.platform.startswith("linux") and not harden():
        return EXIT_OK
    out = out or fd_writer(1)
    app_in = app_in or FdReader(0)
    try:
        args, unknown = parse_args(sys.argv[1:] if argv is None else argv)
    except SystemExit:
        return EXIT_USAGE
    hello = dict(ev="hello", proto=PROTO, version=__version__, engine=args.engine)

    def refuse(code, msg, status):
        for ev in (hello, dict(ev="error", code=code, msg=msg)):
            out((json.dumps(ev, separators=(",", ":")) + "\n").encode("utf-8"))
        return status

    if unknown or args.proto != PROTO or args.engine not in ENGINES:
        return refuse("version", "this worker speaks protocol %d" % PROTO, EXIT_VERSION)
    if not (os.path.isabs(args.model) and os.path.isabs(args.lib)):
        return refuse("engine", "the model and library paths must be absolute", EXIT_ENGINE)
    idle = min(max(args.idle, 1.0), 3600.0) if math.isfinite(args.idle) else IDLE_S
    worker = Worker(ENGINES[args.engine](args), Recorder, app_in, out, idle=idle)
    try:
        code = worker.run(listen=args.listen)
    except Exception as e:              # the type and place only: never the text
        tb = e.__traceback__
        while tb.tb_next:
            tb = tb.tb_next
        where = "%s:%d" % (os.path.basename(tb.tb_frame.f_code.co_filename), tb.tb_lineno)
        worker._drop_mic()
        worker.fail("engine", "internal error (%s at %s)" % (type(e).__name__, where))
        print("airkeys-zero-voice: %s at %s" % (type(e).__name__, where), file=sys.stderr)
        code = EXIT_ENGINE
    worker.close()
    return code
