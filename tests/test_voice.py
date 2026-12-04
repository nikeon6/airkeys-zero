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

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys import __version__, ipc, keymap, voice, voicemodels  # noqa: E402

HELLO = {"ev": "hello", "proto": 1, "version": __version__, "engine": "vosk"}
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

    def test_must_stop(self):
        start = self.snap(150, (ZRAM, SD_SWAP))
        self.assertIsNone(voice.must_stop(start, self.snap(100, (ZRAM, SD_SWAP)), 1.0))
        grown = ("/var/swap", 4096, 10 + voice.DISK_SWAP_GROWTH, -2)
        self.assertEqual(voice.must_stop(start, self.snap(100, (ZRAM, grown))), "swap_disk")
        self.assertEqual(voice.must_stop(start, self.snap(100, (ZRAM, SD_SWAP), psi=25)),
                         "pressure")
        self.assertEqual(voice.must_stop(start, self.snap(20, (ZRAM, SD_SWAP))), "low_memory")
        self.assertEqual(voice.must_stop(start, self.snap(100, (ZRAM, SD_SWAP)), 4.0), "lag")
        self.assertIsNone(voice.must_stop(None, None, 1.0))

    def test_test_readings(self):
        env = {voice.TEST_ENV: "model:es mem:tight"}
        self.assertEqual(voice.verdict(voice.guard_snapshot(env), 125)[0], "tight")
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


class WorkerClientTest(unittest.TestCase):
    def client(self, listen=True):
        self.procs = []
        self.clock = FakeClock()

        def popen(argv, **kw):
            proc = ScriptedProc(argv, **kw)
            self.procs.append(proc)
            return proc
        env = {"HOME": "/home/pi", "XDG_RUNTIME_DIR": "/run/user/1000", "SECRET": "x",
               "LD_PRELOAD": "/tmp/evil.so"}
        c = voice.WorkerClient("es", "/models/vosk-model-small-es-0.42", listen, popen=popen,
                               clock=self.clock, read=read_from(self.procs), environ=env)
        self.proc = self.procs[-1]
        return c

    def test_argv_and_environment(self):
        c = self.client()
        self.assertEqual(self.proc.argv[:5], [voice.WORKER, "--model",
                                              os.path.abspath("/models/vosk-model-small-es-0.42"),
                                              "--lib", voice.LIB])
        self.assertIn("--listen", self.proc.argv)
        self.assertEqual(self.proc.argv[-6:], ["--idle", "300", "--proto", "1", "--engine", "vosk"])
        self.assertEqual(self.proc.kw["env"], {"PATH": "/usr/bin:/bin", "HOME": "/home/pi",
                                               "XDG_RUNTIME_DIR": "/run/user/1000"})
        self.assertTrue(self.proc.kw["close_fds"])
        self.assertNotIn("start_new_session", self.proc.kw)     # stays in the app's group
        self.assertTrue(c.session)
        c = self.client(listen=False)
        self.assertNotIn("--listen", self.proc.argv)
        self.assertFalse(c.session)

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
        c = self.client()
        self.proc.out(HELLO, {"ev": "listening", "recorder": "pw-record"})
        c.poll()
        c.cancel()
        self.clock.now += voice.STOP_DEADLINE
        c.poll()
        self.assertEqual(self.proc.signals, [])
        self.clock.now += 0.1
        events = c.poll()
        self.assertEqual(self.proc.signals, [KILL])        # killed: the microphone stayed open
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
        self.clock.now += voice.STOP_DEADLINE + 0.1
        events = c.poll()
        self.assertEqual(events, [{"ev": "error", "code": "engine",
                                   "msg": "the microphone did not close in time"}])
        self.assertEqual((c.error, self.proc.signals), ("engine", [KILL]))
        self.assertEqual([e["ev"] for e in c.poll()], ["exit"])
        self.clock.now += 10
        self.assertEqual(c.poll(), [])                     # said once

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
        w = voice.spawn("es", "/m", True, environ={voice.TEST_ENV: "model:es"}, clock=clock)
        self.assertIsInstance(w, voice.FakeWorker)
        events = self.run_until(w, clock, 12)
        kinds = [e["ev"] for e in events]
        self.assertEqual(kinds[:3], ["hello", "listening", "loading"])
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

    def test_failures(self):
        clock = FakeClock()
        w = voice.FakeWorker("es", "/m", True, clock=clock, words=["worker:mic"])
        kinds = [e["ev"] for e in w.poll()]
        self.assertEqual(kinds[:3], ["hello", "error", "idle"])
        w = voice.FakeWorker("en", "/m", True, clock=clock, words=["worker:engine"])
        events = self.run_until(w, clock, 3)
        self.assertEqual(events[-1], {"ev": "exit", "code": voice.EXIT_ENGINE})
        w = voice.FakeWorker("en", "/m", True, clock=clock, words=["worker:old"])
        self.assertEqual([e.get("code") for e in w.poll()], ["version", voice.EXIT_VERSION])

    def test_unloads_after_idle(self):
        clock = FakeClock()
        w = voice.FakeWorker("es", "/m", False, clock=clock)
        w.poll()
        clock.now += voice.IDLE_S
        self.assertEqual([e["ev"] for e in w.poll()][-2:], ["unloaded", "exit"])


class CatchUpTest(unittest.TestCase):
    """The audio recorded while the model loaded is not lag while the
    recognizer works through it (voice._Tracker.live_lag)."""

    def tracker(self):
        self.clock = FakeClock()
        return voice._Tracker("es", "/m", self.clock)

    def test_the_load_backlog_is_allowed_for(self):
        t, rate = self.tracker(), voice.CATCHUP_RATE
        self.assertEqual(t.live_lag(self.clock.now), 0.0)          # nothing loaded
        t.note({"ev": "listening", "recorder": "pw-record"})
        t.note({"ev": "ready", "load_s": 8, "backlog_s": 8.0, "lost_s": 0})
        t.note({"ev": "audio", "level": 2, "lag_s": 8.0})
        self.assertEqual((t.lag, t.live_lag(self.clock.now)), (8.0, 0.0))
        self.clock.now += 4
        self.assertAlmostEqual(t.live_lag(self.clock.now), 8.0 - (8.0 - 4 * rate))
        t.note({"ev": "audio", "level": 2, "lag_s": 5.0})        # it is catching up
        self.assertEqual(t.live_lag(self.clock.now), 0.0)
        self.clock.now += 8.0 / rate                               # the backlog's time is over
        self.assertEqual(t.live_lag(self.clock.now), 5.0)
        # Once the microphone is closed only decoding is left: no lag.
        t.note({"ev": "mic_closed"})
        self.assertEqual((t.lag, t.live_lag(self.clock.now)), (0.0, 0.0))

    def test_without_a_backlog_all_lag_counts(self):
        for backlog in (0, True, "8", None, -3):
            t = self.tracker()
            t.note({"ev": "ready", "backlog_s": backlog})
            t.note({"ev": "audio", "level": 2, "lag_s": 4.0})
            self.assertEqual(t.live_lag(self.clock.now), 4.0, backlog)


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
        c = voice.WorkerClient("es", d, True, worker=path, environ={"HOME": d})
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
