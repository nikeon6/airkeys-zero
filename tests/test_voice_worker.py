"""The voice worker (voice_worker): its JSON-lines protocol and lifecycle,
driven step by step with a fake engine, a fake recorder and a fake clock.
The app's pipe and the recorder's pipe are socket pairs, so this runs on
Windows too. On Linux it also checks the real recorder plumbing, the
process hardening (nice, SCHED_BATCH, oom_score_adj, no core dumps) and
that the worker and its recorder die within a second of the app being
killed, even while the model is still loading. Nothing here opens a
microphone or loads libvosk."""

import io
import json
import os
import signal
import socket
import subprocess
import sys
import textwrap
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys import __version__  # noqa: E402
from airkeys import voice_worker as vw  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
LAUNCHER = os.path.join(ROOT, "packaging", "bin", "airkeys-zero-voice")
LINUX = sys.platform.startswith("linux")
SECRET = "frase secreta dictada"           # recognized text: must never reach a log
SECOND = vw.BYTES_PER_S


def pcm(seconds, amplitude=0):
    """S16_LE mono audio: silence, or a square wave of `amplitude`."""
    n = int(seconds * vw.RATE)
    if not amplitude:
        return bytes(2 * n)
    hi, lo = amplitude.to_bytes(2, "little", signed=True), (-amplitude).to_bytes(2, "little", signed=True)
    return b"".join(hi if (i // 8) % 2 else lo for i in range(n))


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


class SockReader:
    """FdReader's interface over a socket (select works on sockets on Windows)."""

    def __init__(self, sock):
        self.sock = sock
        sock.setblocking(False)

    def fileno(self):
        return self.sock.fileno()

    def read(self, n):
        try:
            return self.sock.recv(n)
        except (BlockingIOError, InterruptedError):
            return None
        except OSError:
            return b""


class FakeRecorder:
    """pw-record's stand-in: the test writes audio into `feed`; on SIGTERM it
    flushes `tail` and ends, as pw-record does; kill() ends it at once."""

    name = "pw-record"

    def __init__(self, fail=None, tail=b"", silent_on_term=False):
        self.fail, self.tail, self.silent_on_term = fail, tail, silent_on_term
        self.started = self.terminated = self.killed = self.closed = False
        self.ours, self.feed_end = socket.socketpair()
        self.reader = SockReader(self.ours)

    def start(self):
        if self.fail:
            raise vw.MicError(self.fail)
        self.started = True

    def fileno(self):
        return self.reader.fileno()

    def read(self, n):
        return self.reader.read(n)

    def pending(self):
        return 0

    def feed(self, data):
        self.feed_end.sendall(data)

    def end(self):
        if self.feed_end.fileno() != -1:
            self.feed_end.shutdown(socket.SHUT_WR)
            self.feed_end.close()

    def terminate(self):
        self.terminated = True
        if self.silent_on_term:     # a stuck pw-record: ignores SIGTERM
            return
        if self.feed_end.fileno() != -1:
            if self.tail:
                self.feed(self.tail)
            self.end()

    def kill(self):
        self.killed = True
        self.end()

    def close(self):
        self.kill()
        self.closed = True
        self.ours.close()

    @property
    def alive(self):
        return self.started and not self.closed


class FakeSession(vw.Session):
    """An endpoint every `endpoint` bytes of audio; partial text changes every
    0.25 s; final() returns the words of what came since the last phrase."""

    def __init__(self, engine):
        self.engine = engine
        self.since = 0
        self.closed = False

    def accept(self, data):
        assert not self.closed and len(data) % 2 == 0 and data
        if self.engine.accept_error:
            raise self.engine.accept_error
        self.engine.fed += len(data)
        self.engine.chunks.append(len(data))
        self.since += len(data)
        return bool(self.engine.endpoint) and self.since >= self.engine.endpoint

    def result(self):
        self.since = 0
        return SECRET, [0.91, 0.5, 0.75]

    def partial(self):
        return "oigo %d" % (self.since // 8000) if self.since else ""

    def final(self):
        if not self.since:
            return "", None
        self.since = 0
        return "y fin", [0.7, 0.6]

    def close(self):
        self.closed = True


class FakeEngine(vw.Engine):
    name = "fake"

    def __init__(self, endpoint=0, load_error=None, session_error=None, gate=None):
        self.endpoint, self.load_error, self.session_error = endpoint, load_error, session_error
        self.gate = gate                # a threading.Event: load() waits for it
        self.sessions = []
        self.fed = 0
        self.chunks = []
        self.accept_error = None
        self.load_started = threading.Event()
        self.order = []

    def load(self):
        self.order.append("load")
        self.load_started.set()
        if self.gate is not None:
            self.gate.wait(10)
        if self.load_error:
            raise self.load_error

    def session(self):
        if self.session_error:
            raise self.session_error
        s = FakeSession(self)
        self.sessions.append(s)
        return s


class Harness:
    def __init__(self, engine=None, recorder=None, idle=300.0):
        self.clock = Clock()
        self.app, app_end = socket.socketpair()
        self.engine = engine or FakeEngine()
        self.recorder_kw = recorder or {}
        self.recorders = []
        self.events = []
        self.stamped = []                       # (fake clock, event)
        self.w = vw.Worker(self.engine, self.make_recorder, SockReader(app_end), self.out,
                           idle=idle, clock=self.clock)
        self.app_end = app_end

    def make_recorder(self):
        rec = FakeRecorder(**self.recorder_kw)
        self.engine.order.append("recorder")
        self.recorders.append(rec)
        return rec

    @property
    def rec(self):
        return self.recorders[-1]

    def out(self, data):
        assert data.endswith(b"\n") and data.count(b"\n") == 1
        self.events.append(json.loads(data.decode("utf-8")))
        self.stamped.append((self.clock.now, self.events[-1]))

    def send(self, cmd):
        self.app.sendall((json.dumps({"cmd": cmd}) + "\n").encode())

    def step(self, n=1, wait=0.02):
        for _ in range(n):
            if self.w.exit_code is not None:
                return
            self.w.step(wait)

    def until(self, pred, limit=5.0):
        deadline = time.monotonic() + limit
        while not pred():
            if time.monotonic() > deadline:
                raise AssertionError("timed out; events: %s" % self.names())
            if self.w.exit_code is not None:
                if pred():
                    return
                raise AssertionError("exited %s; events: %s" % (self.w.exit_code, self.names()))
            self.w.step(0.02)

    def until_ev(self, name, count=1):
        self.until(lambda: len(self.of(name)) >= count)
        return self.of(name)[count - 1]

    def of(self, name):
        return [e for e in self.events if e["ev"] == name]

    def names(self, audio=False):
        return [e["ev"] for e in self.events if audio or e["ev"] != "audio"]

    def feed(self, data, piece=8000):
        """Audio from the microphone, read by the worker as it comes."""
        for i in range(0, len(data), piece):
            self.rec.feed(data[i:i + piece])
            got = self.w.buf.end + self.engine.fed
            self.until(lambda got=got: self.w.buf.end + self.engine.fed > got or self.w.mic is None)

    def ready(self, listen=False):
        self.w.start(listen)
        return self.until_ev("ready")

    def close(self):
        for rec in self.recorders:
            if not rec.closed:
                rec.close()
            rec.feed_end.close()
        self.app.close()
        self.app_end.close()
        self.w.close()


class WorkerTest(unittest.TestCase):
    def setUp(self):
        self.stderr = io.StringIO()
        patcher = mock.patch.object(sys, "stderr", self.stderr)
        patcher.start()
        self.addCleanup(patcher.stop)

    def harness(self, **kw):
        h = Harness(**kw)
        self.addCleanup(h.close)
        return h

    def tearDown(self):
        # Recognized text never reaches stderr (the app's journal).
        self.assertNotIn("secreta", self.stderr.getvalue())

    def assertNoSecretOutsideFinals(self, h):
        for e in h.events:
            if e["ev"] != "final":
                self.assertNotIn("secreta", json.dumps(e, ensure_ascii=False), e)


class StartTest(WorkerTest):
    def test_hello_loading_ready(self):
        h = self.harness()
        ready = h.ready()
        self.assertEqual(h.events[0], {"ev": "hello", "proto": 1, "version": __version__, "engine": "fake"})
        self.assertEqual(h.names(), ["hello", "loading", "ready"])
        self.assertIn("mem_available_mb", h.events[1])
        self.assertEqual(set(ready), {"ev", "load_s", "rss_mb", "hwm_mb", "backlog_s", "lost_s"})
        self.assertEqual(ready["lost_s"], 0.0)
        self.assertEqual(h.recorders, [])               # no microphone without listen

    def test_listen_starts_the_recorder_before_loading(self):
        h = self.harness()
        h.ready(listen=True)
        self.assertEqual(h.engine.order[:2], ["recorder", "load"])
        self.assertEqual(h.names(), ["hello", "listening", "loading", "ready"])
        self.assertEqual(h.of("listening")[0]["recorder"], "pw-record")
        self.assertTrue(h.rec.alive)
        self.assertEqual(len(h.engine.sessions), 1)

    def test_audio_said_while_loading_is_decoded_after(self):
        gate = threading.Event()
        h = self.harness(engine=FakeEngine(gate=gate))
        h.w.start(listen=True)
        h.feed(pcm(2.0))
        self.assertEqual(h.engine.fed, 0)
        self.assertEqual(h.w.buf.size(), 2 * SECOND)
        gate.set()
        ready = h.until_ev("ready")
        self.assertEqual(ready["backlog_s"], 2.0)
        h.until(lambda: h.engine.fed == 2 * SECOND)
        self.assertTrue(all(n == vw.CHUNK for n in h.engine.chunks))

    def test_bad_model_is_an_engine_error(self):
        h = self.harness(engine=FakeEngine(load_error=vw.EngineError("the speech model could not be loaded")))
        h.w.start(listen=True)
        h.until(lambda: h.w.exit_code is not None)
        self.assertEqual(h.w.exit_code, vw.EXIT_ENGINE)
        self.assertEqual(h.of("error"), [{"ev": "error", "code": "engine",
                                          "msg": "the speech model could not be loaded"}])
        self.assertTrue(h.rec.closed)
        self.assertNotIn("ready", h.names())

    def test_unexpected_load_failure_names_only_the_type(self):
        h = self.harness(engine=FakeEngine(load_error=RuntimeError(SECRET)))
        h.w.start()
        h.until(lambda: h.w.exit_code is not None)
        self.assertEqual(h.of("error")[0]["msg"], "the speech engine failed (RuntimeError)")

    def test_recognizer_failure_is_an_engine_error(self):
        h = self.harness(engine=FakeEngine(session_error=vw.EngineError("vosk_recognizer_new failed")))
        h.ready()
        h.send("listen")
        h.until(lambda: h.w.exit_code is not None)
        self.assertEqual(h.w.exit_code, vw.EXIT_ENGINE)
        self.assertEqual(h.of("error")[0]["code"], "engine")
        self.assertTrue(h.rec.closed)


class SessionTest(WorkerTest):
    def listening(self, **kw):
        h = self.harness(**kw)
        h.ready()
        h.send("listen")
        h.until_ev("listening")
        return h

    def test_finals_at_endpoints_with_confidence(self):
        h = self.listening(engine=FakeEngine(endpoint=SECOND))
        h.feed(pcm(2.5))
        finals = h.of("final")
        self.assertEqual(finals, [{"ev": "final", "text": SECRET, "conf": [0.91, 0.5, 0.75]}] * 2)
        self.assertNoSecretOutsideFinals(h)

    def test_partials_are_throttled_and_only_on_change(self):
        h = self.listening()
        for _ in range(20):                     # 0.25 s of audio per 0.1 s of clock
            h.feed(pcm(0.25))
            h.clock.now += 0.1
            h.step(2, wait=0)
        stamped = [(t, e["text"]) for t, e in h.stamped if e["ev"] == "partial"]
        self.assertGreaterEqual(len(stamped), 3)
        gaps = [b[0] - a[0] for a, b in zip(stamped, stamped[1:])]
        self.assertTrue(all(g >= vw.PARTIAL_EVERY - 1e-6 for g in gaps), gaps)
        texts = [x[1] for x in stamped]
        self.assertTrue(all(a != b for a, b in zip(texts, texts[1:])))
        for _ in range(5):                      # nothing new heard: nothing new sent
            h.clock.now += vw.PARTIAL_EVERY
            h.step(2, wait=0)
        self.assertEqual(len(h.of("partial")), len(stamped))

    def test_a_phrase_that_ends_with_no_words_clears_its_partial(self):
        # Vosk's partial is the best path, its endpoint result the MBR one,
        # which can drop unsure words: a cough shows a word, then ends with
        # nothing. The app must not keep showing (and waiting for) that word.
        class EmptyEnd(FakeSession):
            def result(self):
                self.since = 0
                return "", None

        class Engine(FakeEngine):
            def session(self):
                s = EmptyEnd(self)
                self.sessions.append(s)
                return s

        h = self.listening(engine=Engine(endpoint=SECOND))
        h.feed(pcm(0.5))
        h.clock.now += vw.PARTIAL_EVERY
        h.step(2, wait=0)
        self.assertEqual([e["text"] for e in h.of("partial")], ["oigo 2"])
        h.feed(pcm(0.5))                        # the endpoint, with no words
        for _ in range(5):                      # then silence
            h.clock.now += vw.PARTIAL_EVERY
            h.step(2, wait=0)
        self.assertEqual([e["text"] for e in h.of("partial")], ["oigo 2", ""])
        self.assertEqual(h.of("final"), [])
        self.assertEqual(h.w.last_partial, "")

    def test_audio_events(self):
        h = self.listening()
        h.feed(pcm(0.5, amplitude=8000))
        h.clock.now += vw.AUDIO_EVERY
        h.step(2, wait=0)
        loud = h.of("audio")[-1]
        self.assertEqual(set(loud), {"ev", "level", "lag_s"})
        self.assertGreaterEqual(loud["level"], 6)
        h.feed(pcm(0.5))
        h.clock.now += vw.AUDIO_EVERY
        h.step(2, wait=0)
        self.assertEqual(h.of("audio")[-1]["level"], 0)
        n = len(h.of("audio"))
        h.clock.now += vw.AUDIO_EVERY / 2
        h.step(2, wait=0)
        self.assertEqual(len(h.of("audio")), n)          # at most every AUDIO_EVERY

    def test_lag_counts_undecoded_audio(self):
        h = self.listening()
        h.w.ready = False                       # as if the decoder fell behind
        h.feed(pcm(1.5))
        h.clock.now += vw.AUDIO_EVERY
        h.step(1, wait=0)
        self.assertEqual(h.of("audio")[-1]["lag_s"], 1.5)

    def test_stop_types_the_rest(self):
        h = self.listening(recorder={"tail": pcm(0.3)})
        h.feed(pcm(1.0))
        h.send("stop")
        h.until_ev("idle")
        self.assertTrue(h.rec.terminated)
        self.assertTrue(h.rec.closed)
        self.assertEqual(h.engine.fed, int(1.3 * SECOND))     # pw-record's last 0.3 s kept
        self.assertEqual(h.names()[-3:], ["mic_closed", "final", "idle"])
        self.assertEqual(h.of("final")[-1], {"ev": "final", "text": "y fin", "conf": [0.7, 0.6]})
        idle = h.of("idle")[0]
        self.assertEqual(idle["reason"], "stop")
        self.assertEqual(set(idle), {"ev", "reason", "rss_mb", "lost_s"})
        self.assertTrue(h.engine.sessions[0].closed)
        self.assertIsNone(h.w.mic)

    def test_stop_with_nothing_said(self):
        h = self.listening()
        h.send("stop")
        h.until_ev("idle")
        self.assertEqual(h.names()[-2:], ["mic_closed", "idle"])       # no empty final

    def test_stop_is_bounded_with_a_stuck_recorder(self):
        h = self.listening(recorder={"silent_on_term": True})
        h.feed(pcm(0.5))
        t0 = time.monotonic()
        h.send("stop")
        h.until_ev("idle")
        self.assertLess(time.monotonic() - t0, vw.RECORDER_STOP_S + 2.0)
        self.assertTrue(h.rec.killed and h.rec.closed)

    def test_cancel_drops_everything(self):
        h = self.listening()
        h.feed(pcm(1.0))
        h.send("cancel")
        h.until_ev("idle")
        self.assertEqual(h.names()[-2:], ["mic_closed", "idle"])
        self.assertEqual(h.of("idle")[0]["reason"], "cancel")
        self.assertTrue(h.rec.killed and not h.rec.terminated)
        self.assertEqual(h.of("final"), [])
        self.assertTrue(h.engine.sessions[0].closed)

    def test_flush_keeps_listening(self):
        h = self.listening()
        h.feed(pcm(0.7))
        h.send("flush")
        f = h.until_ev("final")
        self.assertEqual(f, {"ev": "final", "text": "y fin", "conf": [0.7, 0.6], "flush": True})
        self.assertEqual(h.engine.fed, int(0.7 * SECOND))        # exactly what was heard
        self.assertTrue(h.rec.alive)
        h.feed(pcm(1.0))
        self.assertEqual(h.engine.fed, int(0.7 * SECOND) + SECOND)    # whole chunks again
        self.assertNotIn("idle", h.names())

    def test_flush_with_nothing_heard(self):
        h = self.listening()
        h.send("flush")
        self.assertEqual(h.until_ev("final"), {"ev": "final", "text": "", "flush": True})

    def test_commands_without_a_session(self):
        h = self.harness()
        h.ready()
        for cmd in ("stop", "cancel", "flush"):
            h.send(cmd)
        h.until(lambda: len(h.events) >= 6)
        self.assertEqual([(e["ev"], e.get("reason"), e.get("text")) for e in h.events[3:]],
                         [("idle", "stop", None), ("idle", "cancel", None), ("final", None, "")])
        self.assertEqual(h.recorders, [])

    def test_listen_twice_is_one_session(self):
        h = self.listening()
        h.send("listen")
        h.step(5)
        self.assertEqual(len(h.recorders), 1)
        self.assertEqual(h.names().count("listening"), 1)

    def test_listen_during_a_stop_starts_the_next_session_after_it(self):
        gate = threading.Event()
        h = self.harness(engine=FakeEngine(gate=gate))
        h.w.start(listen=True)
        h.feed(pcm(1.0))
        h.send("stop")
        h.send("listen")
        h.until_ev("mic_closed")
        self.assertEqual(len(h.recorders), 1)
        gate.set()
        h.until_ev("listening", 2)
        self.assertEqual(h.names()[-4:], ["ready", "final", "idle", "listening"])
        self.assertTrue(h.recorders[1].alive)
        self.assertEqual(len(h.engine.sessions), 2)

    def test_recognizer_recreated_after_the_cap_at_an_endpoint(self):
        with mock.patch.object(vw, "SESSION_CAP_S", 2.0):
            h = self.listening(engine=FakeEngine(endpoint=SECOND))
            h.feed(pcm(1.5))
            self.assertEqual(len(h.engine.sessions), 1)
            h.feed(pcm(1.0))                    # 2.5 s: the endpoint at 2 s renews it
            self.assertEqual(len(h.engine.sessions), 2)
            self.assertTrue(h.engine.sessions[0].closed)
            self.assertFalse(h.engine.sessions[1].closed)
            self.assertEqual(len(h.of("final")), 2)
            h.feed(pcm(1.0))
            self.assertEqual(len(h.engine.sessions), 2)     # not again before the cap

    def test_engine_error_mid_session(self):
        h = self.listening()
        h.engine.accept_error = vw.EngineError("vosk_recognizer_accept_waveform failed")
        h.rec.feed(pcm(1.0))
        h.until(lambda: h.w.exit_code is not None)
        self.assertEqual(h.w.exit_code, vw.EXIT_ENGINE)
        self.assertEqual(h.of("error")[-1]["code"], "engine")
        self.assertTrue(h.rec.closed)


class MicTest(WorkerTest):
    def test_missing_recorder(self):
        h = self.harness(recorder={"fail": "pw-record is not installed"})
        h.ready()
        h.send("listen")
        h.until_ev("idle")
        self.assertEqual(h.names()[-2:], ["error", "idle"])
        self.assertEqual(h.of("error")[0], {"ev": "error", "code": "mic", "msg": "pw-record is not installed"})
        self.assertEqual(h.of("idle")[0]["reason"], "mic")
        self.assertIsNone(h.w.exit_code)          # the worker stays: the app may retry
        self.assertFalse(h.w.active)

    def test_no_audio_within_the_timeout(self):
        h = self.harness()
        h.ready()
        h.send("listen")
        h.until_ev("listening")
        h.clock.now += vw.MIC_TIMEOUT - 0.01
        h.step(2, wait=0)
        self.assertNotIn("error", h.names())
        h.clock.now += 0.02
        h.until_ev("idle")
        self.assertEqual(h.names()[-3:], ["error", "mic_closed", "idle"])
        self.assertEqual(h.of("error")[0]["code"], "mic")
        self.assertEqual(h.of("idle")[0]["reason"], "mic")
        self.assertTrue(h.rec.closed)

    def test_recorder_stalling(self):
        h = self.harness()
        h.ready()
        h.send("listen")
        h.until_ev("listening")
        for _ in range(4):                      # audio keeps it alive
            h.clock.now += vw.MIC_TIMEOUT - 0.5
            h.feed(pcm(0.25))
        self.assertNotIn("error", h.names())
        h.clock.now += vw.MIC_TIMEOUT
        h.until_ev("idle")
        self.assertEqual(h.of("error")[0], {"ev": "error", "code": "mic", "msg": "no audio from the microphone"})
        self.assertEqual(h.engine.fed, SECOND)  # what it heard is still typed
        self.assertEqual(h.names()[-3:], ["mic_closed", "final", "idle"])

    def test_recorder_ending_by_itself(self):
        h = self.harness()
        h.ready()
        h.send("listen")
        h.until_ev("listening")
        h.feed(pcm(0.5))
        h.rec.end()
        h.until_ev("idle")
        self.assertEqual(h.names()[-4:], ["error", "mic_closed", "final", "idle"])
        self.assertEqual(h.of("error")[0], {"ev": "error", "code": "mic", "msg": "the microphone stopped"})
        self.assertEqual(h.engine.fed, SECOND // 2)


class LoadingTest(WorkerTest):
    """Commands while the model loads (it loads in a thread)."""

    def loading(self):
        gate = threading.Event()
        h = self.harness(engine=FakeEngine(gate=gate))
        h.w.start(listen=True)
        h.engine.load_started.wait(5)
        return h, gate

    def test_stop_while_loading_closes_the_mic_then_types_once_loaded(self):
        h, gate = self.loading()
        h.feed(pcm(1.0))
        h.send("stop")
        h.until_ev("mic_closed")
        self.assertTrue(h.rec.closed)
        self.assertNotIn("ready", h.names())
        gate.set()
        h.until_ev("idle")
        self.assertEqual(h.names()[-4:], ["mic_closed", "ready", "final", "idle"])
        self.assertEqual(h.engine.fed, SECOND)

    def test_cancel_while_loading(self):
        h, gate = self.loading()
        h.feed(pcm(1.0))
        h.send("cancel")
        h.until_ev("idle")
        self.assertTrue(h.rec.closed)
        self.assertNotIn("ready", h.names())
        gate.set()
        h.until_ev("ready")
        h.step(5)
        self.assertEqual(h.engine.fed, 0)
        self.assertEqual(h.engine.sessions, [])

    def test_flush_while_loading(self):
        h, gate = self.loading()
        h.feed(pcm(0.6))
        h.send("flush")
        h.step(3)
        self.assertEqual(h.of("final"), [])
        gate.set()
        self.assertEqual(h.until_ev("final")["flush"], True)
        self.assertEqual(h.engine.fed, int(0.6 * SECOND))
        self.assertTrue(h.rec.alive)

    def test_flush_after_a_stop_is_answered_first(self):
        h, gate = self.loading()
        h.feed(pcm(0.6))
        h.send("stop")
        h.send("flush")
        h.until_ev("mic_closed")
        gate.set()
        h.until_ev("idle")
        self.assertEqual(h.names()[-4:], ["mic_closed", "ready", "final", "idle"])
        self.assertEqual(h.of("final")[0]["flush"], True)
        self.assertEqual(h.of("final")[0]["text"], "y fin")

    def test_quit_while_loading(self):
        h, gate = self.loading()
        h.send("quit")
        h.until(lambda: h.w.exit_code is not None)
        self.assertEqual(h.w.exit_code, vw.EXIT_OK)
        self.assertTrue(h.rec.closed)
        self.assertEqual(h.names()[-2:], ["mic_closed", "unloaded"])
        self.assertEqual(h.of("unloaded")[0]["reason"], "quit")
        gate.set()

    def test_listen_while_loading(self):
        gate = threading.Event()
        h = self.harness(engine=FakeEngine(gate=gate))
        h.w.start()
        h.send("listen")
        h.until_ev("listening")
        h.feed(pcm(0.5))
        gate.set()
        h.until(lambda: h.engine.fed == SECOND // 2 - (SECOND // 2) % vw.CHUNK)

    def test_backlog_over_the_cap_is_lost_and_said(self):
        gate = threading.Event()
        h = self.harness(engine=FakeEngine(gate=gate))
        h.w.buf = vw.AudioBuffer(cap=SECOND)
        h.w.start(listen=True)
        h.feed(pcm(1.5))
        gate.set()
        ready = h.until_ev("ready")
        self.assertEqual(ready["lost_s"], 0.5)
        self.assertEqual(ready["backlog_s"], 1.0)
        h.send("stop")
        self.assertEqual(h.until_ev("idle")["lost_s"], 0.5)


class LifecycleTest(WorkerTest):
    def test_keep_warm_then_unload(self):
        h = self.harness(idle=300.0)
        h.ready()
        h.send("listen")
        h.until_ev("listening")
        h.feed(pcm(0.5))
        h.clock.now += 1000                     # no unload while a session is open
        h.step(2, wait=0)
        self.assertIsNone(h.w.exit_code)
        h.send("stop")
        h.until_ev("idle")
        h.clock.now += 299.9
        h.step(2, wait=0)
        self.assertIsNone(h.w.exit_code)
        h.clock.now += 0.1
        h.step(2, wait=0)
        self.assertEqual(h.w.exit_code, vw.EXIT_OK)
        self.assertEqual(h.events[-1], {"ev": "unloaded", "reason": "idle"})

    def test_idle_counts_from_ready(self):
        gate = threading.Event()
        h = self.harness(engine=FakeEngine(gate=gate), idle=300.0)
        h.w.start()
        h.clock.now += 1000                     # a slow load is not idle time
        gate.set()
        h.until_ev("ready")
        h.step(2, wait=0)
        self.assertIsNone(h.w.exit_code)
        self.assertAlmostEqual(h.w.timeout(), 300.0, delta=1e-6)

    def test_quit(self):
        h = self.harness()
        h.ready(listen=True)
        h.send("quit")
        h.until(lambda: h.w.exit_code is not None)
        self.assertEqual(h.w.exit_code, vw.EXIT_OK)
        self.assertTrue(h.rec.closed and not h.rec.terminated)
        self.assertEqual(h.names()[-2:], ["mic_closed", "unloaded"])

    def test_end_of_input_exits(self):
        h = self.harness()
        h.ready(listen=True)
        h.app.shutdown(socket.SHUT_WR)
        h.until(lambda: h.w.exit_code is not None)
        self.assertEqual(h.w.exit_code, vw.EXIT_OK)
        self.assertTrue(h.rec.closed)
        self.assertNotIn("unloaded", h.names())

    def test_waits_without_spinning(self):
        h = self.harness()
        h.ready()
        self.assertGreater(h.w.timeout(), 1.0)
        h.send("listen")
        h.until_ev("listening")
        self.assertEqual(h.w.timeout(), vw.LISTEN_TICK)
        h.w.ready = False
        h.w._drop_mic()
        self.assertIsNone(h.w.timeout())         # loading, nothing to watch: sleep


class ProtocolTest(WorkerTest):
    def test_garbage_is_a_protocol_error_that_never_echoes(self):
        h = self.harness()
        h.ready()
        for line in (b"not json", b"[1, 2]", b'{"cmd": "rm -rf"}', b'{"cmd": "listen", "argv": ["sh"]}',
                     b'{"cmd": ["listen"]}', b'{"cmd": "listen"', b"\xff\xfe", b'"secreta"'):
            h.app.sendall(line + b"\n")
        h.app.sendall(b"\n   \n")             # blank lines are ignored
        h.until(lambda: len(h.of("error")) >= 8)
        h.step(3)
        self.assertEqual(h.of("error"), [{"ev": "error", "code": "protocol", "msg": "bad command"}] * 8)
        self.assertEqual(h.recorders, [])
        h.send("listen")
        h.until_ev("listening")                 # still answering

    def test_oversized_line(self):
        h = self.harness()
        h.ready()
        h.app.sendall(b"x" * (3 * vw.MAX_LINE) + b'{"cmd":"listen"}\n')
        h.send("flush")
        h.until_ev("final")
        self.assertEqual(h.of("error"), [{"ev": "error", "code": "protocol", "msg": "command too long"}])
        self.assertEqual(h.recorders, [])        # the listen inside the long line was not obeyed

    def test_line_at_the_limit(self):
        h = self.harness()
        h.ready()
        cmd = b'{"cmd":"flush"}'
        h.app.sendall(cmd + b" " * (vw.MAX_LINE - len(cmd)) + b"\n")
        h.until_ev("final")
        self.assertEqual(h.of("error"), [])

    def test_commands_split_across_reads(self):
        h = self.harness()
        h.ready()
        h.app.sendall(b'{"cmd":')
        h.step(3)
        h.app.sendall(b'"flush"}\n{"cmd":"stop"}\n')
        h.until_ev("idle")
        self.assertEqual(h.names()[-2:], ["final", "idle"])

    def test_events_are_single_compact_lines(self):
        h = self.harness(engine=FakeEngine(endpoint=SECOND))
        h.ready(listen=True)
        h.feed(pcm(1.0))
        self.assertTrue(h.of("final"))           # Harness.out checks one line per event


class AudioBufferTest(unittest.TestCase):
    def test_take_in_samples(self):
        b = vw.AudioBuffer(cap=100)
        b.append(b"\x01\x02\x03")
        self.assertEqual(b.size(), 2)
        self.assertEqual(b.take(4000), b"\x01\x02")
        b.append(b"\x04")
        self.assertEqual(b.size(), 2)
        self.assertEqual(b.take(2), b"\x03\x04")
        self.assertEqual((b.start, b.end, b.size()), (4, 4, 0))

    def test_cap_drops_the_oldest_whole_samples(self):
        b = vw.AudioBuffer(cap=10)
        b.append(bytes(range(9)))
        b.append(bytes(range(9, 14)))
        self.assertEqual(b.lost, 4)
        self.assertEqual(b.take(100), bytes(range(4, 14)))

    def test_long_runs_stay_small(self):
        b = vw.AudioBuffer()
        for _ in range(200):
            b.append(bytes(4000))
            b.take(4000)
        self.assertLessEqual(len(b.data), vw.READ_SIZE + 4000)
        self.assertEqual(b.start, 800000)

    def test_reset(self):
        b = vw.AudioBuffer(cap=4)
        b.append(bytes(9))
        b.reset()
        self.assertEqual((b.start, b.end, b.lost, b.size()), (0, 0, 0, 0))


class LevelTest(unittest.TestCase):
    def test_levels(self):
        self.assertEqual(vw.level_of(0), 0)
        self.assertEqual(vw.level_of(1.0), 0)               # PipeWire's quiet floor
        self.assertEqual(vw.level_of(32767), vw.LEVELS)
        levels = [vw.level_of(r) for r in (30, 100, 300, 1000, 3000, 10000)]
        self.assertEqual(levels, sorted(levels))
        self.assertTrue(all(0 <= x <= vw.LEVELS for x in levels))


class VoskEngineTest(unittest.TestCase):
    """The Vosk engine over a fake vosklib."""

    class Rec:
        def __init__(self, model, rate, words=False):
            self.args = (model, rate, words)
            self.results = []
            self.closed = False

        def accept(self, data):
            return True

        def result(self):
            return self.results.pop(0)

        def partial(self):
            return {"partial": " hola "}

        def final(self):
            return {"text": "una dos", "result": [{"conf": 0.55555, "word": "una"}, {"conf": 1, "word": "dos"}]}

        def close(self):
            self.closed = True

    def test_load_and_phrases(self):
        made = {}
        fake = mock.Mock()
        fake.VoskError = vw.vosklib.VoskError
        fake.Lib.side_effect = lambda path: made.setdefault("lib", ("lib", path))
        fake.Model.side_effect = lambda lib, path: made.setdefault("model", ("model", lib, path))
        fake.Recognizer.side_effect = lambda model, rate, words=False: made.setdefault(
            "rec", self.Rec(model, rate, words))
        with mock.patch.object(vw, "vosklib", fake):
            e = vw.make_vosk(mock.Mock(lib="/usr/lib/airkeys-zero/libvosk.so", model="/m/es"))
            self.assertEqual(e.name, "vosk")
            e.load()
            s = e.session()
        self.assertEqual(made["model"], ("model", ("lib", "/usr/lib/airkeys-zero/libvosk.so"), "/m/es"))
        self.assertEqual(made["rec"].args, (made["model"], 16000, True))
        rec = made["rec"]
        rec.results = [{"text": " hola mundo ", "result": [{"conf": 0.9}, {"conf": 0.4}]},
                       {"text": "hola", "result": [{"conf": 0.9}, {"conf": 0.4}]},   # mismatch: no conf
                       {"partial": "x"}, {"text": 5}]
        self.assertTrue(s.accept(b"\0\0"))
        self.assertEqual(s.result(), ("hola mundo", [0.9, 0.4]))
        self.assertEqual(s.result(), ("hola", None))
        self.assertEqual(s.result(), ("", None))
        self.assertEqual(s.result(), ("", None))
        self.assertEqual(s.partial(), "hola")
        self.assertEqual(s.final(), ("una dos", [0.56, 1.0]))
        s.close()
        self.assertTrue(rec.closed)

    def test_vosk_errors_become_engine_errors(self):
        fake = mock.Mock()
        fake.VoskError = vw.vosklib.VoskError
        fake.Lib.side_effect = vw.vosklib.VoskError("cannot load libvosk: x")
        with mock.patch.object(vw, "vosklib", fake):
            with self.assertRaises(vw.EngineError) as cm:
                vw.VoskEngine("/l", "/m").load()
        self.assertIn("cannot load libvosk", str(cm.exception))


class MainTest(WorkerTest):
    def run_main(self, argv, commands=b"", engines=None, eof=True):
        app, app_end = socket.socketpair()
        self.addCleanup(app.close)
        self.addCleanup(app_end.close)
        app.sendall(commands)
        if eof:
            app.shutdown(socket.SHUT_WR)
        else:                           # end of input after 10 s, should the test fail
            timer = threading.Timer(10, lambda: app.shutdown(socket.SHUT_WR))
            timer.start()
            self.addCleanup(timer.cancel)
        lines = []
        patches = [mock.patch.object(vw, "harden", lambda: True),
                   mock.patch.object(vw, "Recorder", lambda: self.recorder)]
        if engines is not None:
            patches.append(mock.patch.object(vw, "ENGINES", engines))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        code = vw.main(argv, out=lines.append, app_in=SockReader(app_end))
        return code, [json.loads(x) for x in lines]

    def setUp(self):
        super().setUp()
        self.recorder = FakeRecorder()
        self.addCleanup(lambda: (self.recorder.close(), self.recorder.feed_end.close()))

    def test_version_mismatch(self):
        for argv in (["--model", "/m", "--proto", "2"], ["--model", "/m", "--new-option"],
                     ["--model", "/m", "--engine", "other"]):
            code, events = self.run_main(argv)
            self.assertEqual(code, vw.EXIT_VERSION)
            self.assertEqual(events[0]["ev"], "hello")
            self.assertEqual(events[0]["proto"], 1)
            self.assertEqual(events[1]["code"], "version")

    def test_usage(self):
        code, events = self.run_main([])
        self.assertEqual((code, events), (vw.EXIT_USAGE, []))

    def test_relative_paths_refused(self):
        for argv in (["--model", "models/es"], ["--model", "/m", "--lib", "libvosk.so"]):
            code, events = self.run_main(argv)
            self.assertEqual(code, vw.EXIT_ENGINE)
            self.assertEqual(events[1]["code"], "engine")

    def test_full_run(self):
        engine = FakeEngine()
        code, events = self.run_main(["--model", "/m", "--idle", "300"], b'{"cmd":"quit"}\n',
                                     engines={"vosk": lambda a: engine})
        self.assertEqual(code, vw.EXIT_OK)
        names = [e["ev"] for e in events]
        # The quit may come before or after the (instant) load: both are right.
        self.assertIn(names, (["hello", "loading", "ready", "unloaded"], ["hello", "loading", "unloaded"]))
        self.assertEqual(events[-1], {"ev": "unloaded", "reason": "quit"})

    def test_internal_error_names_type_and_place_only(self):
        engine = FakeEngine()
        engine.accept_error = RuntimeError(SECRET)
        self.recorder.feed(pcm(1.0))
        code, events = self.run_main(["--model", "/m", "--listen"], b"",
                                     engines={"vosk": lambda a: engine}, eof=False)
        self.assertEqual(code, vw.EXIT_ENGINE)
        err = [e for e in events if e["ev"] == "error"][-1]
        self.assertTrue(err["msg"].startswith("internal error (RuntimeError at test_voice_worker.py:"), err)
        self.assertIn("RuntimeError at test_voice_worker.py:", self.stderr.getvalue())
        self.assertTrue(self.recorder.closed)


class RecorderTest(unittest.TestCase):
    def test_fixed_pipewire_argv(self):
        self.assertEqual(vw.PW_RECORD, ("/usr/bin/pw-record", "--rate", "16000", "--channels", "1",
                                        "--format", "s16", "--raw", "-"))
        self.assertEqual(vw.Recorder().argv, vw.PW_RECORD)

    def test_missing_binary(self):
        with self.assertRaises(vw.MicError) as cm:
            vw.Recorder(("/nonexistent/pw-record",) + vw.PW_RECORD[1:]).start()
        self.assertEqual(str(cm.exception), "pw-record is not installed")

    @unittest.skipUnless(LINUX, "pipes, F_SETPIPE_SZ and FIONREAD")
    def test_real_pipe(self):
        script = "import sys,time\nsys.stdout.buffer.write(bytes(8000));sys.stdout.flush();time.sleep(30)"
        rec = vw.Recorder((sys.executable, "-c", script))
        rec.start()
        try:
            deadline = time.monotonic() + 5
            while rec.pending() < 8000 and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(rec.pending(), 8000)
            self.assertEqual(rec.read(65536), bytes(8000))
            self.assertIsNone(rec.read(65536))            # non-blocking
            with open("/proc/sys/fs/pipe-max-size") as f:
                if int(f.read()) >= vw.PIPE_SIZE:
                    import fcntl
                    self.assertEqual(fcntl.fcntl(rec.fileno(), fcntl.F_GETPIPE_SZ), vw.PIPE_SIZE)
            with open("/proc/%d/status" % rec.proc.pid) as f:
                self.assertIn("NoNewPrivs:\t0", f.read())  # inherits only what the worker set
        finally:
            rec.close()
        self.assertIsNotNone(rec.proc.returncode)


class LauncherTest(unittest.TestCase):
    def setUp(self):
        with open(LAUNCHER, "rb") as f:
            self.raw = f.read()
        self.text = self.raw.decode("utf-8")

    def test_shape(self):
        self.assertTrue(self.text.startswith("#!/usr/bin/python3 -IB\n"))
        self.assertNotIn(b"\r\n", self.raw)
        compile(self.text, LAUNCHER, "exec")
        self.assertIn('sys.path.insert(0, "/usr/lib/airkeys-zero")', self.text)
        self.assertIn("from airkeys.voice_worker import main", self.text)
        self.assertIn("os._exit(main())", self.text)

    def test_clean_environment(self):
        """Runs the launcher's environment lines on a dirty environment."""
        head = self.text.split("sys.dont_write_bytecode")[0]
        dirty = {"PATH": "/tmp/evil", "LD_PRELOAD": "/tmp/x.so", "PYTHONPATH": "/tmp",
                 "XDG_RUNTIME_DIR": "/run/user/1000", "HOME": "relative/home", "LANG": "es_ES.UTF-8"}
        with mock.patch.dict(os.environ, dirty, clear=True):
            exec(compile(head, LAUNCHER, "exec"), {"__name__": "launcher"})
            env = dict(os.environ)
        self.assertEqual(env, {"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8",
                               "XDG_RUNTIME_DIR": "/run/user/1000"})


@unittest.skipUnless(LINUX, "prctl, /proc and process groups")
class LinuxProcessTest(unittest.TestCase):
    """The real process: hardening, and death with the app."""

    def python(self, code):
        return [sys.executable, "-I", "-c", "import sys; sys.path.insert(0, %r)\n" % ROOT + code]

    def test_harden(self):
        code = textwrap.dedent("""
            import ctypes, json, os, resource
            from airkeys import voice_worker as vw
            ok = vw.harden()
            libc = ctypes.CDLL("libc.so.6")
            print(json.dumps({"ok": ok, "nice": os.nice(0),
                              "batch": os.sched_getscheduler(0) == os.SCHED_BATCH,
                              "oom": open("/proc/self/oom_score_adj").read().strip(),
                              "core": resource.getrlimit(resource.RLIMIT_CORE),
                              "dumpable": libc.prctl(3, 0, 0, 0, 0),
                              "nnp": libc.prctl(39, 0, 0, 0, 0)}))
        """)
        out = json.loads(subprocess.run(self.python(code), stdout=subprocess.PIPE, check=True,
                                        timeout=30).stdout)
        self.assertEqual(out, {"ok": True, "nice": max(out["nice"], vw.NICE), "batch": True, "oom": "1000",
                               "core": [0, 0], "dumpable": 0, "nnp": 1})

    def test_dies_with_the_app_while_loading(self):
        """kill -9 of the app while the model loads: the worker (PDEATHSIG,
        default SIGTERM) and pw-record (PDEATHSIG SIGKILL) are gone within 1 s."""
        worker = textwrap.dedent("""
            import threading
            from airkeys import voice_worker as vw
            class Slow(vw.Engine):
                name = "slow"
                def load(self):
                    threading.Event().wait()        # a model that never finishes loading
            vw.harden()
            feeder = (sys.executable, "-c", "import sys,time\\nwhile True:\\n"
                      " sys.stdout.buffer.write(bytes(3200)); sys.stdout.flush(); time.sleep(0.1)")
            w = vw.Worker(Slow(), lambda: vw.Recorder(feeder), vw.FdReader(0), vw.fd_writer(1))
            sys.exit(w.run(listen=True))
        """)
        app = textwrap.dedent("""
            import subprocess, time
            w = subprocess.Popen([sys.executable, "-I", "-c", %r], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE)
            for line in w.stdout:
                if b'"listening"' in line:
                    break
            print(w.pid, flush=True)
            time.sleep(60)
        """) % ("import sys; sys.path.insert(0, %r)\n" % ROOT + worker)
        parent = subprocess.Popen(self.python(app), stdout=subprocess.PIPE)
        try:
            wpid = int(parent.stdout.readline())
            deadline = time.monotonic() + 5
            children = []
            while not children and time.monotonic() < deadline:
                children = [p for p in self.pids() if self.ppid(p) == wpid]
                time.sleep(0.05)
            self.assertEqual(len(children), 1)
            rpid = children[0]
            self.assertTrue(self.alive(wpid) and self.alive(rpid))
            os.kill(parent.pid, signal.SIGKILL)
            parent.wait()
            deadline = time.monotonic() + 1.0
            while (self.alive(wpid) or self.alive(rpid)) and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertFalse(self.alive(wpid), "the worker outlived the app")
            self.assertFalse(self.alive(rpid), "pw-record outlived the worker")
        finally:
            if parent.poll() is None:
                parent.kill()
                parent.wait()
            parent.stdout.close()

    @staticmethod
    def pids():
        return [int(p) for p in os.listdir("/proc") if p.isdigit()]

    @staticmethod
    def stat(pid):
        try:
            with open("/proc/%d/stat" % pid) as f:
                return f.read().rsplit(")", 1)[1].split()
        except OSError:
            return None

    def ppid(self, pid):
        st = self.stat(pid)
        return int(st[1]) if st else None

    def alive(self, pid):
        st = self.stat(pid)
        return st is not None and st[0] not in ("Z", "X")


if __name__ == "__main__":
    unittest.main()
