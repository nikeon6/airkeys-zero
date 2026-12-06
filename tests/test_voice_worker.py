"""The voice worker (voice_worker): its JSON-lines protocol and lifecycle,
driven step by step with a fake engine, a fake recorder and a fake clock.
The app's pipe and the recorder's pipe are socket pairs, so this runs on
Windows too. On Linux it also checks the real recorder plumbing, the
process hardening (nice, SCHED_BATCH, oom_score_adj, no core dumps) and
that the worker and its recorder die within a second of the app being
killed, even while the model is still loading. Nothing here opens a
microphone or loads libvosk."""

import array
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
    0.25 s; final() returns the words of what came since the last phrase.
    Like VoskSession, it is between phrases right at an endpoint only."""

    def __init__(self, engine):
        self.engine = engine
        self.since = 0
        self.closed = False
        self.endpoint = False

    def accept(self, data):
        assert not self.closed and len(data) % 2 == 0 and data
        if self.engine.accept_error:
            raise self.engine.accept_error
        self.engine.fed += len(data)
        self.engine.chunks.append(len(data))
        self.since += len(data)
        self.endpoint = bool(self.engine.endpoint) and self.since >= self.engine.endpoint
        return self.endpoint

    def between_phrases(self):
        return self.endpoint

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
        self.assertEqual(set(idle), {"ev", "reason", "rss_mb", "hwm_mb", "lost_s"})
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

    def test_never_renewed_in_the_middle_of_a_phrase(self):
        # The cap is checked after every chunk, but a Vosk-like session is
        # only renewed right at an endpoint: a phrase in progress is never cut.
        with mock.patch.object(vw, "SESSION_CAP_S", 2.0):
            h = self.listening(engine=FakeEngine(endpoint=3 * SECOND))
            h.feed(pcm(2.5))                    # over the cap, no endpoint yet
            self.assertEqual(len(h.engine.sessions), 1)
            h.feed(pcm(0.5))                    # 3 s: the endpoint
            self.assertEqual(len(h.engine.sessions), 2)
            self.assertEqual(len(h.of("final")), 1)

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
        self.assertTrue(s.between_phrases())                # right at the endpoint
        self.assertEqual(s.carry(), b"")
        self.assertEqual(s.result(), ("hola mundo", [0.9, 0.4]))
        self.assertEqual(s.result(), ("hola", None))
        self.assertEqual(s.result(), ("", None))
        self.assertEqual(s.result(), ("", None))
        self.assertEqual(s.partial(), "hola")
        self.assertEqual(s.final(), ("una dos", [0.56, 1.0]))
        rec.accept = lambda data: False
        self.assertFalse(s.accept(b"\0\0"))
        self.assertFalse(s.between_phrases())               # a phrase may be going on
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


class FakeMoonshine:
    """moonshinelib.Stream's stand-in for MoonshineSession: each stream's
    transcribe() plays the next transcript of `passes` (lists of (id,
    complete, text)); after stop() it plays the next of `flushes`, or else
    the last transcript with every line complete. `cost` is how many seconds
    of the harness's fake clock each pass takes."""

    def __init__(self, passes=(), flushes=(), clock=None, cost=0.0):
        self.passes, self.flushes = list(passes), list(flushes)
        self.clock, self.cost = clock, cost
        self.streams = []
        self.create_error = self.transcribe_error = None
        self.during_pass = None             # called inside each pass

    def Stream(self, transcriber):
        if self.create_error:
            raise self.create_error
        s = FakeStream(self, transcriber)
        self.streams.append(s)
        return s

    @property
    def stream(self):
        return self.streams[-1]

    def total_passes(self):
        return sum(s.passes for s in self.streams)


class FakeStream:
    def __init__(self, ms, transcriber):
        self.ms, self.transcriber = ms, transcriber
        self.added = self.passes = 0
        self.data = bytearray()             # everything added, in order
        self.stopped = self.closed = False
        self.last = []

    def add(self, pcm):
        assert not (self.closed or self.stopped) and len(pcm) % 2 == 0
        self.added += len(pcm)
        self.data += pcm

    def transcribe(self):
        assert not self.closed
        self.passes += 1
        if self.ms.clock is not None:
            self.ms.clock.now += self.ms.cost
        if self.ms.during_pass:
            self.ms.during_pass()
        if self.ms.transcribe_error:
            raise self.ms.transcribe_error
        if self.stopped:
            lines = self.ms.flushes.pop(0) if self.ms.flushes else [(i, True, t) for i, _, t in self.last]
        else:
            lines = self.ms.passes.pop(0) if self.ms.passes else self.last
        self.last = list(lines)
        return list(lines)

    def stop(self):
        self.stopped = True

    def close(self):
        self.closed = True


class MoonshineCase(WorkerTest):
    def moonshine(self, **kw):
        ms = FakeMoonshine(**kw)
        patcher = mock.patch.object(vw.moonshinelib, "Stream", ms.Stream)
        patcher.start()
        self.addCleanup(patcher.stop)
        return ms


class PlainTextTest(unittest.TestCase):
    def test_moonshines_punctuation_goes(self):
        for text, want in [
                ("hola, esto es una prueba de dictado por voz.", "hola esto es una prueba de dictado por voz"),
                ("¿Qué tal? ¡bien!", "qué tal bien"),
                ("Vale.", "vale"),
                ("uno; dos: tres… cuatro... cinco!", "uno dos tres cuatro cinco"),
                ("hola,adiós", "hola adiós"),
                ("  hola   mundo ", "hola mundo"),
                (".", ""), ("¿?", ""), ("", "")]:
            self.assertEqual(vw.plain_text(text), want, text)

    def test_between_two_digits_it_stays(self):
        for text, want in [
                ("Son las 9:30.", "son las 9:30"),
                ("3.5 kilos y 1,000 euros.", "3.5 kilos y 1,000 euros"),
                ("1.234.567,89", "1.234.567,89"),
                ("1, 2, 3.", "1 2 3"),
                ("A las 12: vale", "a las 12 vale"),
                (":30 y 5.", "30 y 5")]:
            self.assertEqual(vw.plain_text(text), want, text)

    def test_only_the_sentences_capital_goes(self):
        for text, want in [
                ("El camión llegó tarde.", "el camión llegó tarde"),
                ("Íñigo vino con Lucía.", "íñigo vino con Lucía"),    # dictation.py capitalises starts
                ("I think so.", "i think so"),                       # dictation.py makes it "I"
                ("Don't stop.", "don't stop"),                       # an apostrophe is not punctuation
                ("USB y AirKeys.", "USB y AirKeys"),
                ("M5Stack es pequeño.", "M5Stack es pequeño"),
                ("AirKeys funciona", "AirKeys funciona"),
                ("9 de marzo", "9 de marzo"),
                # Only the line's first letter: a capital inside it may be a name.
                ("Hola. Lucía vino. Muy bien.", "hola Lucía vino Muy bien"),
                # The first letter, also after an opening quote, bracket or dash.
                ('"Vale", dijo.', '"vale" dijo'),
                ("«Vale», dijo.", "«vale» dijo"),
                ("(Vale) dijo.", "(vale) dijo"),
                ("-Vale, dijo.", "-vale dijo"),
                ('"¿Qué?", dijo.', '"qué" dijo'),
                ("«USB» funciona.", "«USB» funciona"),
                # Marks alone before it (a dialogue dash, a spaced quote).
                ("- ¿Qué?", "- qué"),
                ("— Hola, dijo.", "— hola dijo"),
                ("« Vale », dijo.", "« vale » dijo"),
                ("- USB vale.", "- USB vale"),
                ("- ¿?", "-")]:
            self.assertEqual(vw.plain_text(text), want, text)

    def test_no_quote_is_left_alone(self):
        # A mark next to a quote or bracket that stays goes without a space:
        # never a quote cut off from its word.
        for text, want in [
                ('"Okay," he said.', '"okay" he said'),
                ('"Vale...", dijo', '"vale" dijo'),
                ('Dijo: "hola".', 'dijo "hola"'),
                ("(sí).", "(sí)"),
                ("dogs', and cats", "dogs' and cats"),
                ('hola,"adiós"', 'hola "adiós"'),            # between words: still a space
                ('hola",dijo', 'hola" dijo'),
                ('Dijo "¿qué?" y se fue.', 'dijo "qué" y se fue'),
                ("cuatro...cinco", "cuatro cinco")]:
            self.assertEqual(vw.plain_text(text), want, text)


class MoonshineSessionTest(MoonshineCase):
    """MoonshineSession over a fake stream: passes, line ids, the flush."""

    def session(self, **kw):
        ms = self.moonshine(**kw)
        return vw.MoonshineSession("T"), ms

    def test_a_pass_every_second_of_audio(self):
        s, ms = self.session(passes=[[(1, False, "Hola")]] * 3)
        for _ in range(7):
            self.assertEqual(s.accept(pcm(0.125)), 0)
        self.assertEqual(ms.total_passes(), 0)              # adding only buffers
        self.assertEqual(s.pending_bytes(), int(0.875 * SECOND))
        self.assertFalse(s.between_phrases())
        self.assertEqual(s.accept(pcm(0.125)), 0)
        self.assertEqual(ms.total_passes(), 1)
        self.assertEqual(s.pending_bytes(), 0)
        self.assertEqual(s.partial(), "hola")
        self.assertEqual(ms.stream.transcriber, "T")
        s.accept(pcm(0.6))
        s.accept(pcm(0.4))
        self.assertEqual(ms.total_passes(), 2)              # by audio, not by calls

    def test_a_longer_step_from_the_app(self):
        ms = self.moonshine(passes=[[(1, False, "Hola")]] * 3)
        s = vw.MoonshineSession("T", step=2.0)
        for _ in range(15):
            self.assertEqual(s.accept(pcm(0.125)), 0)
        self.assertEqual(ms.total_passes(), 0)
        self.assertEqual(s.pending_bytes(), int(1.875 * SECOND))
        s.accept(pcm(0.125))
        self.assertEqual(ms.total_passes(), 1)
        self.assertEqual(s.pending_bytes(), 0)

    def passes(self, s, ms, seconds, chunk=0.125):
        """Feeds `seconds` of audio in chunks, telling the session before
        each how much waits after it (as the worker does): the audio each
        pass took, in s."""
        sizes = []
        ms.during_pass = lambda: sizes.append(s.held / SECOND)
        n = int(round(seconds / chunk))
        for k in range(n):
            s.backlog(int((n - k - 1) * chunk * SECOND))
            s.accept(pcm(chunk))
        return sizes

    def test_catch_up_passes_while_behind(self):
        # 5 s waiting: two passes of CATCHUP_MAX_S, then the step again as
        # soon as less than a step waits besides the pass.
        s, ms = self.session()
        self.assertEqual(self.passes(s, ms, 5.0), [2.0, 2.0, 1.0])
        self.assertEqual(s.pending_bytes(), 0)
        # Keeping up (nothing waits): exactly the step.
        sizes = []
        ms.during_pass = lambda: sizes.append(s.held / SECOND)
        for _ in range(16):
            s.backlog(0)
            s.accept(pcm(0.125))
        self.assertEqual(sizes, [1.0, 1.0])
        # 1.5 s waiting: one pass of all of it, decided as it is gathered.
        s, ms = self.session()
        self.assertEqual(self.passes(s, ms, 1.5), [1.5])
        # Less than a step besides the first chunk: the step.
        s, ms = self.session()
        self.assertEqual(self.passes(s, ms, 1.0), [1.0])
        # Exactly a step besides it is behind already: all of it, in one.
        s, ms = self.session()
        self.assertEqual(self.passes(s, ms, 1.125), [1.125])
        self.assertEqual(s.pending_bytes(), 0)
        # More piling up while one is gathered makes it longer, up to the cap.
        s, ms = self.session()
        sizes = []
        ms.during_pass = lambda: sizes.append(s.held / SECOND)
        for k in range(24):
            s.backlog(0 if k < 4 else 8 * SECOND)
            s.accept(pcm(0.125))
        self.assertEqual(sizes, [2.0])

    def test_a_renewals_lead_counts_in_the_first_catch_up_pass(self):
        # The quiet pass a renewal hands over may be a whole catch-up pass:
        # still behind, the new session's first pass takes only what is left
        # of CATCHUP_MAX_S besides it, never less than the step (lead and
        # pass together, 4 s, could outlast the app's stop deadline). The
        # passes after it are whole again.
        step, cap = vw.MOONSHINE_STEP_S, vw.CATCHUP_MAX_S
        for lead_s, want in ((2.0, [3.0, 2.0, 2.0, 1.0]), (1.0, [2.0, 2.0, 2.0, 1.0]),
                             (0.5, [2.0, 2.0, 2.0])):
            ms = self.moonshine()
            lead = bytes([7, 0]) * int(lead_s * vw.RATE)
            s = vw.MoonshineSession("T", lead)
            decoded, n = [], 48             # s of audio each pass decodes; 6 s behind
            ms.during_pass = lambda: decoded.append(
                (ms.stream.added - sum(decoded) * SECOND) / SECOND)
            for k in range(n):
                s.backlog(int((n - k - 1) * 0.125 * SECOND))
                s.accept(pcm(0.125))
            self.assertEqual(decoded, want, lead_s)
            # Never over max(step, CATCHUP_MAX_S) beyond the default lead (a step).
            self.assertLessEqual(decoded[0], step + max(step, cap), lead_s)
            self.assertEqual(bytes(ms.stream.data[:len(lead)]), lead)

    def test_catch_up_is_never_shorter_than_the_step(self):
        for step, want in ((2.0, [2.0, 2.0, 2.0]), (3.0, [3.0, 3.0])):
            ms = self.moonshine()
            s = vw.MoonshineSession("T", step=step)
            self.assertEqual(self.passes(s, ms, 6.0), want, step)

    def test_lines_are_told_apart_by_id(self):
        s, ms = self.session(passes=[
            [(10, False, "Hola esto")],
            [(10, True, "Hola, esto es."), (11, False, "Otra")],
            [(10, True, "Hola, esto es."), (11, True, "Otra cosa."), (12, True, "Y más."), (13, False, "")],
            [(10, True, "Hola, esto es."), (11, True, "Otra cosa."), (12, True, "Y más."), (13, False, "ya")]])
        self.assertEqual(s.accept(pcm(1.0)), 0)
        self.assertEqual(s.partial(), "hola esto")
        self.assertEqual(s.accept(pcm(1.0)), 1)
        self.assertEqual(s.result(), ("hola esto es", None))
        self.assertEqual(s.partial(), "otra")
        self.assertEqual(s.accept(pcm(1.0)), 2)             # two at once: both, in order
        self.assertEqual([s.result(), s.result()], [("otra cosa", None), ("y más", None)])
        self.assertEqual(s.partial(), "")
        self.assertFalse(s.between_phrases())               # line 13 has begun, with no text yet
        self.assertEqual(s.accept(pcm(1.0)), 0)             # completed lines are never given twice
        self.assertEqual(s.partial(), "ya")
        self.assertEqual(s.result(), ("", None))

    def test_lines_that_end_with_no_text_are_skipped(self):
        s, ms = self.session(passes=[[(1, False, "eh")], [(1, True, ""), (2, True, "¿?"), (3, True, "Sí.")]])
        s.accept(pcm(1.0))
        self.assertEqual(s.accept(pcm(1.0)), 1)
        self.assertEqual(s.result(), ("sí", None))
        self.assertEqual(s.partial(), "")
        self.assertFalse(s.between_phrases())               # lines just ended
        self.assertEqual(s.accept(pcm(1.0)), 0)
        self.assertTrue(s.between_phrases())                # a quiet pass

    def test_between_phrases_only_after_a_quiet_pass(self):
        # Moonshine's VAD shows a line only 0.5-0.7 s after its speech
        # began: the pass that ends one may already hold the next one's
        # first syllables, with no line for them yet.
        s, ms = self.session(passes=[
            [(1, False, "Vale")],
            [(1, True, "Vale.")],                           # ended: not quiet
            [(1, True, "Vale."), (2, True, "")],            # an empty line ended: not quiet
            [(1, True, "Vale."), (2, True, "")]])           # nothing ended, nothing going
        for k, quiet in enumerate((False, False, False, True), 1):
            s.accept(bytes([k, 0]) * (SECOND // 2))
            self.assertEqual(s.between_phrases(), quiet, k)
        self.assertEqual(s.carry(), bytes([4, 0]) * (SECOND // 2))     # the quiet pass's audio
        s.accept(pcm(0.125))
        self.assertFalse(s.between_phrases())               # audio waits for the next pass
        # A session that takes over hears that audio first; it is not lag.
        lead = bytes([7, 0]) * 800
        s2 = vw.MoonshineSession("T", lead)
        s2.accept(pcm(0.125))
        self.assertEqual(bytes(ms.stream.data), lead + pcm(0.125))
        self.assertEqual(s2.pending_bytes(), int(0.125 * SECOND))

    def test_finish_completes_the_line_in_progress(self):
        s, ms = self.session(passes=[[(1, True, "Uno."), (2, False, "do")]],
                             flushes=[[(1, True, "Uno."), (2, True, "Dos."), (3, True, "Tres.")]])
        self.assertEqual(s.accept(pcm(1.0)), 1)
        self.assertEqual(s.result(), ("uno", None))
        s.accept(pcm(0.5))
        first = ms.stream
        self.assertEqual(s.finish(), [("dos", None), ("tres", None)])
        self.assertTrue(first.stopped and first.closed)
        self.assertEqual(first.passes, 2)                   # the flush is one more pass, after stop
        self.assertEqual((s.partial(), s.pending_bytes(), s.carry()), ("", 0, b""))
        self.assertFalse(s.between_phrases())               # (renewing waits for a quiet pass)
        ms.passes = [[(1, False, "nuevo")]]
        s.accept(pcm(1.0))                                  # a fresh stream: its ids are its own
        self.assertIsNot(ms.stream, first)
        self.assertEqual(s.partial(), "nuevo")

    def test_finish_with_nothing_new(self):
        s, ms = self.session()
        self.assertEqual(s.finish(), [("", None)])          # never empty: the flush's final
        self.assertEqual(ms.streams, [])                    # no stream for no audio
        ms.passes = [[(1, True, "Hola.")]]
        s.accept(pcm(1.0))
        s.result()
        self.assertEqual(s.finish(), [("", None)])
        self.assertTrue(ms.stream.closed)

    def test_finish_decodes_a_renewals_lead(self):
        # A session renewed at a quiet pass and finished before any more
        # audio came (a stop or a flush right after it): all it has is the
        # lead, that pass's audio, which may hold the onset of a last word
        # no line was open for yet. finish() decodes it, never drops it.
        ms = self.moonshine(flushes=[[(1, True, "Punto.")]])
        lead = bytes([7, 0]) * (SECOND // 2)
        s = vw.MoonshineSession("T", lead)
        self.assertEqual(s.finish(), [("punto", None)])
        self.assertEqual(len(ms.streams), 1)
        self.assertEqual(bytes(ms.stream.data), lead)
        self.assertTrue(ms.stream.stopped and ms.stream.closed)
        self.assertEqual(ms.stream.passes, 1)
        # Once: the next audio starts a fresh stream, without it.
        self.assertEqual(s.finish(), [("", None)])
        s.accept(pcm(0.125))
        self.assertEqual(len(ms.streams), 2)
        self.assertEqual(bytes(ms.stream.data), pcm(0.125))
        # A lead finish() cannot open a stream for is an engine error, and gone.
        ms.create_error = vw.moonshinelib.MoonshineError("moonshine_create_stream failed")
        s = vw.MoonshineSession("T", lead)
        with self.assertRaises(vw.EngineError):
            s.finish()
        self.assertEqual((s.lead, s.stream), (b"", None))

    def test_a_line_left_open_at_finish_is_still_the_last_phrase(self):
        # Stream.stop() makes the next pass complete every line. Were the
        # library to leave the last one open, its words were heard all the
        # same: the last phrase, after the lines that ended, given out once.
        s, ms = self.session(passes=[[(1, False, "uno")]],
                             flushes=[[(1, True, "Uno."), (2, False, "Dos")],
                                      [(1, True, "Tres."), (2, False, "")]])
        s.accept(pcm(1.0))
        self.assertEqual(s.finish(), [("uno", None), ("dos", None)])
        self.assertEqual(s.partial(), "")
        self.assertEqual(s.finish(), [("", None)])
        # A line left open with no text is nothing.
        s.accept(pcm(0.5))
        self.assertEqual(s.finish(), [("tres", None)])

    def test_final_joins_what_finish_ends(self):
        s, ms = self.session(flushes=[[(1, True, "Uno."), (2, True, ""), (3, True, "Dos.")]])
        s.accept(pcm(0.5))
        self.assertEqual(s.final(), ("uno dos", None))

    def test_errors_free_the_stream_and_say_no_text(self):
        s, ms = self.session(passes=[[(1, False, "frase secreta")]])
        s.accept(pcm(1.0))
        ms.transcribe_error = vw.moonshinelib.MoonshineError("moonshine_transcribe_stream failed")
        with self.assertRaises(vw.EngineError) as cm:
            s.accept(pcm(1.0))
        self.assertEqual(str(cm.exception), "moonshine_transcribe_stream failed")
        self.assertTrue(ms.stream.closed)
        self.assertIsNone(s.stream)
        self.assertEqual(s.partial(), "")
        s2, ms2 = vw.MoonshineSession("T"), ms
        ms2.transcribe_error = None
        s2.accept(pcm(0.5))
        ms2.transcribe_error = vw.moonshinelib.MoonshineError("moonshine_transcribe_stream failed")
        with self.assertRaises(vw.EngineError):
            s2.finish()                                     # the flush fails: freed too
        self.assertTrue(ms2.stream.closed)
        ms.create_error = vw.moonshinelib.MoonshineError("moonshine_create_stream failed")
        with self.assertRaises(vw.EngineError):
            vw.MoonshineSession("T").accept(pcm(0.1))

    def test_close_frees_the_stream(self):
        s, ms = self.session()
        s.accept(pcm(0.3))
        s.close()
        s.close()
        self.assertTrue(ms.stream.closed)
        self.assertEqual(s.pending_bytes(), 0)


class MoonshineEngineTest(unittest.TestCase):
    def test_load_and_sessions(self):
        fake = mock.Mock()
        fake.MoonshineError = vw.moonshinelib.MoonshineError
        fake.Lib.side_effect = lambda path: ("lib", path)
        fake.Transcriber.side_effect = lambda lib, path, options: ("transcriber", lib, path)
        with mock.patch.object(vw, "moonshinelib", fake):
            e = vw.ENGINES["moonshine"](mock.Mock(lib=vw.LIBS["moonshine"], model="/m/es"))
            self.assertEqual(e.name, "moonshine")
            e.load()
            s = e.session()
        self.assertEqual(vw.LIBS["moonshine"], "/usr/lib/airkeys-zero/moonshine/libmoonshine.so")
        self.assertEqual(e.transcriber, ("transcriber", ("lib", vw.LIBS["moonshine"]), "/m/es"))
        self.assertIsInstance(s, vw.MoonshineSession)
        self.assertIs(s.transcriber, e.transcriber)

    def test_the_trial_longest_line_is_a_fixed_option(self):
        # vad_max_segment_duration, an option libmoonshine 0.1.6 knows
        # (moonshine-c-api.cpp): only one of VAD_MAX_CHOICES, as its number.
        self.assertEqual(vw.VAD_MAX_CHOICES, (8, 10, 15))
        self.assertEqual(vw.MoonshineEngine("/l", "/m").options(), vw.moonshinelib.OPTIONS)
        for vad, extra in ((8, ("vad_max_segment_duration", "8")),
                           (15, ("vad_max_segment_duration", "15")),
                           (12, None), ("10", None), (10.5, None), (True, None)):
            options = vw.MoonshineEngine("/l", "/m", vad_max=vad).options()
            want = vw.moonshinelib.OPTIONS + ((extra,) if extra else ())
            self.assertEqual(options, want, vad)
        fake = mock.Mock()
        fake.MoonshineError = vw.moonshinelib.MoonshineError
        fake.OPTIONS = vw.moonshinelib.OPTIONS
        with mock.patch.object(vw, "moonshinelib", fake):
            e = vw.ENGINES["moonshine"](mock.Mock(lib="/l", model="/m", step=None, vad_max=10))
            e.load()
        self.assertEqual(fake.Transcriber.call_args[0][2][-1], ("vad_max_segment_duration", "10"))

    def test_the_engine_gives_its_sessions_the_step(self):
        fake = mock.Mock()
        fake.MoonshineError = vw.moonshinelib.MoonshineError
        with mock.patch.object(vw, "moonshinelib", fake):
            for step in (None, 2.0):
                e = vw.ENGINES["moonshine"](mock.Mock(lib="/l", model="/m", step=step))
                e.load()
                self.assertEqual((e.step, e.session().step, e.session(b"x").step), (step,) * 3)

    def test_errors_become_engine_errors(self):
        for where in ("Lib", "Transcriber"):
            fake = mock.Mock()
            fake.MoonshineError = vw.moonshinelib.MoonshineError
            failure = vw.moonshinelib.MoonshineError("the speech model could not be loaded")
            getattr(fake, where).side_effect = failure
            with mock.patch.object(vw, "moonshinelib", fake):
                with self.assertRaises(vw.EngineError) as cm:
                    vw.MoonshineEngine("/l", "/m").load()
            self.assertEqual(str(cm.exception), "the speech model could not be loaded")


class MoonshineEngineFake(FakeEngine):
    """FakeEngine with real MoonshineSessions (over a FakeMoonshine)."""

    name = "moonshine"

    def session(self, lead=b""):
        if self.session_error:
            raise self.session_error
        s = vw.MoonshineSession("T", lead)
        self.sessions.append(s)
        return s


class MoonshineWorkerTest(MoonshineCase):
    """The worker driving a batch engine: several lines per pass, the flush,
    the stop, the lag, renewing only between phrases, and turns that end
    after a long pass."""

    def listening(self, ms_kw=None, **kw):
        h = self.harness(engine=MoonshineEngineFake(**kw))
        ms = self.moonshine(clock=h.clock, **(ms_kw or {}))
        h.ready()
        h.send("listen")
        h.until_ev("listening")
        return h, ms

    def test_several_lines_of_one_pass_are_finals_in_order(self):
        h, ms = self.listening({"passes": [[(1, True, "Uno, dos."), (2, True, "Tres."), (3, False, "cua")]]})
        h.feed(pcm(1.0))
        self.assertEqual(h.of("final"), [{"ev": "final", "text": "uno dos"}, {"ev": "final", "text": "tres"}])
        h.clock.now += vw.PARTIAL_EVERY
        h.step(2, wait=0)
        self.assertEqual(h.of("partial")[-1]["text"], "cua")

    def test_flush_gives_the_lines_it_ended_then_its_own_final(self):
        h, ms = self.listening({"flushes": [[(1, True, "Uno."), (2, True, "Dos.")]]})
        h.feed(pcm(0.5))
        h.send("flush")
        h.until(lambda: len(h.of("final")) >= 2)
        self.assertEqual(h.of("final"), [{"ev": "final", "text": "uno"},
                                         {"ev": "final", "text": "dos", "flush": True}])
        self.assertTrue(ms.stream.closed)
        h.feed(pcm(1.0))                                    # keeps listening, on a fresh stream
        self.assertEqual(len(ms.streams), 2)
        self.assertNotIn("idle", h.names())

    def test_flush_with_nothing_new_is_one_empty_final(self):
        h, ms = self.listening({"passes": [[(1, True, "Uno.")]]})
        h.feed(pcm(1.0))
        h.send("flush")
        h.until(lambda: len(h.of("final")) >= 2)
        self.assertEqual(h.of("final")[-1], {"ev": "final", "text": "", "flush": True})

    def test_stop_types_every_line_it_ends(self):
        h, ms = self.listening({"flushes": [[(1, True, "Uno."), (2, True, ""), (3, True, "Dos.")]]})
        h.feed(pcm(0.5))
        h.send("stop")
        h.until_ev("idle")
        self.assertEqual(h.names()[-4:], ["mic_closed", "final", "final", "idle"])
        self.assertEqual([e["text"] for e in h.of("final")], ["uno", "dos"])
        self.assertTrue(ms.stream.stopped and ms.stream.closed)

    def test_a_line_left_open_at_a_flush_or_stop_is_typed_once_in_order(self):
        h, ms = self.listening({"passes": [[(1, True, "Uno."), (2, False, "dos")],
                                           [(1, True, "Cuatro."), (2, False, "cinco")]],
                                "flushes": [[(1, True, "Uno."), (2, False, "Dos tres.")],
                                            [(1, True, "Cuatro."), (2, False, "Cinco seis")]]})
        h.feed(pcm(1.0))
        h.send("flush")
        h.until_ev("final", 2)
        self.assertEqual(h.of("final"), [{"ev": "final", "text": "uno"},
                                         {"ev": "final", "text": "dos tres", "flush": True}])
        h.feed(pcm(1.0))                                    # a fresh stream: never "dos tres" again
        h.send("stop")
        h.until_ev("idle")
        self.assertEqual([e["text"] for e in h.of("final")], ["uno", "dos tres", "cuatro", "cinco seis"])
        self.assertEqual(h.names()[-3:], ["mic_closed", "final", "idle"])

    def test_lag_counts_the_audio_waiting_for_the_next_pass(self):
        h, ms = self.listening()
        h.feed(pcm(0.75))
        self.assertEqual(h.w.buf.size(), 0)                 # all of it is in the stream
        h.clock.now += vw.AUDIO_EVERY
        h.step(2, wait=0)
        self.assertEqual(h.of("audio")[-1]["lag_s"], 0.75)
        h.feed(pcm(0.25))                                   # the pass
        h.clock.now += vw.AUDIO_EVERY
        h.step(2, wait=0)
        self.assertEqual(h.of("audio")[-1]["lag_s"], 0.0)

    def test_renewed_after_the_cap_only_between_phrases(self):
        with mock.patch.object(vw, "SESSION_CAP_S", 2.0):
            h, ms = self.listening({"passes": [
                [(1, False, "uno")],
                [(1, True, "Uno."), (2, False, "dos")],     # 2 s, an endpoint, but line 2 has begun
                [(1, True, "Uno."), (2, True, "Dos.")]]})   # 3 s: it ends
            h.feed(pcm(2.0))
            self.assertEqual([e["text"] for e in h.of("final")], ["uno"])
            self.assertEqual(len(h.engine.sessions), 1)     # renewing would lose "dos"
            h.feed(pcm(1.0))
            self.assertEqual([e["text"] for e in h.of("final")], ["uno", "dos"])
            self.assertEqual(len(h.engine.sessions), 1)     # (the next may have begun unseen)
            h.feed(pcm(1.0))                                # 4 s: a quiet pass
            self.assertEqual(len(h.engine.sessions), 2)
            self.assertTrue(ms.streams[0].closed)

    def test_renewed_only_after_a_quiet_pass_with_its_audio(self):
        # The pass that ends a line, with none in progress, may hold the next
        # phrase's onset with no line for it yet (Moonshine's VAD opens one
        # 0.5-0.7 s after the speech began). Renewed there, the real library
        # typed "dicho" for "hecho" on the user's recording.
        with mock.patch.object(vw, "SESSION_CAP_S", 2.0):
            h, ms = self.listening({"passes": [
                [(1, False, "uno")],
                [(1, True, "Uno.")],                        # 2 s: over the cap, nothing going
                [(1, True, "Uno."), (2, False, "dos")],     # the next line shows only now
                [(1, True, "Uno."), (2, True, "Dos.")],     # 4 s: it ends
                [(1, True, "Uno."), (2, True, "Dos.")]]})   # 5 s: a quiet pass
            h.feed(pcm(2.0, amplitude=300))
            self.assertEqual([e["text"] for e in h.of("final")], ["uno"])
            self.assertEqual(len(h.engine.sessions), 1)     # not at the pass that ended "uno"
            h.feed(pcm(2.0, amplitude=300))
            self.assertEqual([e["text"] for e in h.of("final")], ["uno", "dos"])
            self.assertEqual(len(h.engine.sessions), 1)
            h.feed(pcm(1.0, amplitude=300))
            self.assertEqual(len(h.engine.sessions), 2)
            old = ms.streams[0]
            self.assertTrue(old.closed)
            h.feed(pcm(0.5, amplitude=300))
            new = ms.streams[1]
            # The quiet pass's second first (an onset in it is heard whole),
            # then the new audio; nothing is given out twice.
            self.assertEqual(len(new.data), SECOND + SECOND // 2)
            self.assertEqual(bytes(new.data[:SECOND]), bytes(old.data[-SECOND:]))
            self.assertEqual(h.w.session.pending_bytes(), SECOND // 2)
            self.assertEqual([e["text"] for e in h.of("final")], ["uno", "dos"])

    def renewed(self, flush_lines):
        """Listening with SESSION_CAP_S at 2 s (patched by the caller): a
        line ends at 2 s, and the pass at 3 s is quiet, so the session is
        renewed there with that second as its lead. flush_lines: what the
        pass after a stream's stop() gives."""
        h, ms = self.listening({"passes": [
            [(1, False, "uno")],
            [(1, True, "Uno.")],                            # 2 s: over the cap, a line ended
            [(1, True, "Uno.")]],                           # 3 s: quiet
            "flushes": [flush_lines]})
        h.feed(pcm(3.0, amplitude=300))
        self.assertEqual([e["text"] for e in h.of("final")], ["uno"])
        self.assertEqual(len(h.engine.sessions), 2)
        self.assertEqual(len(ms.streams), 1)               # the lead waits for audio to come
        return h, ms

    def test_a_stop_right_after_a_renewal_decodes_its_lead(self):
        # Renewed at a quiet pass, then stopped with nothing more heard: the
        # new session holds only the lead, which may have the onset of a
        # last word (a "punto" said as the keys were pressed) no line was
        # open for yet. The stop decodes it, on a stream of its own.
        with mock.patch.object(vw, "SESSION_CAP_S", 2.0):
            h, ms = self.renewed([(1, True, "Punto.")])
            h.send("stop")
            h.until_ev("idle")
            self.assertEqual([e["text"] for e in h.of("final")], ["uno", "punto"])
            self.assertEqual(h.names()[-3:], ["mic_closed", "final", "idle"])
            old, new = ms.streams
            self.assertEqual(bytes(new.data), bytes(old.data[-SECOND:]))
            self.assertTrue(new.stopped and new.closed)

    def test_a_flush_right_after_a_renewal_ends_its_lead_first(self):
        # The same with a flush: the lead's words are its final, not typed
        # after it once more audio came.
        with mock.patch.object(vw, "SESSION_CAP_S", 2.0):
            h, ms = self.renewed([(1, True, "Punto.")])
            h.send("flush")
            h.until_ev("final", 2)
            self.assertEqual(h.of("final")[1], {"ev": "final", "text": "punto", "flush": True})
            h.feed(pcm(1.0, amplitude=300))
            self.assertEqual(len(ms.streams), 3)            # a fresh stream, without the lead
            self.assertEqual(len(ms.stream.data), SECOND)
            self.assertEqual([e["text"] for e in h.of("final")], ["uno", "punto"])

    def held_then(self, h, cmd, seconds):
        """`seconds` of audio read from the microphone while the decoder is
        held (as while a long pass runs), then `cmd`, then decoding again."""
        h.w.ready = False
        h.rec.feed(pcm(seconds, amplitude=300))
        h.until(lambda: h.w.buf.size() == int(seconds * SECOND))
        h.send(cmd)
        h.until(lambda: h.w.finishing or h.w.flushes)
        h.w.ready = True

    def test_never_renewed_while_finishing(self):
        # The stop's last pass is quiet, over the cap: no fresh session
        # there. It would only decode that pass again, at the moment its
        # text is awaited, in a session about to end anyway. The words that
        # pass began come from the stop's own pass, on the same stream:
        # once, after the lines before them.
        with mock.patch.object(vw, "SESSION_CAP_S", 2.0):
            h, ms = self.listening({"passes": [
                [(1, False, "uno")],
                [(1, True, "Uno.")],                        # 2 s: over the cap, a line ended
                [(1, True, "Uno.")]],                       # 3 s, the stop's last: quiet
                "flushes": [[(1, True, "Uno."), (2, True, "Punto.")]]})
            h.feed(pcm(2.0, amplitude=300))
            self.held_then(h, "stop", 1.0)
            h.until_ev("idle")
            self.assertEqual([e["text"] for e in h.of("final")], ["uno", "punto"])
            self.assertEqual(len(h.engine.sessions), 1)
            self.assertEqual(len(ms.streams), 1)
            self.assertEqual(len(ms.stream.data), 3 * SECOND)
            self.assertTrue(ms.stream.stopped and ms.stream.closed)

    def test_never_renewed_before_a_pending_flush(self):
        # Likewise up to a flush (it ends the stream itself); once it is
        # answered, the next quiet pass renews the session, as ever.
        with mock.patch.object(vw, "SESSION_CAP_S", 2.0):
            h, ms = self.listening({"passes": [
                [(1, False, "uno")],
                [(1, True, "Uno.")],
                [(1, True, "Uno.")]],                       # 3 s, the flush's last: quiet
                "flushes": [[(1, True, "Uno."), (2, True, "Punto.")]]})
            h.feed(pcm(2.0, amplitude=300))
            self.held_then(h, "flush", 1.0)
            h.until_ev("final", 2)
            self.assertEqual(h.of("final"), [{"ev": "final", "text": "uno"},
                                             {"ev": "final", "text": "punto", "flush": True}])
            self.assertEqual(len(h.engine.sessions), 1)
            h.feed(pcm(1.0, amplitude=300))                 # a quiet pass, still over the cap
            self.assertEqual(len(h.engine.sessions), 2)

    def test_catching_up_on_the_loads_backlog(self):
        # 5 s heard while the model loaded: 2 s passes, then 1 s ones once
        # caught up, also for what comes after.
        gate = threading.Event()
        h = self.harness(engine=MoonshineEngineFake(gate=gate))
        ms = self.moonshine(clock=h.clock)
        sizes = []
        ms.during_pass = lambda: sizes.append(h.w.session.held / SECOND)
        h.w.start(listen=True)
        h.feed(pcm(5.0))
        gate.set()
        h.until(lambda: h.w.ready and h.w.buf.size() == 0 and len(sizes) >= 3)
        self.assertEqual(sizes, [2.0, 2.0, 1.0])
        h.feed(pcm(2.0))
        self.assertEqual(sizes, [2.0, 2.0, 1.0, 1.0, 1.0])

    def test_renewed_while_behind_the_first_pass_stays_short(self):
        # A quiet 2 s catch-up pass renews the session and is its lead; the
        # new session, still behind, decodes it with a step of new audio
        # (3 s), not with another 2 s catch-up pass (4 s with no event).
        with mock.patch.object(vw, "SESSION_CAP_S", 2.0):
            gate = threading.Event()
            h = self.harness(engine=MoonshineEngineFake(gate=gate))
            ms = self.moonshine(clock=h.clock)
            decoded = []                    # (stream, s of audio in it) at each pass
            ms.during_pass = lambda: decoded.append((len(ms.streams), ms.stream.added / SECOND))
            h.w.start(listen=True)
            h.feed(pcm(8.0))
            gate.set()
            h.until(lambda: h.w.ready and h.w.buf.size() == 0 and len(decoded) >= 4)
            self.assertEqual(decoded[0], (1, 2.0))
            self.assertEqual(decoded[1], (2, 3.0))     # the 2 s lead and a 1 s step
            step, cap = vw.MOONSHINE_STEP_S, vw.CATCHUP_MAX_S
            self.assertLessEqual(decoded[1][1], step + max(step, cap))

    def test_a_flush_while_catching_up_decodes_up_to_it(self):
        gate = threading.Event()
        h = self.harness(engine=MoonshineEngineFake(gate=gate))
        ms = self.moonshine(clock=h.clock, flushes=[[(1, True, "Uno."), (2, True, "Dos.")]])
        h.w.start(listen=True)
        h.feed(pcm(3.0))
        h.send("flush")
        h.until(lambda: h.w.flushes)
        gate.set()
        h.until_ev("final", 2)
        self.assertEqual(h.of("final"), [{"ev": "final", "text": "uno"},
                                         {"ev": "final", "text": "dos", "flush": True}])
        self.assertEqual(len(ms.streams[0].data), 3 * SECOND)  # all of it, then finished
        self.assertTrue(ms.streams[0].stopped and ms.streams[0].closed)

    def test_a_long_pass_ends_the_turn(self):
        # Passes every 2 chunks that take 0.8 s each: without the time
        # slice one turn (DECODE_STEP chunks) would run two of them. (No
        # catch-up passes here: they are tested on their own.)
        with mock.patch.object(vw, "MOONSHINE_STEP_S", 0.25), \
                mock.patch.object(vw, "CATCHUP_MAX_S", 0.25):
            gate = threading.Event()
            h = self.harness(engine=MoonshineEngineFake(gate=gate))
            ms = self.moonshine(clock=h.clock, cost=0.8)
            h.w.start(listen=True)
            h.feed(pcm(2.0))
            gate.set()
            h.until_ev("ready")
            ms.passes, n = [], ms.total_passes()
            for _ in range(3):
                h.w._decode()
                self.assertEqual(ms.total_passes(), n + 1)
                n += 1

    def test_commands_are_answered_between_passes(self):
        with mock.patch.object(vw, "MOONSHINE_STEP_S", 0.25):
            gate = threading.Event()
            h = self.harness(engine=MoonshineEngineFake(gate=gate))
            ms = self.moonshine(clock=h.clock, cost=0.8)
            h.w.start(listen=True)
            h.feed(pcm(4.0))
            ms.during_pass = lambda: ms.total_passes() == 1 and h.send("cancel")
            gate.set()
            h.until_ev("idle")
            self.assertEqual(h.of("idle")[0]["reason"], "cancel")
            self.assertEqual(ms.total_passes(), 1)          # the backlog's other 15 passes never ran

    def test_the_stops_last_pass_waits_a_turn(self):
        h, ms = self.listening()
        ms.cost = 0.8
        h.feed(pcm(0.875))
        h.w.ready = False                                   # hold the decoder while the stop comes
        h.rec.feed(pcm(0.125))
        h.send("stop")
        h.until_ev("mic_closed")
        h.w.ready = True
        h.w.tick()                                          # the last chunk: a 0.8 s pass
        self.assertEqual(ms.total_passes(), 1)
        self.assertNotIn("idle", h.names())                 # its flush pass is the next turn's
        self.assertEqual(h.w.timeout(), 0.0)
        h.w.tick()
        self.assertEqual(ms.total_passes(), 2)
        self.assertEqual(h.names()[-1], "idle")


class AgcTest(unittest.TestCase):
    """The microphone gain: up on speech, never on silence, x1..x16, no
    clipping, in small steps."""

    @staticmethod
    def tone(seconds, amplitude, period=40):
        """A square-ish wave of `amplitude` (speech-like peaks), as array('h')."""
        n = int(seconds * vw.RATE)
        return array.array("h", (amplitude if (i // (period // 2)) % 2 else -amplitude for i in range(n)))

    @staticmethod
    def run_agc(agc, samples, piece=vw.AGC_FRAME):
        """Feeds `samples` in reads of `piece`: (output, the gain after each read)."""
        out, gains = array.array("h"), []
        for i in range(0, len(samples), piece):
            out.extend(agc.process(samples[i:i + piece]))
            gains.append(agc.gain)
        return out, gains

    def test_rises_on_speech_toward_the_target(self):
        agc = vw.Agc()
        self.assertEqual(agc.gain, vw.AGC_START_GAIN)
        out, gains = self.run_agc(agc, self.tone(0.5, 2000))
        self.assertGreater(gains[-1], vw.AGC_START_GAIN)
        # at most AGC_RISE_DB_S: +6 dB in half a second
        self.assertLessEqual(gains[-1], vw.AGC_START_GAIN * 10 ** (vw.AGC_RISE_DB_S * 0.5 / 20) + 1e-9)
        out, gains = self.run_agc(agc, self.tone(3.0, 2000))
        self.assertAlmostEqual(gains[-1], vw.AGC_TARGET / 2000, places=6)     # peaks at -6 dBFS
        self.assertEqual(max(out[-3200:]), int(2000 * gains[-1]))

    def test_holds_on_silence_and_room_noise(self):
        agc = vw.Agc()
        for amplitude in (0, 3, 60, vw.AGC_FLOOR - 1):      # PipeWire's quiet floor .. -50 dBFS
            self.run_agc(agc, self.tone(5.0, amplitude))
            self.assertEqual(agc.gain, vw.AGC_START_GAIN, amplitude)
        self.run_agc(agc, self.tone(3.0, 2000))             # speech sets it ...
        speech = agc.gain
        self.assertAlmostEqual(speech, vw.AGC_TARGET / 2000, places=6)
        out, gains = self.run_agc(agc, self.tone(10.0, 50))     # ... and a pause keeps it
        self.assertEqual(set(gains), {speech})
        self.assertEqual(max(out), int(50 * speech))

    def test_clamped_to_x1_x16(self):
        agc = vw.Agc()
        self.run_agc(agc, self.tone(4.0, 150))              # -47 dBFS speech wants x109
        self.assertEqual(agc.gain, vw.AGC_MAX_GAIN)
        loud = self.tone(3.0, 30000)                        # wants x0.55
        out, _ = self.run_agc(agc, loud)
        self.assertEqual(agc.gain, 1.0)
        self.assertEqual(out[-6400:], loud[-6400:])         # x1 is the audio unchanged

    def test_never_clips_or_wraps(self):
        agc = vw.Agc()
        self.run_agc(agc, self.tone(4.0, 300))
        self.assertEqual(agc.gain, vw.AGC_MAX_GAIN)
        burst = array.array("h", [20000, -20000] * 800)     # a slammed door, at x16
        out = agc.process(burst)                            # (an int16 overflow would raise here)
        self.assertEqual(len(out), len(burst))
        self.assertEqual(max(out[:vw.AGC_FRAME]), 32767)    # just what fits: no clipping
        self.assertEqual(min(out[:vw.AGC_FRAME]), -32767)
        self.assertTrue(all((a > 0) == (b > 0) for a, b in zip(burst, out)))   # no wrap-around
        self.assertLess(max(out[vw.AGC_FRAME:]), 32767)     # the attack is instant, then it falls
        full = array.array("h", [32767, -32768] * 800)      # full scale: x1, untouched
        self.assertEqual(agc.process(full), full)
        self.assertEqual(agc.gain, 1.0)

    def test_steps_are_small(self):
        agc = vw.Agc()
        frame = vw.AGC_FRAME
        up = 10 ** (vw.AGC_RISE_DB_S / 20 * frame / vw.RATE)
        down = 10 ** (vw.AGC_FALL_DB_S / 20 * frame / vw.RATE)
        _, gains = self.run_agc(agc, self.tone(4.0, 300))
        _, falling = self.run_agc(agc, self.tone(3.0, 1500))     # louder, but no frame would clip
        steps = [b / a for a, b in zip([vw.AGC_START_GAIN] + gains + falling, gains + falling)]
        self.assertLessEqual(max(steps), up + 1e-9)         # +0.24 dB a frame at most
        self.assertGreaterEqual(min(steps), 1 / down - 1e-9)    # -0.6 dB
        self.assertAlmostEqual(agc.gain, vw.AGC_TARGET / 1500, places=6)

    def test_restart_forgets_the_window_and_keeps_the_gain(self):
        agc = vw.Agc()
        self.run_agc(agc, self.tone(3.0, 2000))
        speech = agc.gain
        agc.restart()
        self.assertEqual((agc.gain, agc.fill, max(agc.slots)), (speech, 0, 0))
        agc.process(self.tone(0.02, 20000))                 # a click pulls it down ...
        self.assertLess(agc.gain, vw.AGC_START_GAIN)
        agc.restart()                                       # ... the next dictation starts from x4
        self.assertEqual((agc.gain, max(agc.slots)), (vw.AGC_START_GAIN, 0))
        self.assertEqual(len(agc.slots), int(vw.AGC_WINDOW_S * vw.RATE) // vw.AGC_SLOT)

    def test_any_read_size(self):
        agc = vw.Agc()
        for piece in (1, 7, 319, 320, 321, 4000, 65536 // 2):
            samples = self.tone(0.5, 1000)
            out, _ = self.run_agc(agc, samples, piece)
            self.assertEqual(len(out), len(samples), piece)
        self.assertEqual(len(agc.process(array.array("h"))), 0)


class GainInTheWorkerTest(WorkerTest):
    def test_the_meter_shows_the_audio_after_the_gain(self):
        h = self.harness()
        h.ready()
        h.send("listen")
        h.until_ev("listening")
        quiet = pcm(3.0, amplitude=520)                     # speech peaks at -36 dBFS: 4 bars raw
        self.assertEqual(vw.level_of(520), 4)
        h.feed(quiet)
        h.clock.now += vw.AUDIO_EVERY
        h.step(2, wait=0)
        h.feed(pcm(0.5, amplitude=520))
        h.clock.now += vw.AUDIO_EVERY
        h.step(2, wait=0)
        self.assertEqual(h.w.agc.gain, vw.AGC_MAX_GAIN)
        self.assertEqual(h.of("audio")[-1]["level"], vw.level_of(520 * vw.AGC_MAX_GAIN))
        self.assertEqual(h.of("audio")[-1]["level"], 8)

    def test_a_click_at_the_stop_does_not_hold_down_the_next_dictation(self):
        # The window counts samples, not time: without a restart, the stop
        # key's click (in the recorder's last flush) would still be the
        # "recent peak" when the next dictation starts minutes later, and
        # its first words would reach the recognizer at x2 instead of x16.
        click = pcm(0.02, amplitude=8000) + pcm(0.2, amplitude=20)
        h = self.harness(recorder={"tail": click})
        h.ready()
        h.send("listen")
        h.until_ev("listening")
        h.feed(pcm(3.0, amplitude=580))                     # -35 dBFS speech: x16
        self.assertEqual(h.w.agc.gain, vw.AGC_MAX_GAIN)
        h.send("stop")
        h.until_ev("idle")
        self.assertLess(h.w.agc.gain, vw.AGC_START_GAIN)    # the click pulled it down
        h.clock.now += 120.0                                # minutes later, still warm
        h.send("listen")
        h.until_ev("listening", 2)
        h.feed(pcm(1.2, amplitude=580), piece=3200)
        # Back up as fast as a fresh worker's (x4 to x16 at 12 dB/s: 1 s).
        self.assertEqual(h.w.agc.gain, vw.AGC_MAX_GAIN)

    def test_the_recognizer_gets_whole_samples_after_the_gain(self):
        got = []

        class Keep(FakeSession):
            def accept(self, data):
                got.append(data)
                return super().accept(data)

        class Engine(FakeEngine):
            def session(self):
                s = Keep(self)
                self.sessions.append(s)
                return s

        h = self.harness(engine=Engine())
        h.ready()
        h.send("listen")
        h.until_ev("listening")
        raw = pcm(0.25, amplitude=50)                       # under AGC_FLOOR: the gain holds
        h.feed(raw[:1001])                                  # reads that split samples
        h.feed(raw[1001:4001])
        h.feed(raw[4001:])
        h.send("flush")
        h.until_ev("final")
        heard = b"".join(got)
        self.assertEqual(len(heard), len(raw))
        values = array.array("h")
        values.frombytes(heard)
        self.assertEqual(set(abs(v) for v in values), {int(50 * vw.AGC_START_GAIN)})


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
        patches = [mock.patch.object(vw, "harden", lambda **kw: self.hardened.append(kw) or True),
                   mock.patch.object(vw, "Recorder", lambda: self.recorder),
                   mock.patch.dict(os.environ)]     # (--ort-single sets a variable)
        if engines is not None:
            patches.append(mock.patch.object(vw, "ENGINES", engines))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        code = vw.main(argv, out=lines.append, app_in=SockReader(app_end))
        return code, [json.loads(x) for x in lines]

    def setUp(self):
        super().setUp()
        self.hardened = []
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

    def test_each_engine_its_own_library(self):
        seen = []

        def maker(name):
            def make(args):
                seen.append((name, args.lib, args.model))
                engine = FakeEngine()
                engine.name = name
                return engine
            return make

        engines = {"vosk": maker("vosk"), "moonshine": maker("moonshine")}
        for argv in (["--engine", "moonshine"], ["--engine", "vosk"], [],
                     ["--engine", "moonshine", "--lib", "/opt/x/libmoonshine.so"]):
            code, events = self.run_main(["--model", "/m"] + argv, b'{"cmd":"quit"}\n', engines=engines)
            self.assertEqual(code, vw.EXIT_OK)
            self.assertEqual(events[0]["engine"], seen[-1][0])      # hello names the engine asked for
        self.assertEqual(seen, [("moonshine", "/usr/lib/airkeys-zero/moonshine/libmoonshine.so", "/m"),
                                ("vosk", "/usr/lib/airkeys-zero/libvosk.so", "/m"),
                                ("vosk", "/usr/lib/airkeys-zero/libvosk.so", "/m"),
                                ("moonshine", "/opt/x/libmoonshine.so", "/m")])
        self.assertEqual(sorted(vw.ENGINES), ["moonshine", "vosk"])

    def test_the_step_reaches_moonshine_clamped(self):
        # --step (the app's trial file): Moonshine's pass, kept in STEP_RANGE;
        # an engine gets None when it is not given.
        seen = []

        def make(args):
            seen.append(args.step)
            engine = FakeEngine()
            engine.name = "moonshine"
            return engine

        for step, want in ((None, None), ("2", 2.0), ("2.5", 2.5), ("0.2", 1.0), ("9", 3.0),
                           ("nan", None), ("inf", None)):
            argv = ["--model", "/m", "--engine", "moonshine"]
            if step is not None:
                argv += ["--step", step]
            code, events = self.run_main(argv, b'{"cmd":"quit"}\n', engines={"moonshine": make})
            self.assertEqual(code, vw.EXIT_OK, step)
            self.assertEqual(seen[-1], want, step)
        code, events = self.run_main(["--model", "/m", "--step", "two"], b'{"cmd":"quit"}\n')
        self.assertEqual((code, events), (vw.EXIT_USAGE, []))

    def test_the_trial_flags_reach_moonshine_as_fixed_choices(self):
        # --vad-max: one of VAD_MAX_CHOICES, else none; --ort-single: the
        # fixed variable, set before the engine is even made (so before
        # the model loads), and only for Moonshine.
        seen = []

        def maker(name):
            def make(args):
                seen.append((name, args.vad_max, os.environ.get(vw.ORT_SINGLE_ENV)))
                engine = FakeEngine()
                engine.name = name
                return engine
            return make

        engines = {"vosk": maker("vosk"), "moonshine": maker("moonshine")}
        for engine, argv, want in (
                ("moonshine", [], ("moonshine", None, None)),
                ("moonshine", ["--vad-max", "10"], ("moonshine", 10, None)),
                ("moonshine", ["--vad-max", "12"], ("moonshine", None, None)),
                ("moonshine", ["--ort-single"], ("moonshine", None, "1")),
                ("vosk", ["--ort-single"], ("vosk", None, None))):
            with mock.patch.dict(os.environ):
                os.environ.pop(vw.ORT_SINGLE_ENV, None)
                code, events = self.run_main(["--model", "/m", "--engine", engine] + argv,
                                             b'{"cmd":"quit"}\n', engines=engines)
            self.assertEqual(code, vw.EXIT_OK, argv)
            self.assertEqual(seen[-1], want, (engine, argv))
        code, events = self.run_main(["--model", "/m", "--vad-max", "ten"], b'{"cmd":"quit"}\n')
        self.assertEqual((code, events), (vw.EXIT_USAGE, []))

    @unittest.skipUnless(LINUX, "harden() runs on Linux only")
    def test_the_scheduling_policy_reaches_harden(self):
        for argv, want in (([], "batch"), (["--sched", "other"], "other"),
                           (["--sched", "batch"], "batch"), (["--sched", "fifo"], "batch")):
            self.hardened.clear()
            code, events = self.run_main(["--model", "/m"] + argv, b'{"cmd":"quit"}\n',
                                         engines={"vosk": lambda a: FakeEngine()})
            self.assertEqual((code, self.hardened), (vw.EXIT_OK, [{"sched": want}]), argv)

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
        # The trial's SCHED_OTHER: nice 10 all the same.
        code = textwrap.dedent("""
            import json, os
            from airkeys import voice_worker as vw
            vw.harden(sched="other")
            print(json.dumps({"nice": os.nice(0),
                              "other": os.sched_getscheduler(0) == os.SCHED_OTHER}))
        """)
        out = json.loads(subprocess.run(self.python(code), stdout=subprocess.PIPE, check=True,
                                        timeout=30).stdout)
        self.assertEqual(out, {"nice": max(out["nice"], vw.NICE), "other": True})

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
