"""AirKeys Zero's voice worker: speech to text on the CardputerZero, offline.

The app starts it (/usr/lib/airkeys-zero/airkeys-zero-voice) only while voice
dictation is on and only from its main thread, and talks to it in JSON lines:

    airkeys-zero-voice --model DIR [--lib PATH] [--listen] [--idle 300]
                       [--proto 1] [--engine vosk|moonshine] [--step 1.0]
                       [--vad-max 8|10|15] [--ort-single] [--sched batch|other]

The app builds that argv itself: --engine, the engine's own library (--lib,
by default LIBS[engine]) and the installed model folder (--model). The rest
only for a trial on the device (the app's voice-tuning.json, voice.py), each
a fixed choice: --step (Moonshine's pass in s, STEP_RANGE: see
MOONSHINE_STEP_S), --vad-max (Moonshine's longest line in s, VAD_MAX_CHOICES),
--ort-single (ONNX Runtime on one thread, ORT_SINGLE_ENV) and --sched (the
scheduling policy, SCHED_POLICIES). A value outside its choices is ignored.

Commands, one per line on stdin (at most MAX_LINE bytes; exactly {"cmd": X}):

    listen   open the microphone and start a dictation (a "session")
    stop     close the microphone, type out the rest: final (if any), idle
    cancel   close the microphone at once and drop the rest: idle
    flush    decode what was heard so far and answer final{flush: true}
             (text may be ""), then keep listening
    quit     close everything and exit: unloaded{reason: "quit"}

Events, one per line on stdout ("ev" first):

    hello      {proto, version, engine}      always the first line (engine: --engine's)
    listening  {recorder}                    the microphone is open
    loading    {mem_available_mb}            the model starts loading
    ready      {load_s, rss_mb, hwm_mb, backlog_s, lost_s}   (hwm_mb: the peak RSS so far)
    audio      {level 0-8, lag_s}            every AUDIO_EVERY s while the mic is open
                                             (level: after the gain; lag_s: audio heard
                                             and not decoded yet, see Worker.lag; none
                                             while a Moonshine pass runs, 0.3-1 s at
                                             the default --step, longer with a longer one
                                             or while catching up: CATCHUP_MAX_S)
    partial    {text}                        at most every PARTIAL_EVERY s, only when it changed
                                             ("" when a phrase ended with no words)
    final      {text, conf?, flush?}         a finished phrase (conf: per word, 0-1)
    mic_closed {}                            the recorder is gone
    idle       {reason, rss_mb, hwm_mb, lost_s}   the session is over (stop|cancel|mic)
    unloaded   {reason}                      exiting (idle|quit)
    error      {code, msg}                   code: engine|mic|protocol|version (msg: why, in
                                             fixed words, for the app's log)

Order and promises:
- hello, then (with --listen) listening, then loading ... ready. The
  recorder starts before the model loads: what is said while it loads waits
  in memory (up to MAX_BACKLOG, ~32 s) and is decoded once it is ready.
- The model loads in a thread, so listen, stop, cancel, flush and quit are
  answered while it loads; stop and flush finish once it is ready.
- Decoding runs in the main thread in short turns (DECODE_STEP chunks, at
  most about DECODE_SLICE_S), with stdin and the microphone served between
  them: a command waits at most for one turn (with Moonshine, for the pass
  in progress: 0.3-1 s on the device at the default --step, up to about the
  step with a longer one, or CATCHUP_MAX_S while it is behind; the app's
  stop deadline grows with the longer of the two).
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
  works even while the engine is busy in its library).
- Exit codes: 0 done, 2 usage, 3 engine error, 4 protocol version. An engine
  that cannot start (its library refused, its model not loaded) always says
  why in an error before 3: only a worker that was killed (out of memory, the
  kernel kills it first) or that crashed in its library ends without a word.

Privacy: the audio only goes from pw-record's pipe into memory, through the
gain (Agc) and into the recognizer; nothing is written to disk, logged or
sent (Moonshine is loaded with its text logging and audio copies off, and
with no file to save its input to). Recognized text only goes to stdout, to
the app: error messages, stderr and exit codes never carry it.

The recognizer sits behind a small Engine interface (ENGINES), and the
protocol is the same for every engine:
- "vosk" (airkeys/vosklib.py, libvosk.so, the Vosk small models): light,
  about half of one core, decodes every 0.125 s chunk as it comes.
- "moonshine" (airkeys/moonshinelib.py, moonshine/libmoonshine.so and its
  ONNX Runtime, the Moonshine tiny streaming models): more accurate, about
  2.5 CPU-seconds per second of audio over the four cores, decodes in
  passes of MOONSHINE_STEP_S of audio, longer ones (up to CATCHUP_MAX_S)
  while it is behind (see MoonshineSession).
Both get the same microphone gain first (Agc), and their text goes out
unchanged except that Moonshine's own punctuation and sentence capitals are
taken out (plain_text): the app's spoken commands are the only source of
punctuation.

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
from airkeys import moonshinelib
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
# ... and at most about this long: a turn that ran over (a Moonshine pass,
# 0.3-1 s on the device) goes back to stdin and the microphone at once.
# Vosk's four chunks take 0.2-0.3 s there, so its turns never end early.
DECODE_SLICE_S = 0.5
MAX_LINE = 4096                     # bytes per command line
IDLE_S = 300.0                      # keep-warm after the last dictation
SESSION_CAP_S = 60.0                # a fresh recognizer between phrases after this much audio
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
# Each engine's library, vendored in the package (--lib's default).
LIBS = {"vosk": "/usr/lib/airkeys-zero/libvosk.so",
        "moonshine": "/usr/lib/airkeys-zero/moonshine/libmoonshine.so"}
# Moonshine decodes every this much audio (not wall clock). The device bench
# found 1.0 s best: at 0.5 s the lag grew, at 2 s the text came later.
MOONSHINE_STEP_S = 1.0
# --step: another pass for a trial on the device (the app's voice-tuning.json,
# see voice.read_tuning: the same range there), clamped to this. Never shorter
# than 1 s: a quiet pass must be longer than the 0.5-0.7 s Moonshine's VAD
# takes to show a line (see MoonshineSession). Longer: less CPU, later text.
STEP_RANGE = (1.0, 3.0)
# While it is behind (at least a step of audio waiting besides the pass), one
# pass takes up to this much audio, never less than the step: on the device a
# 2 s pass cost about 13 % less CPU per second of audio than 1 s ones, and
# while catching up nothing waits for its text anyway. Back to the step as
# soon as it has caught up. Within STEP_RANGE; the app's stop deadline and
# lag rules allow for a pass this long (voice.CATCHUP_MAX_S, the same number).
CATCHUP_MAX_S = 2.0
# --vad-max: Moonshine's longest line (its option vad_max_segment_duration,
# 15 s by default) for a trial: a shorter line bounds the cost of each pass on
# long speech, but a forced break can cut a word. Only these values.
VAD_MAX_CHOICES = (8, 10, 15)
# --ort-single: this variable, set to "1" before the model loads, makes
# libmoonshine 0.1.6 run ONNX Runtime on one thread (ort-utils.cpp,
# ort_maybe_force_single_thread): a trial to see how much CPU the thread
# pool spends waiting. Expected to fall behind.
ORT_SINGLE_ENV = "MOONSHINE_ORT_SINGLE_THREAD"
# --sched: the scheduling policy harden() sets, for a trial (nice 10 either
# way). SCHED_BATCH by default: under EEVDF a batch task never preempts on
# wakeup, which may cost a pass some time.
SCHED_POLICIES = ("batch", "other")
# Microphone gain (Agc), before the recognizer, for both engines. Through
# PipeWire speech peaks at about -35 dBFS on the device; a gain of about x12
# took Moonshine from WER 0.08 to 0.05 (Vosk unchanged). Calibrate on the device.
AGC_TARGET = 16422                  # speech peaks are aimed at -6 dBFS
AGC_MAX_GAIN = 16.0                 # x1 .. x16 (+24 dB)
AGC_START_GAIN = 4.0                # until speech is heard; a dictation starts at least here
AGC_WINDOW_S = 2.5                  # the recent peak: the loudest frame of this much audio
AGC_FLOOR = 100                     # a recent peak below this (-50 dBFS) is silence or
                                    # room noise: the gain holds, never rises
AGC_RISE_DB_S = 12.0                # how fast the gain may rise (dB per second of audio)
AGC_FALL_DB_S = 30.0                # and fall (a frame that would clip drops at once)
AGC_FRAME = 320                     # samples (20 ms) per gain step
AGC_SLOT = 1600                     # samples (0.1 s) per entry of the recent-peak window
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

    def session(self, lead=b""):
        """A new Session: one per dictation (and per SESSION_CAP_S of audio).
        lead: audio the session it takes over from heard last, which it
        must hear first (Session.carry())."""
        raise NotImplementedError


class Session:
    """One dictation's decoder. Phrases are (text, conf): conf is a list of
    per-word confidences (0-1) matching text.split(), or None."""

    def accept(self, pcm):
        """Feed S16_LE mono audio. Returns how many phrases ended (a bool is
        0 or 1; a batch engine can end several at once): call result() that
        many times, oldest first."""
        raise NotImplementedError

    def result(self):
        raise NotImplementedError

    def partial(self):
        """The text of the phrase in progress (str)."""
        raise NotImplementedError

    def final(self):
        """Decode everything fed so far and end the phrase."""
        raise NotImplementedError

    def finish(self):
        """final() for an engine that can end several phrases at once: the
        phrases that ended, oldest first, never empty; the last one is the
        phrase that was in progress ("" if none). The session goes on
        taking audio afterwards (a flush)."""
        return [self.final()]

    def pending_bytes(self):
        """Audio accepted but not decoded yet (a batch engine): it counts
        in the lag."""
        return 0

    def backlog(self, nbytes):
        """Told before each accept(): nbytes of audio wait after this one
        (a batch engine may take a longer pass while behind)."""

    def between_phrases(self):
        """True when a fresh session can take over now (handed carry()),
        losing no word and typing none twice. Asked after every accept()."""
        return False

    def carry(self):
        """The audio a session taking over must hear first (see
        MoonshineSession)."""
        return b""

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

    def session(self, lead=b""):
        # (Never a lead: a Vosk session is renewed right at an endpoint,
        # where its recognizer has taken every word, see VoskSession.)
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
        self.endpoint = False           # the last accept() ended a phrase

    def accept(self, pcm):
        try:
            self.endpoint = bool(self.rec.accept(pcm))
        except vosklib.VoskError as e:
            raise EngineError(str(e))
        return self.endpoint

    def between_phrases(self):
        # Right at an endpoint only: the next audio may already be a word.
        return self.endpoint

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


# Moonshine writes its own punctuation and sentence capitals ("vale.",
# "¿Qué tal?"). The app's spoken commands ("coma", "punto"...) must stay the
# only source of punctuation, and dictation.py capitalises sentence starts
# from what was typed before, so these go, except between two digits
# ("9:30", "3.5", "1,000").
MOONSHINE_STRIP = frozenset(".,;:!?¿¡…")


def _stripped(text, i):
    """Does plain_text take out text[i]?"""
    return text[i] in MOONSHINE_STRIP and not (0 < i < len(text) - 1 and text[i - 1].isdigit()
                                               and text[i + 1].isdigit())


def _kept_mark(ch):
    """A mark plain_text keeps: a quote, a bracket, a dash."""
    return not (ch.isalnum() or ch.isspace() or ch in MOONSHINE_STRIP)


def plain_text(text):
    """Moonshine's text as the app wants it: no punctuation of its own, and
    the first word with a letter or digit in lower case when its capital is
    only the sentence's ("Hola" -> "hola", '"Vale"' -> '"vale"', '- ¿Qué?' ->
    '- qué'; "USB", "AirKeys" and "M5Stack" keep theirs). dictation.py puts
    the capital back where a sentence starts."""
    out, i, n = [], 0, len(text)
    while i < n:
        if not _stripped(text, i):
            out.append(text[i])
            i += 1
            continue
        j = i
        while j < n and _stripped(text, j):
            j += 1
        # A run of marks is a space between words, but nothing where it
        # touches a quote or bracket that stays, on the side away from its
        # word: '"Okay," he said' is '"Okay" he said' and '"¿Qué?"' is
        # '"Qué"', never a quote left alone ('"Okay " he said').
        before = text[i - 1] if i else " "
        opens = i < 2 or text[i - 2].isspace()      # the mark before begins a word
        after = text[j] if j < n else " "
        beyond = text[j + 1] if j + 1 < n else " "
        if not ((_kept_mark(before) and (opens or not after.isalnum()))
                or (_kept_mark(after) and not beyond.isalnum())):
            out.append(" ")
        i = j
    words = "".join(out).split()
    for w, word in enumerate(words):
        k = 0
        while k < len(word) and not word[k].isalnum():      # after an opening quote
            k += 1
        if k == len(word):
            continue            # marks alone ('- ¿Qué?', '« Vale »'): the next word
        rest = word[k + 1:]
        if word[k].isupper() and rest == rest.lower():
            words[w] = word[:k] + word[k].lower() + rest
        break
    return " ".join(words)


class MoonshineEngine(Engine):
    name = "moonshine"

    def __init__(self, lib_path, model_path, step=None, vad_max=None):
        self.lib_path, self.model_path = lib_path, model_path
        self.step = step                # s of audio per pass; None: MOONSHINE_STEP_S
        self.vad_max = vad_max          # s, one of VAD_MAX_CHOICES; None: the library's
        self.lib = self.transcriber = None

    def options(self):
        """The load options: moonshinelib's, and the trial's longest line."""
        if self.vad_max in VAD_MAX_CHOICES:
            return moonshinelib.OPTIONS + (("vad_max_segment_duration", "%d" % self.vad_max),)
        return moonshinelib.OPTIONS

    def load(self):
        try:
            self.lib = moonshinelib.Lib(self.lib_path)
            self.transcriber = moonshinelib.Transcriber(self.lib, self.model_path, self.options())
        except moonshinelib.MoonshineError as e:
            raise EngineError(str(e))

    def session(self, lead=b""):
        return MoonshineSession(self.transcriber, lead, self.step)


class MoonshineSession(Session):
    """Moonshine decodes in passes: accept() only adds the audio to the
    stream, and every MOONSHINE_STEP_S of it runs a pass (transcribe_stream,
    0.3-1 s on the device). The lines of the transcript are told apart by
    id: the incomplete one (only the last can be) is the partial; a line
    that is complete and was not given out yet is a phrase, unless it ended
    with no text. Completed lines stay in every later transcript, so the
    ids given out are remembered for the stream's life.

    finish() stops the stream and runs one more pass, which completes the
    line in progress (Moonshine's own VAD had not closed it 1.3 s after the
    speech ended); a line still open after it is a phrase all the same. The
    stream is then freed, and the next audio starts a fresh one: a flush,
    like a stop, is a break in the audio.

    Renewal (SESSION_CAP_S) waits for a quiet pass: one that ended no line
    (not even an empty one) and had none in progress. A pass that just
    ended one is not enough: Moonshine's VAD shows a new line only 0.5-0.7
    s after its speech began (vad_window_duration 0.5 s, a look-behind of
    8192 samples), so the next phrase's first syllables may be in the
    stream with no line for them yet. Freed there, they were lost ("hecho"
    typed as "dicho" on the user's recording). The new session gets the
    quiet pass's audio first (carry()): it holds no part of a line already
    given out (the last one ended a pass earlier), and any onset in it is
    heard again from its start. That lead goes into the stream with the
    next audio, or, should the session finish first, into one finish()
    opens for it: never dropped. (The worker does not renew a session that
    is finishing or has a flush waiting, see Worker._accept.)

    While it is behind (the worker says how much audio waits after each
    chunk: backlog()), a pass takes more than the step, up to CATCHUP_MAX_S
    of audio: fewer, longer passes cost less CPU per second of audio, and
    nothing is waiting for their text sooner. Once less than a step waits,
    passes are the step again, so the text comes as soon as before."""

    def __init__(self, transcriber, lead=b"", step=None):
        self.transcriber = transcriber
        self.step = step                # s of audio per pass; None: MOONSHINE_STEP_S
        self.stream = None
        self.lead = lead                # added to the stream before any new audio
        self.led = 0                    # bytes of it in the stream, until the next pass
        self.held = 0                   # bytes added since the last pass
        self.waiting = 0                # bytes the worker holds after them (backlog())
        self.target = 0                 # bytes the pass being gathered takes (pass_bytes)
        self.batch = bytearray()        # ... those bytes, for carry()
        self.last = b""                 # the last pass's batch
        self.quiet = False              # the last pass ended no line and had none going
        self.given = set()              # ids of this stream's lines already given out
        self.ended = collections.deque()    # phrases ended, not taken by result() yet
        self.text = ""                  # the line in progress (plain_text)
        self.busy = False               # a line is in progress, with or without text

    def _open_stream(self):
        self.stream = moonshinelib.Stream(self.transcriber)
        if self.lead:
            # (Heard, and decoded, by the session before: not lag.)
            self.stream.add(self.lead)
            self.led, self.lead = len(self.lead), b""

    def accept(self, pcm):
        try:
            if self.stream is None:
                self._open_stream()
            self.stream.add(pcm)
            self.held += len(pcm)
            self.batch += pcm
            # (Decided as the pass is gathered: it may grow if more audio
            # piles up meanwhile, never shrink.)
            self.target = max(self.target, self.pass_bytes())
            if self.held < self.target:
                return 0
            return self._pass()
        except moonshinelib.MoonshineError as e:
            self.close()
            raise EngineError(str(e))

    def backlog(self, nbytes):
        self.waiting = nbytes

    def pass_bytes(self):
        """How much audio a pass takes, by what is held and what waits
        now: the step, or while at least a step waits besides it, all
        there is up to CATCHUP_MAX_S. A lead not decoded yet counts in that
        cap: it may be a whole catch-up pass, and a pass of twice the cap
        could outlast the app's stop deadline."""
        step = (MOONSHINE_STEP_S if self.step is None else self.step) * BYTES_PER_S
        if self.waiting < step:
            return step
        return max(step, min(CATCHUP_MAX_S * BYTES_PER_S - self.led, self.held + self.waiting))

    def _pass(self):
        """Decode what was added: how many phrases ended."""
        lines = self.stream.transcribe()
        self.held = self.target = self.led = 0
        self.last = bytes(self.batch)
        self.batch.clear()
        self.text, self.busy = "", False
        before, quiet = len(self.ended), True
        for line_id, complete, text in lines:
            if not complete:
                self.text, self.busy = plain_text(text), True
                quiet = False
            elif line_id not in self.given:
                self.given.add(line_id)
                quiet = False
                text = plain_text(text)
                if text:
                    self.ended.append((text, None))
        self.quiet = quiet
        return len(self.ended) - before

    def result(self):
        return self.ended.popleft() if self.ended else ("", None)

    def partial(self):
        return self.text

    def final(self):
        """Every phrase finish() ends, as one (only for a caller that wants one)."""
        texts = [text for text, _ in self.finish() if text]
        return " ".join(texts), None

    def finish(self):
        if self.stream is not None or self.lead:
            try:
                if self.stream is None:
                    # Renewed and finished with no audio since: the lead is
                    # all there is, and it may hold the onset of a last
                    # word ("punto" as the stop was pressed).
                    self._open_stream()
                self.stream.stop()
                self._pass()
            except moonshinelib.MoonshineError as e:
                self.close()
                raise EngineError(str(e))
            if self.text:
                # stop() has the pass complete every line, but were one left
                # open, its words were still heard: the last phrase, not
                # dropped with the stream.
                self.ended.append((self.text, None))
            self._end_stream()
        phrases = list(self.ended)
        self.ended.clear()
        return phrases or [("", None)]

    def pending_bytes(self):
        return self.held

    def between_phrases(self):
        return self.quiet and not self.held

    def carry(self):
        return self.last if self.quiet else b""

    def _end_stream(self):
        if self.stream is not None:
            self.stream.close()
            self.stream = None
        self.held = self.waiting = self.target = self.led = 0
        self.batch.clear()
        self.last, self.quiet, self.lead = b"", False, b""
        self.given.clear()
        self.text, self.busy = "", False

    def close(self):
        self._end_stream()
        self.ended.clear()
        vosklib.malloc_trim()           # glibc's, nothing of Vosk: the stream's heap back at once


def make_moonshine(args):
    return MoonshineEngine(args.lib, args.model, getattr(args, "step", None),
                           getattr(args, "vad_max", None))


ENGINES = {"vosk": make_vosk, "moonshine": make_moonshine}


# ------------------------------------------------------------ the mic gain
class Agc:
    """Automatic gain for the microphone (S16 mono), before the recognizer.

    The gain aims the recent peak (the loudest AGC_FRAME of the last
    AGC_WINDOW_S) at AGC_TARGET, within x1 .. AGC_MAX_GAIN. It rises at most
    AGC_RISE_DB_S and falls at most AGC_FALL_DB_S, one step per frame, and it
    holds while the recent peak is under AGC_FLOOR: pauses and a quiet room
    never pump it up. A frame that would clip at the gain gets just the gain
    that fits, and the gain stays there (an instant attack): the output never
    clips or wraps around. Pure Python on array('h'): per sample a max, a
    min and a multiply, all in C loops.

    restart() at each dictation's start: the window is counted in samples,
    not time, so without it the last dictation's end (the stop key's
    click, a cough) would still be its "recent peak" minutes later."""

    def __init__(self, rate=RATE):
        self.gain = AGC_START_GAIN
        slots = max(1, int(AGC_WINDOW_S * rate) // AGC_SLOT)
        self.slots = collections.deque([0] * slots, maxlen=slots)   # peak of each AGC_SLOT
        self.fill = 0                   # samples in the newest slot
        self.rise = 10 ** (AGC_RISE_DB_S / 20.0 / rate)            # per sample
        self.fall = 10 ** (-AGC_FALL_DB_S / 20.0 / rate)

    def restart(self):
        """A new dictation: the last one's audio is not recent, however loud
        its end was. Its gain carries over, but never below a fresh
        worker's (a click at the stop may have pulled it down)."""
        self.slots.extend([0] * self.slots.maxlen)
        self.fill = 0
        self.gain = max(self.gain, AGC_START_GAIN)

    def process(self, samples):
        """samples: array('h') -> a new array('h'), as long."""
        if len(samples) <= AGC_FRAME:
            return array.array("h", self._frame(samples))
        out = array.array("h")
        for i in range(0, len(samples), AGC_FRAME):
            out.extend(self._frame(samples[i:i + AGC_FRAME]))
        return out

    def _frame(self, frame):
        n = len(frame)
        if not n:
            return frame
        peak = max(max(frame), -min(frame))
        slots = self.slots
        if peak > slots[-1]:
            slots[-1] = peak
        self.fill += n
        while self.fill >= AGC_SLOT:
            slots.append(0)
            self.fill -= AGC_SLOT
        recent = max(slots)
        gain = self.gain
        if recent >= AGC_FLOOR:
            target = min(AGC_MAX_GAIN, max(1.0, AGC_TARGET / recent))
            if target > gain:
                gain = min(target, gain * self.rise ** n)
            elif target < gain:
                gain = max(target, gain * self.fall ** n)
        if gain > 1.0 and peak * gain > 32767:
            gain = max(1.0, 32767.0 / peak)
        self.gain = gain
        if gain == 1.0:
            return frame
        # |sample| <= peak, so |int(sample * gain)| <= 32767: no clipping.
        return map(int, map(gain.__mul__, frame))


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


def harden(prctl=None, sched="batch"):
    """Called first thing at start-up on Linux (after reading the command
    line). Returns False if the app is already gone. Each step is best
    effort: the worker still works without it. sched: SCHED_BATCH, or for a
    trial ("other", see SCHED_POLICIES) SCHED_OTHER; nice 10 either way."""
    prctl = prctl or _prctl()
    # SIGTERM (from PDEATHSIG, the app or APPLaunch) and SIGINT kill at once,
    # even in the middle of a libvosk or libmoonshine call; the recorder dies
    # with us through its own PDEATHSIG.
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    if prctl:
        prctl(PR_SET_PDEATHSIG, int(signal.SIGTERM), 0, 0, 0)
        if os.getppid() == 1:                       # the app died before prctl
            return False
        prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)      # no sudo from here or the recorder
    for step in (lambda: os.nice(NICE),
                 lambda: os.sched_setscheduler(
                     0, os.SCHED_OTHER if sched == "other" else os.SCHED_BATCH,
                     os.sched_param(0)),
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
        self.agc = Agc()                # one per worker: its gain (not its window) carries over
        self.odd = b""                  # half a sample at the end of the last read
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
            self._idle("mic", 0)
            return
        self.mic, self.active = rec, True
        self.sel.register(rec, selectors.EVENT_READ, "mic")
        self.buf.reset()
        self.agc.restart()
        self.odd = b""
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
            self._idle("stop", 0)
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
        """Audio from the recorder: through the gain into the buffer, and
        into the meter (so the meter shows what the recognizer hears)."""
        self.mic_last = self.clock()
        if self.odd:
            data = self.odd + data
        whole = len(data) & ~1
        self.odd = data[whole:]
        if not whole:
            return
        samples = array.array("h")
        samples.frombytes(data[:whole] if whole < len(data) else data)
        if sys.byteorder == "big":
            samples.byteswap()
        samples = self.agc.process(samples)
        meter = samples[::4]            # a quarter of the samples is plenty for a meter
        self.lvl_sum += sum(map(operator.mul, meter, meter))
        self.lvl_n += len(meter)
        if sys.byteorder == "big":
            samples.byteswap()
        self.buf.append(samples.tobytes())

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
    def _open_session(self, lead=b""):
        if self.session is None:
            try:
                self.session = self.engine.session(lead) if lead else self.engine.session()
            except EngineError as e:
                self.fail("engine", str(e) or "the recognizer failed", EXIT_ENGINE)
            self.session_bytes = 0

    def _decode(self, budget=DECODE_STEP):
        """Feed waiting audio to the recognizer, at most `budget` chunks and
        about DECODE_SLICE_S. True when the time ran out (a pass of a batch
        engine): the loop then serves stdin and the microphone first."""
        deadline = self.clock() + DECODE_SLICE_S
        while self.session and self.exit_code is None:
            if self.flushes and self.buf.start >= self.flushes[0]:
                self._flush_done()
                if self.clock() >= deadline:
                    return True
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
            pcm = self.buf.take(n)
            self.session.backlog(self.buf.size())
            self._accept(pcm)
            budget -= 1
            if self.clock() >= deadline:
                return True
        return False

    def _accept(self, pcm):
        try:
            ended = self.session.accept(pcm)
            self.session_bytes += len(pcm)
            for _ in range(int(ended)):
                text, conf = self.session.result()
                if text:
                    self._final(text, conf)
                elif self.last_partial:
                    # The phrase ended with nothing (a cough the partial took
                    # for a word): the app still shows that partial.
                    # last_partial is always what the app was last told.
                    self.emit("partial", text="")
                self.last_partial = ""
            if (self.session_bytes >= SESSION_CAP_S * BYTES_PER_S
                    and not (self.finishing or self.flushes) and self.session.between_phrases()):
                # A long dictation keeps growing the decoder (a 66 s Vosk
                # session peaked at 175 MB): a fresh one between phrases, as
                # each engine tells (Vosk: at an endpoint; Moonshine: after a
                # quiet pass, handing over that pass's audio). Moonshine's
                # stream barely grew under emulation (219 -> 248 MB peak over
                # 246 s): whether it needs renewing at all is to be
                # calibrated on the device.
                # Not while finishing or with a flush waiting: the stop
                # closes the session and a flush frees Moonshine's stream
                # soon anyway, and a fresh one there would only decode the
                # quiet pass again, just as its text is awaited. It is put
                # off only briefly: no audio comes in after a stop, a flush
                # waits for at most what was heard before it (MAX_BACKLOG),
                # and the next chance after them renews it.
                lead = self.session.carry()
                self.session.close()
                self.session = None
                self._open_session(lead)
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
            phrases = self.session.finish()
        except EngineError as e:
            self.fail("engine", str(e) or "the recognizer failed", EXIT_ENGINE)
            return
        for text, conf in phrases[:-1]:     # lines the flush also ended, in order
            if text:
                self._final(text, conf)
        text, conf = phrases[-1]
        self.last_partial = ""
        self._final(text, conf if text else None, flush=True)

    def _finish(self):
        """The audio of a stopped session is all decoded: its last words."""
        while self.flushes and self.exit_code is None:     # flushes asked during the stop
            self._flush_done()
        if self.exit_code is not None:
            return
        try:
            phrases = self.session.finish()
        except EngineError as e:
            self.fail("engine", str(e) or "the recognizer failed", EXIT_ENGINE)
            return
        for text, conf in phrases:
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
        self._idle(reason, lost)
        if self.listen_next and self.exit_code is None:
            self.listen_next = False
            self.cmd_listen()

    def _idle(self, reason, lost):
        rss, hwm = memory_mb()
        self.emit("idle", reason=reason, rss_mb=rss, hwm_mb=hwm, lost_s=self._seconds(lost))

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
            self.emit("audio", level=level_of(rms), lag_s=self._seconds(self.lag()))
            self.next_audio = now + AUDIO_EVERY
        if not self.ready or self.exit_code is not None:
            return
        sliced = self._decode()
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
        if self.finishing and self.session and self.buf.size() == 0 and not sliced:
            # (After a long pass the last one waits a turn: timeout() is 0.)
            self._finish()
        elif not self.active and now - self.last_active >= self.idle_s:
            self.emit("unloaded", reason="idle")
            self.exit_code = EXIT_OK

    def lag(self):
        """Bytes of audio heard and not decoded yet: still in the recorder's
        pipe, in the buffer (all of the load's backlog, at first), and taken
        by a batch engine for its next pass (Moonshine: up to its step,
        MOONSHINE_STEP_S or --step, so up to about that much lag is its
        normal; up to CATCHUP_MAX_S while it is behind)."""
        held = self.session.pending_bytes() if self.session else 0
        return (self.mic.pending() if self.mic else 0) + self.buf.size() + held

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
    p.add_argument("--lib")                     # LIBS[--engine] when not given
    p.add_argument("--listen", action="store_true")
    p.add_argument("--idle", type=float, default=IDLE_S)
    p.add_argument("--proto", type=int, default=PROTO)
    p.add_argument("--engine", default="vosk")
    p.add_argument("--step", type=float)        # Moonshine's pass (STEP_RANGE)
    p.add_argument("--vad-max", type=int)       # Moonshine's longest line (VAD_MAX_CHOICES)
    p.add_argument("--ort-single", action="store_true")     # ORT_SINGLE_ENV
    p.add_argument("--sched", default="batch")  # SCHED_POLICIES
    return p.parse_known_args(argv)


def main(argv=None, out=None, app_in=None):
    """The worker process. Returns its exit code (the launcher exits with it)."""
    try:
        args, unknown = parse_args(sys.argv[1:] if argv is None else argv)
    except SystemExit:
        return EXIT_USAGE
    if args.sched not in SCHED_POLICIES:
        args.sched = "batch"
    if sys.platform.startswith("linux") and not harden(sched=args.sched):
        return EXIT_OK
    out = out or fd_writer(1)
    app_in = app_in or FdReader(0)
    hello = dict(ev="hello", proto=PROTO, version=__version__, engine=args.engine)

    def refuse(code, msg, status):
        for ev in (hello, dict(ev="error", code=code, msg=msg)):
            out((json.dumps(ev, separators=(",", ":")) + "\n").encode("utf-8"))
        return status

    if unknown or args.proto != PROTO or args.engine not in ENGINES:
        return refuse("version", "this worker speaks protocol %d" % PROTO, EXIT_VERSION)
    if args.lib is None:
        args.lib = LIBS.get(args.engine, "")
    if not (os.path.isabs(args.model) and os.path.isabs(args.lib)):
        return refuse("engine", "the model and library paths must be absolute", EXIT_ENGINE)
    idle = min(max(args.idle, 1.0), 3600.0) if math.isfinite(args.idle) else IDLE_S
    if args.step is not None:
        args.step = (min(max(args.step, STEP_RANGE[0]), STEP_RANGE[1])
                     if math.isfinite(args.step) else None)
    if args.vad_max not in VAD_MAX_CHOICES:
        args.vad_max = None
    if args.ort_single and args.engine == "moonshine":
        # (Before any thread starts: libmoonshine reads it as the model loads.)
        os.environ[ORT_SINGLE_ENV] = "1"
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
