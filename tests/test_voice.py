"""The app side of voice dictation (airkeys/voice.py): the memory guard on
synthetic /proc files, the worker client with a scripted process, the
pretend worker, and the typing batches. No microphone, model or libvosk."""

import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys import __version__, ipc, keymap, voice, voicemodels  # noqa: E402

HELLO = {"ev": "hello", "proto": 1, "version": __version__, "engine": "moonshine"}
KILL = getattr(signal, "SIGKILL", signal.SIGTERM)      # (what voice.py sends; Windows has no SIGKILL)


class Proc:
    """/proc files for the memory guard."""

    def __init__(self, test, avail, swaps=(), psi=None):
        self.dir = tempfile.mkdtemp()
        test.addCleanup(shutil.rmtree, self.dir, True)
        with open(os.path.join(self.dir, "meminfo"), "w") as f:
            f.write("MemTotal:         419000 kB\nMemFree:  10000 kB\n"
                    "MemAvailable:   %8d kB\nSwapTotal: 0 kB\n" % int(avail * 1024))
        with open(os.path.join(self.dir, "swaps"), "w") as f:
            f.write("Filename\t\t\t\tType\t\tSize\t\tUsed\t\tPriority\n")
            for name, size, used, prio in swaps:
                kind = "partition" if name.startswith("/dev/") else "file"
                f.write("%s %s %d %d %d\n" % (name, kind, size * 1024, used * 1024, prio))
        if psi is not None:
            os.mkdir(os.path.join(self.dir, "pressure"))
            with open(os.path.join(self.dir, "pressure", "memory"), "w") as f:
                f.write("some avg10=1.00 avg60=0.50 avg300=0.10 total=1234\n"
                        "full avg10=%.2f avg60=0.10 avg300=0.00 total=99\n" % psi)


ZRAM = ("/dev/zram0", 352, 40, 100)          # 312 MiB free
SD_SWAP = ("/var/swap", 4096, 10, -2)


class MemoryGuardTest(unittest.TestCase):
    def snap(self, avail, swaps=(ZRAM,), psi=0.0):
        return voice.snapshot(Proc(self, avail, swaps, psi).dir)

    def test_snapshot(self):
        snap = self.snap(96, (ZRAM, SD_SWAP), psi=3.5)
        self.assertAlmostEqual(snap["avail"], 96, places=1)
        self.assertAlmostEqual(snap["zram_free"], 312, places=1)
        self.assertAlmostEqual(snap["disk_used"], 10, places=1)
        self.assertTrue(snap["has_zram"])
        self.assertEqual(snap["psi_full"], 3.5)
        self.assertIsNone(self.snap(96, psi=None)["psi_full"])        # no PSI in the kernel
        self.assertIsNone(voice.snapshot(tempfile.gettempdir() + "/no-such-proc"))

    def test_verdicts_measured_on_the_device(self):
        # Vosk's models.
        es, en = (voicemodels.MODELS[lang]["need_mb"] for lang in ("es", "en"))
        # Desktop running: es works slowly, and a pause would help.
        self.assertEqual(voice.verdict(self.snap(96), es, True), ("tight", True))
        self.assertEqual(voice.verdict(self.snap(96), es, False), ("tight", False))
        # Desktop paused.
        self.assertEqual(voice.verdict(self.snap(142), es, True), ("ok", False))
        # SD-card swap only: no zram to lean on.
        self.assertEqual(voice.verdict(self.snap(96, (SD_SWAP,)), es, True)[0], "refuse")
        # English needs more: refused, and pausing brings it to tight.
        self.assertEqual(voice.verdict(self.snap(96), en, True), ("refuse", True))
        # Memory pressure rules out ok and tight.
        self.assertEqual(voice.verdict(self.snap(200, psi=12.0), es)[0], "refuse")
        # Nothing known: nothing refused.
        self.assertEqual(voice.verdict(None, es, True), ("ok", False))

    def test_verdicts_for_moonshine(self):
        # Each engine's model has its own need: Moonshine's are larger.
        es, en = (voicemodels.model(lang, engine="moonshine")["need_mb"] for lang in ("es", "en"))
        self.assertEqual((es, en), (140, 175))
        # 96 MB free with the desktop running: not without the pause, slowly with it.
        self.assertEqual(voice.verdict(self.snap(96), es, True), ("refuse", True))
        # The night's baseline (122-126) is enough, slowly (the pause helps);
        # with only the desktop paused (142), still slowly.
        self.assertEqual(voice.verdict(self.snap(124), es, True), ("tight", True))
        self.assertEqual(voice.verdict(self.snap(142), es, False), ("tight", False))
        # With the other apps paused too (154-157): fine.
        self.assertEqual(voice.verdict(self.snap(156), es, False), ("ok", False))
        self.assertEqual(voice.verdict(self.snap(156), en, False), ("tight", False))

    def test_verdict_back_counts_the_loaded_models_memory(self):
        # The desktop comes back under a loaded model: judged as verdict()
        # would have judged it before the load, next to the desktop. On the
        # device, 142 MB free paused; the model then holds about 120.
        mo_es = voicemodels.model("es", engine="moonshine")["need_mb"]
        vo_es = voicemodels.model("es", engine="vosk")["need_mb"]
        paused_loaded = self.snap(142 - 120)
        self.assertEqual(voice.verdict(paused_loaded, vo_es)[0], "refuse")     # (the old check)
        # = 96 MB with the desktop running: Moonshine refused, Vosk slowly.
        self.assertEqual(voice.verdict_back(paused_loaded, mo_es, 120),
                         voice.verdict(self.snap(96), mo_es)[0])
        self.assertEqual(voice.verdict_back(paused_loaded, mo_es, 120), "refuse")
        self.assertEqual(voice.verdict_back(paused_loaded, vo_es, 120), "tight")
        self.assertEqual(voice.verdict_back(self.snap(300), mo_es, 120), "ok")
        self.assertEqual(voice.verdict_back(None, mo_es, 0), "ok")

    def test_verdict_back_never_counts_the_desktop_twice(self):
        # Read once LightDM is back and holding its memory (back: what it
        # took back since the pause settled), only the rest is counted out.
        mo_es = voicemodels.model("es", engine="moonshine")["need_mb"]
        frees = voice.DESKTOP_FREES
        before = self.snap(60)                          # still paused: all of it to come
        after = self.snap(60 - frees)                   # it took all of it back already
        self.assertEqual(voice.verdict_back(before, mo_es, 120), "tight")
        self.assertEqual(voice.verdict_back(after, mo_es, 120, back=frees), "tight")
        self.assertEqual(voice.verdict_back(after, mo_es, 120), "refuse")   # (twice: wrong)
        half = self.snap(60 - 20)
        self.assertEqual(voice.verdict_back(half, mo_es, 120, back=20),
                         voice.verdict_back(before, mo_es, 120))
        # Never more than DESKTOP_FREES, never less than nothing.
        self.assertEqual(voice.verdict_back(after, mo_es, 120, back=500),
                         voice.verdict_back(after, mo_es, 120, back=frees))
        self.assertEqual(voice.verdict_back(before, mo_es, 120, back=-30),
                         voice.verdict_back(before, mo_es, 120))

    def test_the_worker_memory_is_tracked(self):
        # (What verdict_back counts back in: "ready", then each "idle".)
        t = voice._Tracker("es", "/m", lambda: 0.0, "moonshine")
        self.assertEqual(t.rss, 0.0)
        t.note({"ev": "ready", "rss_mb": 130, "backlog_s": 0})
        self.assertEqual(t.rss, 130.0)
        for bad in (True, -1, "120", None):
            t.note({"ev": "idle", "rss_mb": bad})
            self.assertEqual(t.rss, 130.0, bad)
        t.note({"ev": "idle", "rss_mb": 125.5})
        self.assertEqual(t.rss, 125.5)

    def test_must_stop(self):
        start = self.snap(150, (ZRAM, SD_SWAP))
        self.assertIsNone(voice.must_stop(start, self.snap(100, (ZRAM, SD_SWAP)), False))
        grown = ("/var/swap", 4096, 10 + voice.DISK_SWAP_GROWTH, -2)
        self.assertEqual(voice.must_stop(start, self.snap(100, (ZRAM, grown))), "swap_disk")
        self.assertEqual(voice.must_stop(start, self.snap(100, (ZRAM, SD_SWAP), psi=25)),
                         "pressure")
        self.assertEqual(voice.must_stop(start, self.snap(20, (ZRAM, SD_SWAP))), "low_memory")
        self.assertEqual(voice.must_stop(start, self.snap(100, (ZRAM, SD_SWAP)), True), "lag")
        self.assertIsNone(voice.must_stop(None, None, False))

    def test_test_readings(self):
        env = {voice.TEST_ENV: "model:es mem:tight"}
        self.assertEqual(voice.verdict(voice.guard_snapshot(env), 125)[0], "tight")
        # Tight for both Spanish models and Vosk's English one.
        for engine, lang in (("moonshine", "es"), ("vosk", "es"), ("vosk", "en")):
            need = voicemodels.model(lang, engine=engine)["need_mb"]
            self.assertEqual(voice.verdict(voice.guard_snapshot(env), need)[0], "tight",
                             (engine, lang))
        env = {voice.TEST_ENV: "mem:refuse"}
        self.assertEqual(voice.verdict(voice.guard_snapshot(env), 125)[0], "refuse")
        self.assertEqual(voice.verdict(voice.guard_snapshot({voice.TEST_ENV: "x"}), 150)[0], "ok")


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Pipe:
    """One of the worker's pipes, as far as WorkerClient uses it."""

    def __init__(self, fd):
        self.fd, self.data, self.eof, self.closed = fd, [], False, False
        self.written = b""

    def fileno(self):
        return self.fd

    def write(self, data):
        if self.closed:
            raise BrokenPipeError()
        self.written += data

    def flush(self):
        pass

    def close(self):
        self.closed = True


class ScriptedProc:
    """subprocess.Popen as the client uses it: the test feeds its output
    and decides when it exits."""

    def __init__(self, argv, **kw):
        self.argv, self.kw = argv, kw
        self.stdin, self.stdout, self.stderr = Pipe(0), Pipe(1), Pipe(2)
        self.returncode = None
        self.signals = []
        self.pid = 4242

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def send_signal(self, sig):
        """SIGKILL ends it (SIGTERM is up to the test: a busy worker may
        not react to it at once)."""
        self.signals.append(sig)
        if sig == KILL and self.returncode is None:
            self.exit(-9)

    def exit(self, code):
        self.returncode = code
        self.stdout.eof = self.stderr.eof = True

    def out(self, *events, raw=b""):
        self.stdout.data.append(raw + b"".join(json.dumps(e).encode() + b"\n" for e in events))

    def commands(self):
        return [json.loads(line) for line in self.stdin.written.splitlines()]


def read_from(procs):
    def read(fd):
        proc = procs[-1]
        pipe = {1: proc.stdout, 2: proc.stderr}[fd]
        if pipe.data:
            return pipe.data.pop(0)
        return b"" if pipe.eof else None
    return read


MODEL_DIRS = {"moonshine": "/models/moonshine-tiny-streaming-es-26_08_24",
              "vosk": "/models/vosk-model-small-es-0.42"}


class WorkerClientTest(unittest.TestCase):
    def client(self, listen=True, engine="moonshine"):
        self.procs = []
        self.clock = FakeClock()

        def popen(argv, **kw):
            proc = ScriptedProc(argv, **kw)
            self.procs.append(proc)
            return proc
        env = {"HOME": "/home/pi", "XDG_RUNTIME_DIR": "/run/user/1000", "SECRET": "x",
               "LD_PRELOAD": "/tmp/evil.so"}
        c = voice.WorkerClient("es", MODEL_DIRS[engine], listen, engine, popen=popen,
                               clock=self.clock, read=read_from(self.procs), environ=env)
        self.proc = self.procs[-1]
        return c

    def test_argv_and_environment(self):
        c = self.client()
        self.assertEqual(self.proc.argv, [
            voice.WORKER, "--model", os.path.abspath(MODEL_DIRS["moonshine"]),
            "--lib", "/usr/lib/airkeys-zero/moonshine/libmoonshine.so", "--listen",
            "--idle", "300", "--proto", "1", "--engine", "moonshine"])
        self.assertEqual(self.proc.kw["env"], {"PATH": "/usr/bin:/bin", "HOME": "/home/pi",
                                               "XDG_RUNTIME_DIR": "/run/user/1000"})
        self.assertTrue(self.proc.kw["close_fds"])
        self.assertNotIn("start_new_session", self.proc.kw)     # stays in the app's group
        self.assertTrue(c.session)
        self.assertEqual(c.engine, "moonshine")
        c = self.client(listen=False, engine="vosk")
        self.assertEqual(self.proc.argv, [
            voice.WORKER, "--model", os.path.abspath(MODEL_DIRS["vosk"]),
            "--lib", "/usr/lib/airkeys-zero/libvosk.so",
            "--idle", "300", "--proto", "1", "--engine", "vosk"])
        self.assertFalse(c.session)

    def test_each_engine_gets_its_own_library(self):
        # The same paths the worker would pick itself and the package
        # installs (voice_worker is not imported by the app).
        from airkeys import voice_worker
        self.assertEqual(voice.LIBS, voice_worker.LIBS)
        self.assertEqual(set(voice.LIBS), set(voicemodels.ENGINES))
        for engine in voicemodels.ENGINES:
            argv = voice.worker_argv("/m", False, engine)
            self.assertEqual(argv[argv.index("--lib") + 1], voice.LIBS[engine])
            self.assertEqual(argv[argv.index("--engine") + 1], engine)

    def test_an_unknown_engine_runs_nothing(self):
        for engine in ("whisper", "", None, "vosk "):
            procs = []
            with self.assertRaises(ValueError):
                voice.WorkerClient("es", "/m", True, engine, popen=procs.append)
            self.assertEqual(procs, [])
            with self.assertRaises(ValueError):
                voice.FakeWorker("es", "/m", True, engine)

    def test_a_worker_of_another_engine_is_refused(self):
        # D8: the hello must name the engine asked for; else it is treated
        # as a worker from another version (the app says: restart AirKeys).
        for engine, other in (("moonshine", "vosk"), ("vosk", "moonshine"), ("vosk", None)):
            c = self.client(engine=engine)
            self.proc.out(dict(HELLO, engine=other), {"ev": "listening", "recorder": "x"})
            with mock.patch.object(voice, "log") as log:
                events = c.poll()
            self.assertEqual(events[0], {"ev": "error", "code": "version",
                                         "msg": "the worker runs another engine"}, engine)
            self.assertIn(KILL, self.proc.signals)
            self.assertIsNone(c.hello)
            self.assertTrue(log.called)
        c = self.client(engine="vosk")
        self.proc.out(dict(HELLO, engine="vosk"))
        self.assertEqual([e["ev"] for e in c.poll()], ["hello"])

    def test_events_and_state(self):
        c = self.client()
        self.proc.out(HELLO, {"ev": "listening", "recorder": "pw-record"},
                      {"ev": "loading", "mem_available_mb": 140})
        events = c.poll()
        self.assertEqual([e["ev"] for e in events], ["hello", "listening", "loading"])
        self.assertTrue(c.mic)
        self.assertFalse(c.loaded)
        self.proc.out({"ev": "audio", "level": 4, "lag_s": 9.0})
        c.poll()
        self.assertEqual((c.level, c.lag), (4, 0.0))       # (no lag before ready)
        self.proc.out({"ev": "ready", "load_s": 6, "rss_mb": 120, "hwm_mb": 125,
                       "backlog_s": 2, "lost_s": 0})
        # A line cut in two reads.
        line = json.dumps({"ev": "audio", "level": 6, "lag_s": 0.5}).encode() + b"\n"
        self.proc.stdout.data += [line[:7], line[7:]]
        c.poll()
        c.poll()
        self.assertTrue(c.loaded)
        self.assertEqual((c.level, c.lag), (6, 0.5))
        self.assertTrue(c.stop())
        self.proc.out({"ev": "mic_closed"}, {"ev": "final", "text": "hola"},
                      {"ev": "idle", "reason": "stop", "rss_mb": 121, "lost_s": 0})
        c.poll()
        self.assertEqual((c.mic, c.session), (False, False))
        self.assertTrue(c.listen())
        self.assertEqual([cmd["cmd"] for cmd in self.proc.commands()], ["stop", "listen"])
        self.assertTrue(c.session)

    def test_hello_from_another_version(self):
        c = self.client()
        self.proc.out(dict(HELLO, version="0.0.1"), {"ev": "listening", "recorder": "x"})
        events = c.poll()
        self.assertEqual(events[0], {"ev": "error", "code": "version",
                                     "msg": "the worker is from another version"})
        self.assertIn(KILL, self.proc.signals)
        self.assertEqual(events[-1], {"ev": "exit", "code": self.proc.returncode})
        self.assertTrue(c.gone)

    def test_garbage_and_long_lines(self):
        for raw in (b"not json\n", b"[1, 2]\n", b'{"no": "ev"}\n', b"x" * (voice.MAX_EVENT + 10)):
            c = self.client()
            self.proc.out(HELLO, raw=b"")
            self.proc.stdout.data.append(raw)
            events = c.poll()
            self.assertEqual(events[1]["code"], "protocol", raw[:20])
            self.assertTrue(c.quitting)

    def test_the_line_itself_is_never_logged(self):
        c = self.client()
        err = []
        orig = voice.log
        voice.log = lambda *a: err.append(" ".join(map(str, a)))
        try:
            self.proc.out(HELLO)
            self.proc.stdout.data.append(b'{"ev": "final", "text": "zarzaparrilla"\n')
            c.poll()
        finally:
            voice.log = orig
        self.assertTrue(err)
        self.assertNotIn("zarzaparrilla", " ".join(err))

    def test_microphone_must_close_in_time(self):
        # Vosk: STOP_DEADLINE. Moonshine reads the command only after its
        # pass, up to CATCHUP_MAX_S of audio while behind: 1 s more.
        for engine, extra in (("vosk", 0.0), ("moonshine", 1.0)):
            c = self.client(engine=engine)
            self.assertEqual(c.pass_extra, extra, engine)
            self.proc.out(dict(HELLO, engine=engine), {"ev": "listening", "recorder": "pw-record"})
            c.poll()
            c.cancel()
            self.clock.now += voice.STOP_DEADLINE + extra
            c.poll()
            self.assertEqual(self.proc.signals, [], engine)
            self.clock.now += 0.1
            events = c.poll()
            self.assertEqual(self.proc.signals, [KILL], engine)    # killed: the mic stayed open
            events += c.poll()
            self.assertEqual(events[-1]["ev"], "exit")
            self.assertFalse(c.mic)
        # mic_closed in time: nothing happens.
        c = self.client()
        self.proc.out(HELLO, {"ev": "listening", "recorder": "pw-record"})
        c.poll()
        c.stop()
        self.proc.out({"ev": "mic_closed"})
        c.poll()
        self.clock.now += 10
        c.poll()
        self.assertEqual(self.proc.signals, [])

    def test_a_microphone_that_does_not_close_is_reported(self):
        # The dictation it ends must say why (the app shows e_v_engine).
        c = self.client()
        self.proc.out(HELLO, {"ev": "listening", "recorder": "pw-record"})
        c.poll()
        c.stop()
        self.clock.now += voice.STOP_DEADLINE + c.pass_extra + 0.1
        events = c.poll()
        self.assertEqual(events, [{"ev": "error", "code": "engine",
                                   "msg": "the microphone did not close in time"}])
        self.assertEqual((c.error, self.proc.signals), ("engine", [KILL]))
        self.assertEqual([e["ev"] for e in c.poll()], ["exit"])
        self.clock.now += 10
        self.assertEqual(c.poll(), [])                     # said once

    def slow_worker(self, pass_s, engine="moonshine"):
        """A loaded worker listening whose passes took up to pass_s (no
        event goes out during one): audio events every 0.5 s, then one
        after pass_s."""
        c = self.client(engine=engine)
        self.proc.out(dict(HELLO, engine=engine), {"ev": "listening", "recorder": "pw-record"},
                      {"ev": "ready", "load_s": 5, "rss_mb": 120, "hwm_mb": 125,
                       "backlog_s": 0, "lost_s": 0})
        c.poll()
        for gap in (0.5, 0.5, pass_s, 0.5):
            self.clock.now += gap
            self.proc.out({"ev": "audio", "level": 3, "lag_s": 20.0})
            c.poll()
        return c

    def test_a_slow_worker_gets_longer_for_its_stop(self):
        # Behind (here a 4 s pass, the device short of CPU or memory), the
        # worker reads "stop" only after its pass: killed at STOP_DEADLINE,
        # all it still held would be lost. A stop waits as long as the
        # longest pass seen beyond the longest normal one (Moonshine's
        # catch-up pass, already in its deadline: 4 - 2 s), and says so.
        c = self.slow_worker(4.0)
        self.assertEqual((c.slowest, c.pass_max, c.stop_margin()), (4.0, 2.0, 2.0))
        with mock.patch.object(voice, "log") as log:
            c.stop()
        self.assertIn("worker slow (passes up to 4.0 s): 5.0 s for its stop", str(log.mock_calls))
        self.clock.now += voice.STOP_DEADLINE + 0.1
        self.assertEqual(c.poll(), [])
        self.assertEqual(self.proc.signals, [])
        self.clock.now += 3.0 - 0.2
        self.assertEqual(c.poll(), [])
        self.proc.out({"ev": "mic_closed"}, {"ev": "final", "text": "hola"},
                      {"ev": "idle", "reason": "stop", "rss_mb": 120, "lost_s": 0})
        self.assertEqual([e["ev"] for e in c.poll()], ["mic_closed", "final", "idle"])
        self.assertEqual(self.proc.signals, [])
        # One stuck for good is still killed, later.
        c = self.slow_worker(4.0)
        with mock.patch.object(voice, "log"):
            c.stop()
            self.clock.now += voice.STOP_DEADLINE + 3.0 + 0.1
            events = c.poll()
        self.assertEqual(events[0]["msg"], "the microphone did not close in time")
        self.assertEqual(self.proc.signals, [KILL])

    def test_the_margin_is_bounded_and_only_for_a_stop(self):
        c = self.slow_worker(60.0)
        self.assertEqual(c.stop_margin(), voice.STOP_SLOW_MAX)
        with mock.patch.object(voice, "log"):
            c.stop()
            self.clock.now += voice.STOP_DEADLINE + c.pass_extra + voice.STOP_SLOW_MAX - 0.1
            c.poll()
            self.assertEqual(self.proc.signals, [])
            self.clock.now += 0.2
            c.poll()
        self.assertEqual(self.proc.signals, [KILL])
        # A cancel (Esc, the PC gone) keeps STOP_DEADLINE (and the longest
        # normal pass): nothing of it is typed, and the microphone must
        # close at once.
        c = self.slow_worker(4.0)
        c.cancel()
        self.clock.now += voice.STOP_DEADLINE + c.pass_extra + 0.1
        with mock.patch.object(voice, "log"):
            c.poll()
        self.assertEqual(self.proc.signals, [KILL])
        # ... also a cancel after a stop: from the cancel on.
        c = self.slow_worker(4.0)
        with mock.patch.object(voice, "log"):
            c.stop()
            self.clock.now += 1.0
            c.cancel()
            self.clock.now += voice.STOP_DEADLINE + c.pass_extra - 0.1
            c.poll()
            self.assertEqual(self.proc.signals, [])
            self.clock.now += 0.2
            c.poll()
        self.assertEqual(self.proc.signals, [KILL])

    def test_a_worker_that_keeps_up_has_no_margin(self):
        # Events every 0.5 s (Vosk), a Moonshine pass of about its step or
        # of a catch-up pass (CATCHUP_MAX_S): STOP_DEADLINE and the longest
        # normal pass's extra (1 s for Moonshine), nothing more, nothing logged.
        for engine, pass_s in (("vosk", 0.5), ("moonshine", 1.0), ("moonshine", 2.0)):
            c = self.slow_worker(pass_s, engine)
            self.assertEqual(c.stop_margin(), 0.0, engine)
            with mock.patch.object(voice, "log") as log:
                c.stop()
            self.assertEqual(log.mock_calls, [], engine)
            self.clock.now += voice.STOP_DEADLINE + c.pass_extra - 0.1
            c.poll()
            self.assertEqual(self.proc.signals, [], engine)
            self.clock.now += 0.2
            with mock.patch.object(voice, "log"):
                c.poll()
            self.assertEqual(self.proc.signals, [KILL], engine)
        # Silences before the model is ready (the load) or with the
        # microphone closed are no passes.
        c = self.client()
        self.proc.out(HELLO, {"ev": "listening", "recorder": "pw-record"})
        c.poll()
        self.clock.now += 6
        self.proc.out({"ev": "ready", "load_s": 6, "rss_mb": 120, "hwm_mb": 125,
                       "backlog_s": 6, "lost_s": 0})
        c.poll()
        self.proc.out({"ev": "mic_closed"},
                      {"ev": "idle", "reason": "stop", "rss_mb": 120, "lost_s": 0})
        c.poll()
        self.clock.now += 60
        self.proc.out({"ev": "listening", "recorder": "pw-record"})
        c.poll()
        self.assertEqual(c.slowest, 0.0)

    def test_quit_then_sigterm_then_sigkill(self):
        c = self.client()
        self.proc.out(HELLO)
        c.poll()
        c.quit()
        self.assertEqual(self.proc.commands(), [{"cmd": "quit"}])
        self.assertFalse(c.send("listen"))                 # nothing after quit
        self.clock.now += voice.QUIT_WAIT + 0.1
        events = c.poll()
        self.assertEqual(self.proc.signals, [signal.SIGTERM])
        self.clock.now += voice.KILL_WAIT + 0.1
        events += c.poll()
        events += c.poll()          # (killed after this poll's reads: its end comes next)
        self.assertEqual(self.proc.signals[-1], KILL)
        self.assertEqual(events[-1]["ev"], "exit")

    def test_exits_on_its_own(self):
        c = self.client()
        self.proc.out(HELLO, {"ev": "unloaded", "reason": "idle"})
        self.proc.stderr.data.append(b"LOG (VoskAPI:...) some Kaldi line\n")
        self.proc.exit(0)
        events = c.poll()
        self.assertEqual([e["ev"] for e in events], ["hello", "unloaded", "exit"])
        self.assertEqual(events[-1]["code"], 0)
        self.assertIn("Kaldi", c.err_tail())
        self.assertEqual(c.poll(), [])                    # the exit is said once

    def test_why_it_could_not_start(self):
        # Seen on Gh0st OS: the reason was only in the worker's error event
        # (nothing on stderr), and the log's "the worker exited (3): " ended there.
        c = self.client()
        self.proc.out(HELLO, {"ev": "loading", "mem_available_mb": 190},
                      {"ev": "error", "code": "engine", "msg": "libvosk belongs to another user"})
        self.proc.exit(voice.EXIT_ENGINE)
        self.assertEqual([e["ev"] for e in c.poll()], ["hello", "loading", "error", "exit"])
        self.assertEqual((c.error, c.why, c.loaded), ("engine", "libvosk belongs to another user", False))
        self.assertEqual(c.err_tail(), "libvosk belongs to another user")

    def test_the_reason_and_the_librarys_own_lines(self):
        c = self.client()
        self.proc.out(HELLO, {"ev": "error", "code": "engine", "msg": "the speech model could not be loaded"})
        self.proc.stderr.data.append(b"one\ntwo\nthree\nfour\nERROR (VoskAPI:...) no graph\n")
        c.poll()
        self.assertEqual(c.err_tail(), "the speech model could not be loaded | two | three | four | "
                                       "ERROR (VoskAPI:...) no graph")
        # A reason that is not a text is none.
        self.proc.out({"ev": "error", "code": "engine", "msg": ["x"]}, {"ev": "error", "code": "engine"})
        c.poll()
        self.assertEqual(c.why, "")

    def test_a_reason_ends_with_its_dictation(self):
        # The microphone failed once; killed for memory during the next
        # dictation, the worker says nothing, and the log must not either.
        c = self.client()
        self.proc.out(HELLO, {"ev": "error", "code": "mic", "msg": "the microphone stopped"},
                      {"ev": "idle", "reason": "mic"})
        c.poll()
        self.assertEqual(c.err_tail(), "the microphone stopped")
        c.listen()
        self.proc.out({"ev": "listening", "recorder": "pw-record"})
        self.proc.exit(-9)
        self.assertEqual(c.poll()[-1], {"ev": "exit", "code": -9})
        self.assertEqual(c.err_tail(), "")

    def test_close_on_app_exit(self):
        c = self.client()
        self.proc.out(HELLO)
        c.poll()
        slept = []

        def sleep(s):
            slept.append(s)
            if sum(slept) > 0.2:
                self.proc.returncode = -15

        c.close(wait=0.5, sleep=sleep)
        self.assertTrue(self.proc.stdin.closed)            # end of input first
        self.assertEqual(self.proc.signals[0], signal.SIGTERM)
        self.assertTrue(c.gone)


class FakeWorkerTest(unittest.TestCase):
    def run_until(self, w, clock, seconds, step=0.25):
        events = []
        end = clock.now + seconds
        while clock.now < end:
            clock.now += step
            events += w.poll()
        return events

    def test_a_pretend_dictation(self):
        clock = FakeClock()
        w = voice.spawn("es", "/m", True, "moonshine", environ={voice.TEST_ENV: "model:es"},
                        clock=clock)
        self.assertIsInstance(w, voice.FakeWorker)
        events = self.run_until(w, clock, 12)
        kinds = [e["ev"] for e in events]
        self.assertEqual(kinds[:3], ["hello", "listening", "loading"])
        self.assertEqual(events[0]["engine"], "moonshine")
        self.assertIn("ready", kinds)
        finals = [e["text"] for e in events if e["ev"] == "final"]
        self.assertEqual(finals[0], voice.FakeWorker.PHRASES["es"][0])
        self.assertTrue(w.mic and w.loaded and w.session)
        w.stop()
        events = w.poll()
        self.assertEqual(events[0]["ev"], "mic_closed")
        self.assertEqual(events[-1]["ev"], "idle")
        self.assertFalse(w.session)
        w.quit()
        self.assertEqual([e["ev"] for e in w.poll()], ["unloaded", "exit"])
        self.assertTrue(w.gone)

    def test_the_engine_asked_for(self):
        clock = FakeClock()
        for engine in voicemodels.ENGINES:
            w = voice.spawn("en", "/m", False, engine, environ={voice.TEST_ENV: "x"},
                            clock=clock)
            self.assertEqual((w.engine, w.poll()[0]["engine"]), (engine, engine))

    def test_behind(self):
        # "worker:behind": the slow notice for screenshots, never a stop.
        for engine in voicemodels.ENGINES:
            clock = FakeClock()
            w = voice.FakeWorker("es", "/m", True, engine, clock=clock, words=["worker:behind"])
            self.run_until(w, clock, 6)
            self.assertTrue(w.loaded)
            self.assertGreater(w.lag, voice.LAG_SLOW[engine], engine)
            self.assertEqual(w.behind(clock.now), "slow", engine)
            w = voice.FakeWorker("es", "/m", True, engine, clock=clock)
            self.run_until(w, clock, 6)
            self.assertIsNone(w.behind(clock.now), engine)

    def test_failures(self):
        clock = FakeClock()
        w = voice.FakeWorker("es", "/m", True, "moonshine", clock=clock, words=["worker:mic"])
        kinds = [e["ev"] for e in w.poll()]
        self.assertEqual(kinds[:3], ["hello", "error", "idle"])
        w = voice.FakeWorker("en", "/m", True, "vosk", clock=clock, words=["worker:engine"])
        events = self.run_until(w, clock, 3)
        self.assertEqual(events[-1], {"ev": "exit", "code": voice.EXIT_ENGINE})
        self.assertEqual(w.err_tail(), "the speech engine failed")
        w = voice.FakeWorker("en", "/m", True, "moonshine", clock=clock, words=["worker:old"])
        self.assertEqual([e.get("code") for e in w.poll()], ["version", voice.EXIT_VERSION])

    def test_unloads_after_idle(self):
        clock = FakeClock()
        w = voice.FakeWorker("es", "/m", False, "vosk", clock=clock)
        w.poll()
        clock.now += voice.IDLE_S
        self.assertEqual([e["ev"] for e in w.poll()][-2:], ["unloaded", "exit"])


class CatchUpTest(unittest.TestCase):
    """The audio recorded while the model loaded is not lag while the
    recognizer works through it, by each engine's rules
    (voice._Tracker.behind); the app's tests drive whole dictations."""

    def tracker(self, engine="moonshine"):
        self.clock = FakeClock()
        return voice._Tracker("es", "/m", self.clock, engine)

    def audio(self, t, lag):
        t.note({"ev": "audio", "level": 2, "lag_s": lag})

    def test_the_rules_are_per_engine_and_named(self):
        for table in (voice.LAG_SLOW, voice.CATCHUP_RATE, voice.LAG_JITTER):
            self.assertEqual(set(table), set(voicemodels.ENGINES))
        self.assertFalse(hasattr(voice, "LAG_STOP"))           # only LAG_HARD stops
        for engine in voicemodels.ENGINES:
            # A cold start up to a real-time factor of 0.9 clears at least
            # 1 - 0.9 s of backlog per s; one that does not fall is above
            # the line within 12.5 s.
            self.assertLess(voice.CATCHUP_RATE[engine], 1 - 0.9)
            self.assertLessEqual(voice.LAG_JITTER[engine] / voice.CATCHUP_RATE[engine], 12.5)
            self.assertLess(voice.LAG_SLOW[engine], voice.LAG_HARD)
        # Moonshine's 1 s passes are normal lag: its slow line is higher.
        self.assertEqual(voice.LAG_SLOW, {"moonshine": 2.5, "vosk": 1.5})
        self.assertEqual(voice.LAG_HARD, 24.0)

    def test_the_hard_limit_is_under_the_workers_buffer(self):
        # The worker drops audio past MAX_BACKLOG bytes (voice_worker is
        # not imported by the app: the same number, by hand). The app sees
        # the lag late: an audio event every AUDIO_EVERY s, none during a
        # Moonshine pass (up to the longest one: the step, or CATCHUP_MAX_S
        # while catching up), a check every VOICE_WATCH s (app.py's: 2 s),
        # the lag growing 1 s per s meanwhile. Even then, at each trial
        # pass, the stop comes before the buffer is full.
        from airkeys import voice_worker
        buffer_s = voice_worker.MAX_BACKLOG / voice_worker.BYTES_PER_S
        self.assertAlmostEqual(voice.WORKER_BUFFER_S, buffer_s)
        self.assertAlmostEqual(buffer_s, 32.768)
        for step in (1.0, 1.5, 2.0, 2.5, 3.0):
            t = voice._Tracker("es", "/m", FakeClock(), "moonshine", step)
            self.assertEqual(t.pass_max, max(step, voice_worker.CATCHUP_MAX_S))
            late = voice_worker.AUDIO_EVERY + 2.0 + t.pass_max
            self.assertAlmostEqual(t.lag_hard(), voice.LAG_HARD + step - 1.0)
            self.assertLess(t.lag_hard() + late, buffer_s, step)
        self.assertEqual(voice._Tracker("es", "/m", FakeClock(), "vosk", 3.0).lag_hard(),
                         voice.LAG_HARD)

    def test_the_load_backlog_is_allowed_for(self):
        for engine in voicemodels.ENGINES:
            t = self.tracker(engine)
            # (Moonshine's spread grows with its longest pass: CATCHUP_MAX_S.)
            rate, jitter = voice.CATCHUP_RATE[engine], t.lag_jitter()
            self.assertEqual(jitter, {"moonshine": 2.0, "vosk": 1.0}[engine])
            self.assertEqual(t.live_lag(self.clock.now), 0.0)          # nothing loaded
            t.note({"ev": "listening", "recorder": "pw-record"})
            t.sessions = 1
            self.assertIsNone(t.behind(self.clock.now))
            t.note({"ev": "ready", "load_s": 8, "backlog_s": 8.0, "lost_s": 0})
            self.assertTrue(t.catching_up)
            self.audio(t, 8.0)
            self.assertEqual((t.lag, t.live_lag(self.clock.now)), (8.0, 0.0))
            self.assertIsNone(t.behind(self.clock.now))
            self.clock.now += 4
            self.assertAlmostEqual(t.allowance(self.clock.now), 8.0 - 4 * rate)
            self.assertAlmostEqual(t.live_lag(self.clock.now), 4 * rate)
            self.audio(t, 8.0 - 4 * rate + jitter)        # above the line, by its spread
            self.assertIsNone(t.behind(self.clock.now), engine)
            self.audio(t, 8.0 - 4 * rate + jitter + 0.01)     # more: it does not fall
            self.assertEqual(t.behind(self.clock.now), "slow", engine)     # said, no stop
            self.audio(t, 5.0)                                # it is catching up
            self.assertEqual(t.live_lag(self.clock.now), 0.0)
            self.assertTrue(t.catching_up)
            self.audio(t, t.caught_up_lag())                  # caught up
            self.assertFalse(t.catching_up)
            self.assertEqual(t.allowance(self.clock.now), 0.0)
            self.audio(t, voice.LAG_SLOW[engine] + 0.1)       # from now on, the usual rules
            self.assertEqual(t.behind(self.clock.now), "slow", engine)
            # Once the microphone is closed only decoding is left: no lag.
            t.note({"ev": "mic_closed"})
            self.assertEqual((t.lag, t.live_lag(self.clock.now)), (0.0, 0.0))
            self.assertIsNone(t.behind(self.clock.now))

    def test_the_line_ends(self):
        # A backlog that is never quite caught up: once the line is at 0 the
        # usual rules apply.
        t = self.tracker("vosk")
        t.sessions = 1
        t.note({"ev": "ready", "backlog_s": 4.0})
        self.clock.now += 4.0 / voice.CATCHUP_RATE["vosk"]
        self.audio(t, 2.0)
        self.assertTrue(t.catching_up)
        self.assertEqual(t.allowance(self.clock.now), 0.0)
        self.assertEqual(t.behind(self.clock.now), "slow")

    def test_the_backlog_is_the_first_dictations_only(self):
        for event in ({"ev": "mic_closed"}, {"ev": "idle", "reason": "stop"}):
            t = self.tracker()
            t.sessions = 1
            t.note({"ev": "ready", "backlog_s": 8.0})
            t.note(event)
            t.sessions = 1                                    # the next dictation
            self.audio(t, 5.0)
            self.assertFalse(t.catching_up, event)
            self.assertEqual(t.behind(self.clock.now), "slow", event)

    def test_without_a_backlog_all_lag_counts(self):
        for backlog in (0, True, "8", None, -3):
            t = self.tracker()
            t.sessions = 1
            t.note({"ev": "ready", "backlog_s": backlog})
            self.assertFalse(t.catching_up, backlog)
            self.audio(t, 4.0)
            self.assertEqual(t.live_lag(self.clock.now), 4.0, backlog)
            self.assertEqual(t.behind(self.clock.now), "slow", backlog)

    def test_only_while_dictating(self):
        t = self.tracker()
        t.note({"ev": "ready", "backlog_s": 0})
        self.audio(t, 30.0)
        self.assertIsNone(t.behind(self.clock.now))           # no session
        t.sessions = 1
        self.assertEqual(t.behind(self.clock.now), "stop")

    def test_only_the_hard_limit_stops(self):
        # Behind is said, never stopped, up to LAG_HARD; from there it is
        # stopped, also while the load's backlog is still being decoded
        # (the worker's buffer holds that too).
        for engine in voicemodels.ENGINES:
            t = self.tracker(engine)
            t.sessions = 1
            t.note({"ev": "ready", "backlog_s": 0})
            for lag, want in ((voice.LAG_SLOW[engine] - 0.1, None),
                              (voice.LAG_SLOW[engine] + 0.1, "slow"), (10.0, "slow"),
                              (voice.LAG_HARD - 0.01, "slow"), (voice.LAG_HARD, "stop"),
                              (31.0, "stop")):
                self.audio(t, lag)
                self.assertEqual(t.behind(self.clock.now), want, (engine, lag))
            t = self.tracker(engine)
            t.sessions = 1
            t.note({"ev": "ready", "backlog_s": 20.0})
            self.audio(t, 20.0)
            self.assertIsNone(t.behind(self.clock.now), engine)       # a backlog, falling
            self.audio(t, voice.LAG_HARD)
            self.assertEqual(t.behind(self.clock.now), "stop", engine)


class TrialStepTest(unittest.TestCase):
    """voice-tuning.json: a longer Moonshine pass, for trials on the device."""

    def path(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        return os.path.join(d, "voice-tuning.json")

    def write(self, data):
        path = self.path()
        with open(path, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode("utf-8"))
        return path

    def popen(self, procs):
        def popen(argv, **kw):
            procs.append(argv)
            return ScriptedProc(argv, **kw)
        return popen

    def test_the_same_numbers_as_the_worker(self):
        from airkeys import voice_worker
        self.assertEqual(voice.STEP_DEFAULT, voice_worker.MOONSHINE_STEP_S)
        self.assertEqual(voice.STEP_RANGE, voice_worker.STEP_RANGE)
        self.assertEqual(voice.CATCHUP_MAX_S, voice_worker.CATCHUP_MAX_S)
        self.assertTrue(voice.STEP_RANGE[0] <= voice.CATCHUP_MAX_S <= voice.STEP_RANGE[1])
        self.assertEqual(voice.VAD_CHOICES, voice_worker.VAD_MAX_CHOICES)
        self.assertEqual(voice.SCHED_CHOICES, voice_worker.SCHED_POLICIES)

    def test_read_step(self):
        step = lambda path: voice.read_tuning(path)[0].step     # noqa: E731
        self.assertEqual(step(self.path()), 1.0)                  # no file
        for text, want in [('{"moonshine_step_s": 2}', 2.0),
                           ('{"moonshine_step_s": 1.5}', 1.5),
                           ('{"moonshine_step_s": 2.04}', 2.0),
                           ('{"moonshine_step_s": 3}', 3.0),
                           ('{"moonshine_step_s": 1}', 1.0),
                           ('{"moonshine_step_s": 0.5}', 1.0),           # shorter: never
                           ('{"moonshine_step_s": 3.5}', 1.0),
                           ('{"moonshine_step_s": -2}', 1.0),
                           ('{"moonshine_step_s": "2"}', 1.0),
                           ('{"moonshine_step_s": true}', 1.0),
                           ('{"moonshine_step_s": null}', 1.0),
                           ('{"moonshine_step_s": NaN}', 1.0),
                           ('{"moonshine_step_s": Infinity}', 1.0),
                           ('{"moonshine_step_s": 1e400}', 1.0),
                           ('{"other": 2}', 1.0),
                           ('[2]', 1.0), ('2', 1.0), ('', 1.0), ('{', 1.0),
                           ('[' * 100000, 1.0)]:
            self.assertEqual(step(self.write(text)), want, text[:40])
        self.assertEqual(step(self.write(b'{"moonshine_step_s": 2, "x": "\xff"}')), 1.0)
        folder = self.path()
        os.mkdir(folder)
        self.assertEqual(step(folder), 1.0)

    def test_only_moonshine_gets_another_pass(self):
        base = voice.worker_argv("/m", True, "moonshine")
        self.assertNotIn("--step", base)
        self.assertEqual(voice.worker_argv("/m", True, "moonshine", step=1.0), base)
        self.assertEqual(voice.worker_argv("/m", True, "moonshine", step=2.0),
                         base + ["--step", "2.0"])
        self.assertEqual(voice.worker_argv("/m", True, "vosk", step=2.0),
                         voice.worker_argv("/m", True, "vosk"))

    def test_the_client_starts_the_worker_with_it(self):
        for engine, step, tail, kept in (("moonshine", 2.5, ["--step", "2.5"], 2.5),
                                         ("vosk", 2.5, ["--engine", "vosk"], 1.0),
                                         ("moonshine", 1.0, ["--engine", "moonshine"], 1.0)):
            procs = []
            c = voice.WorkerClient("es", "/m", True, engine, popen=self.popen(procs),
                                   read=lambda fd: None, environ={}, step=step)
            self.assertEqual(procs[-1][-2:], tail, engine)
            self.assertEqual(c.step, kept, engine)

    def test_the_lag_rules_move_with_the_pass(self):
        clock = FakeClock()
        t = voice._Tracker("es", "/m", clock, "moonshine", 2.0)
        self.assertEqual((t.lag_slow(), t.lag_hard(), t.lag_jitter()), (3.5, 25.0, 2.0))
        self.assertEqual(t.caught_up_lag(), 2.5)            # the line moves with them
        # The default step: the slow line, the hard stop and the caught-up
        # line are the step's (a catch-up pass only moves audio from the
        # worker's buffer into the pass: the lag counts both); the spread
        # and the stop deadline are its longest pass's, CATCHUP_MAX_S.
        d = voice._Tracker("es", "/m", clock, "moonshine")
        self.assertEqual((d.lag_slow(), d.lag_hard(), d.lag_jitter(), d.caught_up_lag()),
                         (2.5, 24.0, 2.0, 1.5))
        self.assertEqual((d.extra, d.pass_max, d.pass_extra), (0.0, 2.0, 1.0))
        three = voice._Tracker("es", "/m", clock, "moonshine", 3.0)   # longer than a catch-up
        self.assertEqual((three.pass_max, three.lag_jitter(), three.lag_hard()), (3.0, 3.0, 26.0))
        v = voice._Tracker("es", "/m", clock, "vosk", 2.0)     # Vosk has no passes
        self.assertEqual((v.step, v.lag_slow(), v.lag_hard(), v.lag_jitter()),
                         (1.0, 1.5, 24.0, 1.0))
        self.assertEqual((v.pass_max, v.pass_extra), (1.0, 0.0))
        t.note({"ev": "listening", "recorder": "pw-record"})
        t.sessions = 1
        t.note({"ev": "ready", "load_s": 4, "backlog_s": 0.0, "lost_s": 0})
        for lag, want in ((1.4, None), (3.4, None), (3.6, "slow"), (24.9, "slow"), (25.0, "stop")):
            t.note({"ev": "audio", "level": 2, "lag_s": lag})
            self.assertEqual(t.behind(clock.now), want, lag)

    def test_read_tuning_says_what_it_did(self):
        default = voice.TUNING_DEFAULT
        self.assertEqual(voice.read_tuning(self.path()), (default, None))   # no file: nothing to say
        self.assertEqual(voice.read_tuning(self.write('{"moonshine_step_s": 2}')),
                         (default._replace(step=2.0), ["Moonshine pass 2.0 s"]))
        bom = self.write(b'\xef\xbb\xbf{"moonshine_step_s": 2}')        # PowerShell's UTF-8
        self.assertEqual(voice.read_tuning(bom)[0].step, 2.0)
        for text, note in [('{"moonshine_step_s": 3.5}', "moonshine_step_s ignored (outside 1-3 s)"),
                           ('{"moonshine_step_s": "2"}', "moonshine_step_s ignored (not a number)"),
                           ('{"moonshine_step_s": 1' + '0' * 400 + '}',
                            "moonshine_step_s ignored (not a number)"),
                           ('{"step": 2}', "1 other key ignored"),
                           ('{"a": 1, "b": 2}', "2 other keys ignored"),
                           ('[2]', "ignored (not a JSON object)"),
                           ('{', "ignored (not JSON)"),
                           (' ' * 5000 + '{"moonshine_step_s": 2}', "ignored (not a short file)")]:
            self.assertEqual(voice.read_tuning(self.write(text)), (default, [note]), text[-30:])
        self.assertEqual(voice.read_tuning(self.write('{}')), (default, []))
        folder = self.path()
        os.mkdir(folder)
        tuning, notes = voice.read_tuning(folder)
        self.assertEqual(tuning, default)
        self.assertIn(notes, (["ignored (unreadable)"], ["ignored (not a short file)"]))

    def test_each_trial_key_takes_only_its_choices(self):
        default = voice.TUNING_DEFAULT
        for text, field, value in [
                ('{"moonshine_vad_max_s": 8}', "vad_max", 8),
                ('{"moonshine_vad_max_s": 10}', "vad_max", 10),
                ('{"moonshine_vad_max_s": 15}', "vad_max", 15),
                ('{"moonshine_vad_max_s": 10.0}', "vad_max", 10),
                ('{"moonshine_vad_max_s": 9}', "vad_max", None),
                ('{"moonshine_vad_max_s": "10"}', "vad_max", None),
                ('{"moonshine_vad_max_s": true}', "vad_max", None),
                ('{"moonshine_vad_max_s": NaN}', "vad_max", None),
                ('{"moonshine_vad_max_s": [10]}', "vad_max", None),
                ('{"moonshine_ort_single": true}', "ort_single", True),
                ('{"moonshine_ort_single": false}', "ort_single", False),
                ('{"moonshine_ort_single": 1}', "ort_single", False),
                ('{"moonshine_ort_single": "true"}', "ort_single", False),
                ('{"worker_sched": "other"}', "sched", "other"),
                ('{"worker_sched": "batch"}', "sched", "batch"),
                ('{"worker_sched": "fifo"}', "sched", "batch"),
                ('{"worker_sched": "OTHER"}', "sched", "batch"),
                ('{"worker_sched": 1}', "sched", "batch"),
                ('{"malloc_arena_2": true}', "arena", True),
                ('{"malloc_arena_2": 2}', "arena", False),
                ('{"malloc_arena_2": null}', "arena", False)]:
            tuning, notes = voice.read_tuning(self.write(text))
            self.assertEqual(tuning, default._replace(**{field: value}), text)
            self.assertEqual(len(notes), 1, text)
            if tuning == default and value is not False and value != "batch":
                self.assertIn("ignored", notes[0], text)
        # A value that is ignored is never echoed: only fixed words.
        _, notes = voice.read_tuning(self.write('{"worker_sched": "secreto; rm -rf /"}'))
        self.assertEqual(notes, ["worker_sched ignored (not batch or other)"])
        _, notes = voice.read_tuning(self.write('{"moonshine_vad_max_s": 12, "x-secreto": 1}'))
        self.assertEqual(notes, ["moonshine_vad_max_s ignored (not 8, 10 or 15)",
                                 "1 other key ignored"])
        # Several at once, each used or ignored on its own.
        tuning, notes = voice.read_tuning(self.write(
            '{"moonshine_step_s": 2, "moonshine_vad_max_s": 10, "moonshine_ort_single": true,'
            ' "worker_sched": "other", "malloc_arena_2": true}'))
        self.assertEqual(tuning, voice.Tuning(2.0, 10, True, "other", True))
        self.assertEqual(notes, ["Moonshine pass 2.0 s", "Moonshine longest line 10 s",
                                 "moonshine_ort_single true", "scheduling other",
                                 "malloc_arena_2 true"])

    def test_vosk_ignores_the_moonshine_keys(self):
        path = self.write('{"moonshine_step_s": 2, "moonshine_vad_max_s": 10,'
                          ' "moonshine_ort_single": true, "worker_sched": "other",'
                          ' "malloc_arena_2": true}')
        tuning, notes = voice.read_tuning(path, "vosk")
        self.assertEqual(tuning, voice.Tuning(1.0, None, False, "other", True))
        self.assertEqual(notes, ["scheduling other", "malloc_arena_2 true"])
        self.assertEqual(voice.engine_tuning("vosk", voice.Tuning(2.0, 8, True, "other", True)),
                         tuning)

    def test_the_flags_and_the_environment(self):
        base = voice.worker_argv("/m", True, "moonshine")
        full = voice.Tuning(2.0, 8, True, "other", True)
        self.assertEqual(voice.worker_argv("/m", True, "moonshine", tuning=full),
                         base + ["--step", "2.0", "--vad-max", "8", "--ort-single",
                                 "--sched", "other"])
        self.assertEqual(voice.worker_argv("/m", True, "vosk", tuning=full),
                         voice.worker_argv("/m", True, "vosk") + ["--sched", "other"])
        # Only the fixed choices ever reach it, whatever a Tuning holds.
        odd = voice.Tuning(9.0, 12, "yes", "fifo; x", "yes")
        self.assertEqual(voice.worker_argv("/m", True, "moonshine", tuning=odd), base)
        self.assertNotIn("MALLOC_ARENA_MAX", voice.worker_env({}, arena="yes"))
        self.assertEqual(voice.worker_env({}, arena=True)["MALLOC_ARENA_MAX"], "2")
        self.assertNotIn("MALLOC_ARENA_MAX", voice.worker_env({"MALLOC_ARENA_MAX": "64"}))
        # The client: its argv and environment, and its tuning (Vosk's
        # without the Moonshine keys).
        for engine in ("moonshine", "vosk"):
            procs = []
            c = voice.WorkerClient("es", "/m", True, engine, popen=self.popen_kw(procs),
                                   read=lambda fd: None, environ={}, tuning=full)
            argv, kw = procs[-1]
            self.assertEqual(argv, voice.worker_argv("/m", True, engine, tuning=full), engine)
            self.assertEqual(kw["env"]["MALLOC_ARENA_MAX"], "2", engine)
            self.assertEqual(c.tuning, voice.engine_tuning(engine, full), engine)

    def popen_kw(self, procs):
        def popen(argv, **kw):
            procs.append((argv, kw))
            return ScriptedProc(argv, **kw)
        return popen

    @unittest.skipUnless(hasattr(os, "mkfifo"), "no FIFOs here")
    def test_a_fifo_is_refused_without_waiting(self):
        path = self.path()
        os.mkfifo(path)
        start = time.monotonic()
        self.assertEqual(voice.read_tuning(path),
                         (voice.TUNING_DEFAULT, ["ignored (not a short file)"]))
        self.assertLess(time.monotonic() - start, 1.0)

    def test_a_longer_pass_has_longer_to_close_the_microphone(self):
        # The worker reads a stop or a cancel only between passes.
        procs, clock = [], FakeClock()

        def popen(argv, **kw):
            procs.append(ScriptedProc(argv, **kw))
            return procs[-1]
        c = voice.WorkerClient("es", "/m", True, "moonshine", popen=popen, clock=clock,
                               read=read_from(procs), environ={}, step=3.0)
        procs[-1].out(HELLO, {"ev": "listening", "recorder": "pw-record"})
        c.poll()
        c.cancel()
        clock.now += voice.STOP_DEADLINE + 0.1                 # enough at 1 s, not at 3 s
        c.poll()
        self.assertEqual(procs[-1].signals, [])
        clock.now += 2.0                                       # + (3 - 1) s
        c.poll()
        self.assertEqual(procs[-1].signals, [KILL])

    def test_catching_up_with_a_longer_pass(self):
        clock = FakeClock()
        t = voice._Tracker("es", "/m", clock, "moonshine", 2.0)
        rate = voice.CATCHUP_RATE["moonshine"]
        t.note({"ev": "listening", "recorder": "pw-record"})
        t.sessions = 1
        t.note({"ev": "ready", "load_s": 6, "backlog_s": 8.0, "lost_s": 0})
        clock.now += 4
        base = 8.0 - 4 * rate
        for over, want in ((1.5, None), (2.0, None), (2.01, "slow")):    # the spread: 2 s
            t.note({"ev": "audio", "level": 2, "lag_s": base + over})
            self.assertEqual(t.behind(clock.now), want, over)
        t.note({"ev": "audio", "level": 2, "lag_s": 2.6})        # not yet within the pass
        self.assertTrue(t.catching_up)
        t.note({"ev": "audio", "level": 2, "lag_s": 2.5})        # caught up: 1.5 + 1 s
        self.assertFalse(t.catching_up)

    def test_the_fake_slow_notice_follows_the_pass(self):
        clock = FakeClock()
        w = voice.FakeWorker("es", "/m", True, "moonshine", clock=clock,
                             words=["worker:behind"], step=2.0)
        end = clock.now + 6
        while clock.now < end:
            clock.now += 0.25
            w.poll()
        self.assertEqual(w.lag, (3.5 + 25.0) / 2)
        self.assertEqual(w.behind(clock.now), "slow")

    def test_spawn_passes_it_on(self):
        procs = []
        w = voice.spawn("es", "/m", True, "moonshine", environ={}, popen=self.popen(procs),
                        step=2.0)
        self.assertEqual(procs[-1][-2:], ["--step", "2.0"])
        self.assertEqual(w.lag_slow(), 3.5)
        f = voice.spawn("es", "/m", True, "moonshine", environ={voice.TEST_ENV: "1"}, step=2.0)
        self.assertIsInstance(f, voice.FakeWorker)
        self.assertEqual(f.lag_hard(), 25.0)


class TyperTest(unittest.TestCase):
    def test_batches_cut_between_characters(self):
        chars, _ = keymap.text_strokes("á" * 200, "es")      # 4 reports each
        typer = voice.Typer()
        out = typer.start(chars, "tag")
        self.assertEqual([len(r) for _, r in out], [500, 300])
        for batch_id, reports in out:
            self.assertEqual(ipc.decode_typing(ipc.typing(batch_id, reports))[0], batch_id)
        self.assertTrue(typer.busy)
        self.assertIsNone(typer.typed({"ev": "typed", "id": out[0][0], "result": "done",
                                       "sent": 500}))
        self.assertEqual(typer.typed({"ev": "typed", "id": out[1][0], "result": "done",
                                      "sent": 300}), ("tag", "done", 200, ()))
        self.assertFalse(typer.busy)
        self.assertIsNone(typer.typed({"ev": "typed", "id": 999, "result": "done", "sent": 1}))

    def test_cut_short(self):
        chars, _ = keymap.text_strokes("hola", "es")
        typer = voice.Typer()
        (batch_id, _), = typer.start(chars, 7)
        self.assertEqual(typer.typed({"ev": "typed", "id": batch_id, "result": "lost",
                                      "sent": 5}), (7, "lost", 2, (bytes(8),)))
        chars, _ = keymap.text_strokes("x" * 300, "es")
        out = typer.start(chars, 8)
        typer.typed({"ev": "typed", "id": out[0][0], "result": "cancelled", "sent": 10})
        self.assertEqual(typer.typed({"ev": "typed", "id": out[1][0], "result": "cancelled",
                                      "sent": 0}), (8, "cancelled", 5, ()))

    def test_cut_inside_a_dead_key_character(self):
        # 'á' on the Spanish layout: dead acute, all up, 'a', all up. What a
        # cut leaves of it (the app types the rest: a dead key stays armed).
        chars, _ = keymap.text_strokes("sá", "es")
        acute, up, a = chars[1][0], chars[1][1], chars[1][2]
        self.assertEqual((acute[2], a[2], up), (0x34, 0x04, bytes(8)))
        for sent, rest in ((2, ()), (3, (up, a, up)), (4, (a, up)), (5, (up,)), (6, ())):
            typer = voice.Typer()
            (batch_id, _), = typer.start(chars, "t")
            self.assertEqual(typer.typed({"ev": "typed", "id": batch_id, "result": "cancelled",
                                          "sent": sent}),
                             ("t", "cancelled", 1 if sent < 6 else 2, rest), sent)

    def test_ids_wrap_and_fail_all(self):
        typer = voice.Typer()
        typer.next_id = voice.Typer.MAX_ID
        chars, _ = keymap.text_strokes("ab", "es")
        (first, _), = typer.start(chars, 1)
        (second, _), = typer.start(chars, 2)
        self.assertEqual((first, second), (voice.Typer.MAX_ID, 1))
        self.assertEqual(typer.fail_all("lost"), [(1, "lost", 0, ()), (2, "lost", 0, ())])
        self.assertFalse(typer.busy)


@unittest.skipUnless(sys.platform.startswith("linux"), "a real pipe and process: Linux only")
class RealProcessTest(unittest.TestCase):
    """WorkerClient with a stand-in worker process (a small script)."""

    SCRIPT = """#!%s
import json, sys
print(json.dumps({"ev": "hello", "proto": 1, "version": %r, "engine": "vosk"}), flush=True)
print(json.dumps({"ev": "listening", "recorder": "x"}), flush=True)
sys.stderr.write("LOG some engine line\\n")
for line in sys.stdin:
    cmd = json.loads(line)["cmd"]
    if cmd == "quit":
        print(json.dumps({"ev": "mic_closed"}), flush=True)
        print(json.dumps({"ev": "unloaded", "reason": "quit"}), flush=True)
        sys.exit(0)
"""

    def test_quit(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "worker")
        with open(path, "w") as f:
            f.write(self.SCRIPT % (sys.executable, __version__))
        os.chmod(path, stat.S_IRWXU)
        c = voice.WorkerClient("es", d, True, "vosk", worker=path, environ={"HOME": d})
        events = []
        deadline = time.monotonic() + 10
        while not any(e["ev"] == "listening" for e in events) and time.monotonic() < deadline:
            events += c.poll()
            time.sleep(0.02)
        self.assertTrue(c.mic)
        c.quit()
        while not c.gone and time.monotonic() < deadline:
            events += c.poll()
            time.sleep(0.02)
        self.assertEqual([e["ev"] for e in events][-3:], ["mic_closed", "unloaded", "exit"])
        self.assertIn("engine line", c.err_tail())
        c.close()


if __name__ == "__main__":
    unittest.main()
