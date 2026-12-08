"""App side of voice dictation: the worker process, the memory guard and the
typing batches. All of it is testable off the device: nothing here loads the
speech library (only the worker does, see voice_worker.py) or draws.

The worker (/usr/lib/airkeys-zero/airkeys-zero-voice) is a separate process
that holds the speech model, owns the microphone while a dictation runs and
answers in JSON lines (the protocol is in voice_worker.py's docstring). It
runs one of two speech engines (voicemodels.ENGINES): "moonshine" (more
accurate, it keeps the four cores busy) or "vosk" (lighter). Its command
line is fixed and built here: the engine, that engine's own library (LIBS)
and the installed model's folder; a worker whose hello names another engine
is treated like one from another version. The app:
- starts it from its main thread (the worker's PR_SET_PDEATHSIG follows the
  thread that started it), in its own process group (APPLaunch's Esc-hold
  kill of the group then reaches it), with only stdin, stdout and stderr;
- reads its events without ever blocking, and keeps the reason it gave for
  its last error and a short tail of its stderr for the log (the engine's
  messages, never recognized text), logged only when something went wrong;
- judges its lag by its engine's rules (_Tracker.behind: the lag tables
  below), to say it is behind, or to stop dictation before audio would be
  dropped (LAG_HARD);
- passes the worker the fixed trial flags the file voice-tuning.json asks
  for (read_tuning: a longer Moonshine pass, its longest line, ONNX Runtime
  on one thread, the scheduling policy, fewer malloc arenas), and moves
  Moonshine's lag rules by a longer pass;
- kills it when the microphone does not close in time after stop or cancel
  (a stop waits longer for a worker seen to be slow: STOP_SLOW_MAX), and on
  exit (stdin closed, SIGTERM, SIGKILL soon after).

Recognized text is never logged here: not in an error, not in a protocol
complaint (the line itself is never printed).

AIRKEYS_VOICE_TEST (the same variable voicemodels.py reads) replaces the
worker with FakeWorker and the memory readings with fixed ones, for
screenshots and smoke tests: no microphone, no model, nothing typed that was
really said. Words in it, besides voicemodels' own: "worker:slow" (a long
load), "worker:behind" (recognition stays behind the voice, enough to say so
but not to stop), "worker:mic" (the microphone fails), "worker:engine" (the
recognizer fails while loading), "worker:old" (a worker from another AirKeys
version), "mem:tight" and "mem:refuse" (less free memory).
"""

import collections
import json
import math
import os
import signal
import stat
import subprocess
import sys
import time

from . import __version__, btsetup, keymap, voicemodels

WORKER = "/usr/lib/airkeys-zero/airkeys-zero-voice"
# Each engine's library, as the package installs it (voice_worker.LIBS, which
# is not imported here: that module imports the speech libraries' bindings).
LIBS = {voicemodels.MOONSHINE: "/usr/lib/airkeys-zero/moonshine/libmoonshine.so",
        voicemodels.VOSK: "/usr/lib/airkeys-zero/libvosk.so"}
PROTO = 1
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
# The worker reads a command only between its passes, and a worker that has
# fallen behind (a pass taking longer than the audio it decodes, or the
# device short of memory) may take seconds over one: killed then, all it
# still held would be lost, which is just what a stop (Ctrl+Alt+V, the
# LAG_HARD stop) must not do. So a stop waits on top of STOP_DEADLINE (and
# the longest normal pass's extra, see _Tracker.pass_max) for as long as
# the longest pass seen beyond a normal one (the longest silence between
# its events while the microphone was open, less the longest normal pass),
# at most STOP_SLOW_MAX s, and the log says so. A cancel (Esc,
# the PC gone) keeps STOP_DEADLINE: nothing of it is typed, and the
# microphone must close at once.
STOP_SLOW_MAX = 8.0
QUIT_WAIT = 2.0             # s after "quit" before SIGTERM (voice off, language change)
KILL_WAIT = 0.5             # s after SIGTERM before SIGKILL

# --------------------------------------------------------------- memory guard
# Every number is MiB. The model's own need (voicemodels.model(lang,
# engine=...)["need_mb"]: Vosk 125 es, 150 en; Moonshine 140 es, 175 en)
# sets the levels: "ok" from need + OK_MARGIN, "tight" (works by pushing
# other programs into zram, slower) from need - FLOOR_MARGIN with enough zram
# free. Measured on the device on 2026-12-03: 96 free with the HDMI desktop
# running (Vosk es works, slowly), 142 with it paused. All of them are to be
# calibrated on the device.
OK_MARGIN = 15
FLOOR_MARGIN = 35
ZRAM_MIN_FREE = 64          # free zram needed to accept "tight"
DESKTOP_FREES = 45          # what pausing the desktop gave back (96 -> 142)
PSI_BUSY = 10.0             # /proc/pressure/memory "full avg10" (%) that rules out ok/tight
# While the worker runs (checked every few seconds): stop dictation when
DISK_SWAP_GROWTH = 16       # SD-card swap use grew this much since the start,
PSI_FULL_STOP = 20.0        # the whole system stalls on memory this much,
AVAIL_STOP = 24             # MemAvailable got this low (before the OOM killer acts),
# or recognition is LAG_HARD behind the voice (_Tracker.behind).
LEVELS = ("refuse", "tight", "ok")

# ------------------------------------------------------------------ the lag
# The worker's lag_s: seconds of audio heard and not decoded yet. Falling
# behind is no reason to stop a dictation: people pause between sentences,
# and the recognizer catches up then (on the device, Moonshine caught up in
# each pause, and still passed the old 4 s stop after 1m45s of sentences
# read back to back). So recognition behind the voice is only said (the
# "slow" info line), and dictation stops only at LAG_HARD, before the
# worker would have to drop audio. That stop finishes the dictation as
# Ctrl+Alt+V does (app.voice_lag_stop): the microphone closes and what the
# worker holds is still decoded and typed, so nothing said is lost.
# - LAG_SLOW, per engine: says it is behind past this (to be calibrated on
#   the device). Moonshine decodes in passes of 1 s of audio, so up to
#   about 1 s of lag is its normal (it read 0.2-1.0 s while keeping up,
#   emulated): its line is Vosk's plus that second.
LAG_SLOW = {voicemodels.MOONSHINE: 2.5, voicemodels.VOSK: 1.5}
# - LAG_HARD, any engine: dictation stops at this lag. The worker keeps at
#   most voice_worker.MAX_BACKLOG bytes of undecoded audio (1 MiB) and drops
#   the oldest past it; at its 32000 bytes per s (BYTES_PER_S: 16 kHz, 16-bit
#   mono) that is WORKER_BUFFER_S, 32.8 s. The buffered audio is never more
#   than the lag (the lag also counts what is still in the recorder's pipe
#   and Moonshine's current pass), so the buffer never overflows while the
#   lag is under it. The app sees the lag late: an audio event every 0.5 s
#   (voice_worker.AUDIO_EVERY), none during a Moonshine pass (up to about
#   the longest one, the step or CATCHUP_MAX_S: 3 s at most), and a check
#   every 2 s (app.VOICE_WATCH); the lag grows by at most 1 s per s
#   meanwhile. At 24 s, plus a trial pass's extra (up to 2 s, see
#   STEP_DEFAULT), plus those 5.5 s, it is still under 31.5 s: no audio is
#   ever dropped before the stop.
WORKER_BUFFER_S = (1 << 20) / (16000 * 2)
LAG_HARD = 24.0
# The microphone opens before the model loads (Moonshine 3.5-7 s on the
# device, Vosk 7.5-10 s), so at "ready" the worker holds all of that audio:
# a backlog (ready's backlog_s) it reports as lag until it is decoded.
# Until the lag is down to LAG_SLOW - LAG_JITTER (caught up: its spread then
# stays under LAG_SLOW) it only has to fall: at least CATCHUP_RATE s per s
# from "ready", give or take LAG_JITTER (where Moonshine's pass is when the
# event goes out; Vosk's first decode, about 1 s late when emulated). A
# decoder at a real-time factor r clears 1/r - 1 s of backlog per s
# (Moonshine's passes nearer 1 - r): 0.1 at 0.9, so no cold start up to 0.9
# is even called slow; one that does not fall (r >= 1) is above the line
# after LAG_JITTER / CATCHUP_RATE = 12.5 s (Vosk; Moonshine's spread grows
# with its longest pass, see CATCHUP_MAX_S: 25 s) and called slow from the
# next check (it is stopped only at LAG_HARD, as any other). (The device
# decodes at 0.44-0.63 with Vosk, 0.88 with Moonshine.)
CATCHUP_RATE = {voicemodels.MOONSHINE: 0.08, voicemodels.VOSK: 0.08}
LAG_JITTER = {voicemodels.MOONSHINE: 1.0, voicemodels.VOSK: 1.0}

# ------------------------------------------------------------------ trials
# Moonshine's pass (voice_worker's MOONSHINE_STEP_S, STEP_RANGE and
# CATCHUP_MAX_S, the same numbers: the app does not import the worker). The
# tables above are for STEP_DEFAULT. A longer pass costs less CPU (on the
# device, 2 s: about 13 % less) and holds that much more audio before it is
# decoded, so the lag reads and spreads up to that much higher: with a step
# s, LAG_SLOW, LAG_HARD, LAG_JITTER and the "caught up" line of Moonshine
# all grow by s - STEP_DEFAULT (LAG_HARD at most to 26 s, still under
# WORKER_BUFFER_S with the margin above). A cold start that does not fall is
# then called slow later (LAG_JITTER / CATCHUP_RATE: 25 s at 1 or 2 s).
STEP_DEFAULT = 1.0
STEP_RANGE = (1.0, 3.0)
# While it is behind, the worker's Moonshine takes passes of up to this much
# audio (never less than the step), so no event comes for that long: the
# spread of the lag (LAG_JITTER) and STOP_DEADLINE (the worker reads a stop
# or a cancel only between passes) grow by the longest pass, max(step,
# CATCHUP_MAX_S), less STEP_DEFAULT. The slow line, LAG_HARD and the caught-up
# line do not: those passes only move audio from the worker's buffer into
# the pass, and the lag counts both.
CATCHUP_MAX_S = 2.0
# Trial settings, only for trying on the device what suits it best: the JSON
# file voice-tuning.json in the app's config folder, read at each dictation
# start (a warm worker started with other ones is replaced), e.g.
# {"moonshine_step_s": 2, "worker_sched": "other"}. No menu sets them. Each
# key takes only the values below; anything else (another value, another
# key) is ignored and logged. Each value maps to a fixed flag or variable
# chosen here: nothing from the file reaches the worker's command line as
# it is. Vosk ignores the Moonshine keys.
# - moonshine_step_s: Moonshine's pass in s, a number in STEP_RANGE (--step).
STEP_KEY = "moonshine_step_s"
# - moonshine_vad_max_s: Moonshine's longest line in s, its option
#   vad_max_segment_duration (15 by default): a shorter one bounds each
#   pass's cost on long speech, but may cut a word (--vad-max).
VAD_KEY = "moonshine_vad_max_s"
VAD_CHOICES = (8, 10, 15)
# - moonshine_ort_single: true runs ONNX Runtime on one thread, to see how
#   much of the CPU its thread pool spends waiting (--ort-single). A
#   measurement only: it will fall behind.
ORT_KEY = "moonshine_ort_single"
# - worker_sched: the worker's scheduling policy, "batch" (the default) or
#   "other" (--sched other); nice 10 either way.
SCHED_KEY = "worker_sched"
SCHED_CHOICES = ("batch", "other")
# - malloc_arena_2: true gives the worker MALLOC_ARENA_MAX=2 (fewer glibc
#   arenas for the model's threads: less memory, maybe slower). glibc reads
#   it as the process starts, before the launcher empties its environment.
ARENA_KEY = "malloc_arena_2"
MOONSHINE_KEYS = (STEP_KEY, VAD_KEY, ORT_KEY)
TRIAL_KEYS = MOONSHINE_KEYS + (SCHED_KEY, ARENA_KEY)
TRIAL_FILE_MAX = 4096           # bytes: a trial file is one short line
# What a worker is started with. vad_max None: the library's own.
Tuning = collections.namedtuple("Tuning", "step vad_max ort_single sched arena")
TUNING_DEFAULT = Tuning(STEP_DEFAULT, None, False, "batch", False)


def engine_tuning(engine, tuning=None, step=None):
    """tuning (TUNING_DEFAULT if None), with step instead of its own when
    given, as a worker of this engine uses it: Vosk has no Moonshine keys."""
    tuning = tuning or TUNING_DEFAULT
    if step is not None:
        tuning = tuning._replace(step=step)
    if engine != voicemodels.MOONSHINE:
        tuning = tuning._replace(step=STEP_DEFAULT, vad_max=None, ort_single=False)
    return tuning


def _read_trial_file(path):
    """(data, None) from the trial file at path, or (None, why) (why None:
    no file). Never an error, never a wait: a broken trial file must not
    stop dictation or hang the screen (a FIFO or a device there is refused
    without reading)."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return None, None
    except Exception:
        return None, "unreadable"
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > TRIAL_FILE_MAX:
            return None, "not a short file"
        raw = os.read(fd, TRIAL_FILE_MAX + 1)
        data = json.loads(raw.decode("utf-8-sig"))
    except Exception:
        return None, "not JSON"
    finally:
        os.close(fd)
    if not isinstance(data, dict):
        return None, "not a JSON object"
    return data, None


def _number(value):
    """A finite JSON number (not true or false, NaN or a huge integer)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def _trial_value(key, value):
    """(the value to use, a note for the log): the note says what is used,
    or why value was ignored (then the value is None). Never the value
    itself when it is ignored: only fixed text."""
    if key == STEP_KEY:
        if not _number(value):
            return None, "%s ignored (not a number)" % key
        value = round(float(value), 1)
        if STEP_RANGE[0] <= value <= STEP_RANGE[1]:
            return value, "Moonshine pass %.1f s" % value
        return None, "%s ignored (outside %g-%g s)" % (key, STEP_RANGE[0], STEP_RANGE[1])
    if key == VAD_KEY:
        if _number(value) and value in VAD_CHOICES:
            choice = VAD_CHOICES[VAD_CHOICES.index(value)]
            return choice, "Moonshine longest line %d s" % choice
        return None, "%s ignored (not %s or %d)" % (
            key, ", ".join("%d" % v for v in VAD_CHOICES[:-1]), VAD_CHOICES[-1])
    if key == SCHED_KEY:
        if isinstance(value, str) and value in SCHED_CHOICES:
            choice = SCHED_CHOICES[SCHED_CHOICES.index(value)]
            return choice, "scheduling %s" % choice
        return None, "%s ignored (not %s)" % (key, " or ".join(SCHED_CHOICES))
    # ORT_KEY, ARENA_KEY: true or false.
    if isinstance(value, bool):
        return value, "%s %s" % (key, "true" if value else "false")
    return None, "%s ignored (not true or false)" % key


def read_tuning(path, engine=voicemodels.MOONSHINE):
    """(tuning, notes) from the trial file at path, for a worker of this
    engine. tuning: a Tuning (TUNING_DEFAULT for whatever the file does not
    set well). notes: None when there is no file, else what was used and
    what was ignored, for the log (fixed text and numbers: never a value
    that was ignored, never another key's name)."""
    data, why = _read_trial_file(path)
    if data is None:
        return TUNING_DEFAULT, (None if why is None else ["ignored (%s)" % why])
    fields, notes = {}, []
    for key, field in ((STEP_KEY, "step"), (VAD_KEY, "vad_max"), (ORT_KEY, "ort_single"),
                       (SCHED_KEY, "sched"), (ARENA_KEY, "arena")):
        if key not in data or (key in MOONSHINE_KEYS and engine != voicemodels.MOONSHINE):
            continue
        value, note = _trial_value(key, data[key])
        notes.append(note)
        if value is not None:
            fields[field] = value
    unknown = sum(1 for key in data if key not in TRIAL_KEYS)
    if unknown:
        notes.append("%d other key%s ignored" % (unknown, "" if unknown == 1 else "s"))
    return engine_tuning(engine, TUNING_DEFAULT._replace(**fields)), notes

# Fixed readings for AIRKEYS_VOICE_TEST (see the module docstring): "tight"
# is tight for both Spanish models and Vosk's English one (Moonshine's
# English one needs more: refused there).
TEST_MEMORY = {"ok": 200.0, "tight": 120.0, "refuse": 60.0}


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


def verdict_back(snap, need, held, back=0.0):
    """The level of a model already loaded (its worker holding `held` MiB)
    when the desktop comes back under it: what verdict() would have said
    before loading it next to the desktop. MemAvailable leaves out what the
    model holds (counted back in), and still has what the desktop will take
    again (DESKTOP_FREES, counted out) less `back`, the MiB it has already
    taken back when this is read (LightDM may be up again by then: never
    counted twice). Other apps' services coming back with it ("Also pause
    other apps") are left to must_stop's checks. An unknown snapshot (None)
    is "ok"."""
    if snap is None:
        return "ok"
    back = min(max(0.0, back), DESKTOP_FREES)
    return _level(snap, snap["avail"] + held - (DESKTOP_FREES - back), need)


def must_stop(start, snap, lagging=False):
    """While the worker runs: why dictation must stop now, or None.
    "swap_disk" (the SD card is being used as memory), "pressure" (the
    system stalls on memory), "low_memory", or "lag" (lagging: recognition
    is LAG_HARD behind, see _Tracker.behind)."""
    if snap is not None:
        if start is not None and snap["disk_used"] - start["disk_used"] >= DISK_SWAP_GROWTH:
            return "swap_disk"
        if snap["psi_full"] is not None and snap["psi_full"] >= PSI_FULL_STOP:
            return "pressure"
        if snap["avail"] < AVAIL_STOP:
            return "low_memory"
    if lagging:
        return "lag"
    return None


# ------------------------------------------------------------------ the worker
def worker_argv(model, listen, engine, idle=IDLE_S, worker=WORKER, step=None, tuning=None):
    """The worker's fixed command line: the engine and its own library, and
    the model folder (from voicemodels, never from the user). tuning (or
    step alone): the trial settings (read_tuning), each a fixed flag, given
    only when it is not the default and the engine has it."""
    if engine not in LIBS:
        raise ValueError("unknown speech engine")
    tuning = engine_tuning(engine, tuning, step)
    argv = [worker, "--model", os.path.abspath(model), "--lib", LIBS[engine]]
    if listen:
        argv.append("--listen")
    argv += ["--idle", "%d" % idle, "--proto", "%d" % PROTO, "--engine", engine]
    if engine == voicemodels.MOONSHINE:
        if tuning.step != STEP_DEFAULT and STEP_RANGE[0] <= tuning.step <= STEP_RANGE[1]:
            argv += ["--step", "%.1f" % tuning.step]
        if tuning.vad_max in VAD_CHOICES:
            argv += ["--vad-max", "%d" % VAD_CHOICES[VAD_CHOICES.index(tuning.vad_max)]]
        if tuning.ort_single is True:
            argv.append("--ort-single")
    if tuning.sched == "other":
        argv += ["--sched", "other"]
    return argv


def worker_env(environ=None, arena=False):
    """What the worker needs from the app's environment: the launcher keeps
    only XDG_RUNTIME_DIR and HOME (pw-record finds the user's PipeWire with
    them) and sets its own PATH and locale. arena (the trial's
    malloc_arena_2): MALLOC_ARENA_MAX=2, which glibc reads as the worker
    starts."""
    env = os.environ if environ is None else environ
    out = {"PATH": "/usr/bin:/bin"}
    for key in ("XDG_RUNTIME_DIR", "HOME"):
        if os.path.isabs(env.get(key, "")):
            out[key] = env[key]
    if arena is True:
        out["MALLOC_ARENA_MAX"] = "2"
    return out


class _Tracker:
    """What the app needs to know about a worker, kept up to date from its
    events: loaded, the microphone, open dictations, the level and the lag.
    Shared by WorkerClient and FakeWorker. engine: the speech engine it was
    started with (its lag rules are that engine's). tuning (or step alone):
    the trial settings it was started with (read_tuning)."""

    def __init__(self, lang, model, clock, engine, step=None, tuning=None):
        self.lang, self.model, self.clock, self.engine = lang, model, clock, engine
        self.tuning = engine_tuning(engine, tuning, step)
        self.step = self.tuning.step
        # s added to this engine's LAG_SLOW, LAG_HARD and the caught-up line:
        # a longer Moonshine pass (see STEP_DEFAULT).
        self.extra = self.step - STEP_DEFAULT
        # The longest pass of audio it takes normally (Moonshine: the step,
        # or CATCHUP_MAX_S while behind), and its s beyond STEP_DEFAULT:
        # added to LAG_JITTER and STOP_DEADLINE.
        moonshine = engine == voicemodels.MOONSHINE
        self.pass_max = max(self.step, CATCHUP_MAX_S) if moonshine else self.step
        self.pass_extra = self.pass_max - STEP_DEFAULT
        self.started_at = clock()
        self.hello = None               # the hello event, once checked
        self.loaded = False             # "ready" came
        self.mic = False                # between "listening" and "mic_closed"
        self.sessions = 0               # listens not yet answered with "idle"
        # level: the meter, 0-8, as the worker measured it after its gain
        # (shown as it is). lag: the last lag_s (see LAG_HARD).
        self.level, self.lag = 0, 0.0
        self.backlog = 0.0              # s of audio recorded while the model loaded
        self.catching_up = False        # that backlog is still being decoded
        self.ready_at = None            # when "ready" came
        self.rss = 0.0                  # MiB the worker holds, as "ready" or "idle" last said
        self.gone = False               # the process has exited (the "exit" event)
        self.quitting = False           # quit or kill asked: no more commands
        self.error = None               # the last error code
        self.why = ""                   # ... and why, in the worker's own (fixed) words
        self._stop_at = None            # when stop/cancel asked the mic to close
        self._stop_limit = STOP_DEADLINE    # ... and how long it may take (s)
        # The longest silence between its events while loaded with the
        # microphone open (s): about the pass's time, as no event goes out
        # during one (see STOP_SLOW_MAX).
        self.slowest = 0.0
        self._event_at = None

    @property
    def session(self):
        return self.sessions > 0

    def note(self, ev):
        """Update the state from one event (already checked to be a dict)."""
        kind = ev.get("ev")
        now = self.clock()
        if self.loaded and self.mic and self._event_at is not None:
            self.slowest = max(self.slowest, now - self._event_at)
        self._event_at = now
        if kind == "listening":
            self.mic = True
            self.why = ""               # (the last dictation's trouble is not this one's)
        elif kind == "mic_closed":
            self.mic = False
            self._stop_at = None
            # No live audio left to keep up with (the "audio" events end
            # here): what is left is only decoded, however long it takes.
            # The load's backlog was the first dictation's: none after it.
            self.lag = 0.0
            self.catching_up = False
        elif kind == "ready":
            self.loaded = True
            self.ready_at = self.clock()
            backlog = ev.get("backlog_s")
            if isinstance(backlog, (int, float)) and not isinstance(backlog, bool):
                self.backlog = max(0.0, float(backlog))
            self.catching_up = self.backlog > 0
            self._note_rss(ev)
        elif kind == "audio":
            level = ev.get("level")
            if isinstance(level, int) and not isinstance(level, bool):
                self.level = max(0, min(8, level))
            lag = ev.get("lag_s")
            if self.loaded and isinstance(lag, (int, float)) and not isinstance(lag, bool):
                self.lag = max(0.0, float(lag))
                if self.lag <= self.caught_up_lag():
                    self.catching_up = False        # caught up: the usual rules from now on
        elif kind == "idle":
            self.sessions = max(0, self.sessions - 1)
            self.level, self.lag = 0, 0.0
            self.catching_up = False
            self._note_rss(ev)
        elif kind == "error":
            self.error = ev.get("code")
            why = ev.get("msg")
            self.why = why if isinstance(why, str) else ""
        elif kind == "exit":
            self.gone, self.mic, self.sessions = True, False, 0

    def caught_up_lag(self):
        """A lag this low says the load's backlog is decoded: low enough
        that its usual spread (LAG_JITTER, at the step) stays under
        LAG_SLOW. A longer Moonshine pass moves it up as much as LAG_SLOW
        (its lag never reads lower than about one pass's decoding)."""
        return self.lag_slow() - LAG_JITTER.get(self.engine, 0.0)

    def lag_slow(self):
        return LAG_SLOW.get(self.engine, 0.0) + self.extra

    def lag_hard(self):
        """The lag at which dictation stops: LAG_HARD, plus a longer
        Moonshine pass's extra (always under WORKER_BUFFER_S)."""
        return LAG_HARD + self.extra

    def lag_jitter(self):
        """The lag's spread while it catches up: no event during a pass,
        and Moonshine's passes are then up to pass_max."""
        return LAG_JITTER.get(self.engine, 0.0) + self.pass_extra

    def allowance(self, now):
        """s of lag that are still the load's backlog: all of it at "ready",
        then less by CATCHUP_RATE each second, until the lag has caught up."""
        if not (self.loaded and self.catching_up and self.ready_at is not None):
            return 0.0
        rate = CATCHUP_RATE.get(self.engine, 0.0)
        return max(0.0, self.backlog - (now - self.ready_at) * rate)

    def live_lag(self, now):
        """The lag that says the recognizer cannot keep up: the reported
        lag minus what is left of the load's backlog (allowance)."""
        if not self.loaded or self.ready_at is None:
            return 0.0
        return max(0.0, self.lag - self.allowance(now))

    def behind(self, now):
        """How far recognition is behind the voice, by this engine's rules:
        None, "slow" (worth saying: dictation goes on, and catches up in the
        pauses) or "stop" (LAG_HARD: dictation must stop before the worker
        drops audio). Only while a dictation is open on a loaded model.

        "stop" is judged on the whole lag as reported, the load's backlog
        included: the worker's buffer holds all of it. "slow": while it
        catches up with the load's backlog, the lag only has to fall
        (live_lag within LAG_JITTER), so a long backlog cleared slowly is
        never called slow, and one that does not fall is within seconds;
        then LAG_SLOW."""
        if not (self.loaded and self.session):
            return None
        if self.lag >= self.lag_hard():
            return "stop"
        live = self.live_lag(now)
        if self.allowance(now) > 0:
            return "slow" if live > self.lag_jitter() else None
        if live > self.lag_slow():
            return "slow"
        return None

    def _note_rss(self, ev):
        rss = ev.get("rss_mb")
        if isinstance(rss, (int, float)) and not isinstance(rss, bool) and rss >= 0:
            self.rss = float(rss)

    def stop_margin(self):
        """s a stop waits beyond STOP_DEADLINE (and the longest normal
        pass's extra): the longest pass seen beyond the longest normal one
        (pass_max), at most STOP_SLOW_MAX."""
        return min(STOP_SLOW_MAX, max(0.0, self.slowest - self.pass_max))

    def _asked_stop(self, graceful=False):
        """stop (graceful) or cancel asked the microphone to close: by when
        it must have (_deadlines). A cancel after a stop shortens the wait
        to a cancel's own from now."""
        if not self.mic:
            return
        now = self.clock()
        limit = STOP_DEADLINE + self.pass_extra
        margin = self.stop_margin() if graceful else 0.0
        if self._stop_at is None:
            self._stop_at, self._stop_limit = now, limit + margin
            if margin > 0:
                log("worker slow (passes up to %.1f s): %.1f s for its stop"
                    % (self.slowest, limit + margin))
        elif not graceful:
            self._stop_limit = min(self._stop_limit, now - self._stop_at + limit)


class WorkerClient(_Tracker):
    """The real worker process. Never blocks the caller except close().

    popen, read and kill are replaced in the tests. read(fd) returns bytes,
    b"" at the end of the stream, or None when nothing is there yet.
    engine: one of LIBS (ValueError for any other, before anything runs)."""

    def __init__(self, lang, model, listen, engine, popen=subprocess.Popen,
                 clock=time.monotonic, read=None, environ=None, worker=WORKER,
                 step=None, tuning=None):
        _Tracker.__init__(self, lang, model, clock, engine, step, tuning)
        self._read = read or _read_fd
        argv = worker_argv(model, listen, engine, worker=worker, tuning=self.tuning)
        # From the main thread, in the app's process group (no new session),
        # no other descriptor inherited: not the keyboard grab, not the
        # daemon's socket.
        self.proc = popen(argv,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, close_fds=True,
                          env=worker_env(environ, arena=self.tuning.arena))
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
        self._asked_stop(graceful=True)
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
                if ev.get("engine") != self.engine:
                    # As wrong as another version: not the worker this app
                    # asked for (the app says the same: restart AirKeys).
                    events.append(self._broken("version", "the worker runs another engine"))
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
        # (A longer Moonshine pass, or a slow worker's stop: the worker reads
        # the command after its pass, see _asked_stop.)
        if self._stop_at is not None and self.mic and now - self._stop_at > self._stop_limit:
            why = "the microphone did not close in time"
            log("%s (%.1f s): stopping the worker" % (why, self._stop_limit))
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
        """For the log after a failure: why, if the worker said it (often
        with nothing on stderr: a library it must not load), and its last
        stderr lines."""
        said = (self.why, self._err.decode("utf-8", "replace"))
        return " | ".join(filter(None, map(btsetup.log_tail, said)))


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

    def __init__(self, lang, model, listen, engine, clock=time.monotonic, words=(),
                 step=None, tuning=None):
        if engine not in LIBS:
            raise ValueError("unknown speech engine")      # (as the real one)
        _Tracker.__init__(self, lang, model, clock, engine, step, tuning)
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
        self.hello = {"ev": "hello", "proto": PROTO, "version": __version__, "engine": engine}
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
            self.queue.append({"ev": "idle", "reason": cmd, "rss_mb": 120, "hwm_mb": 125,
                               "lost_s": 0.0})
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
        return self.why

    def _listen(self, now):
        if "worker:mic" in self.words:
            self.queue.append({"ev": "error", "code": "mic", "msg": "the microphone failed"})
            self.queue.append({"ev": "idle", "reason": "mic", "rss_mb": 120, "hwm_mb": 125,
                               "lost_s": 0.0})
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
        lag = 0.2
        if "worker:behind" in self.words and self.ready_at is not None:
            # Between this engine's "slow" and "stop": the notice, no stop.
            lag = (self.lag_slow() + self.lag_hard()) / 2
        self.queue.append({"ev": "audio", "level": 5 if speaking else 1, "lag_s": lag})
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


def spawn(lang, model, listen, engine, environ=None, clock=time.monotonic,
          popen=subprocess.Popen, step=None, tuning=None):
    """The worker for this dictation language and speech engine: the real
    one, or FakeWorker under AIRKEYS_VOICE_TEST. tuning (or step alone): the
    trial settings (read_tuning)."""
    env = os.environ if environ is None else environ
    value = env.get(TEST_ENV)
    if value:
        return FakeWorker(lang, model, listen, engine, clock=clock,
                          words=value.replace(",", " ").split(), step=step, tuning=tuning)
    return WorkerClient(lang, model, listen, engine, popen=popen, clock=clock, environ=env,
                        step=step, tuning=tuning)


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
