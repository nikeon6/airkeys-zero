"""A minimal ctypes binding for libmoonshine (Moonshine Voice 0.1.6's C API,
moonshine-c-api.h): the streaming speech-to-text calls the voice worker uses.

Only the voice worker (airkeys/voice_worker.py, its own process) imports
this; the app, airkeysd and the root helpers never load libmoonshine. Like
vosklib it needs nothing but the standard library (no numpy, no
moonshine_voice package), so the worker still runs under "python3 -IB".

The library and its ONNX Runtime (MIT, Useful Sensors Inc. dba Moonshine AI;
MIT, Microsoft) come from the pinned moonshine_voice 0.1.6 wheel and live
flat in /usr/lib/airkeys-zero/moonshine/ (scripts/fetch-moonshine.sh,
THIRD-PARTY-NOTICES). libmoonshine.so needs ONNX Runtime by its SONAME
(ORT_NAME). Lib() loads that file first, by its absolute path next to
libmoonshine.so and with RTLD_GLOBAL, then libmoonshine.so by its absolute
path: the dynamic loader finds the SONAME already loaded and searches
nothing (not LD_LIBRARY_PATH, not the user's folders, not even
libmoonshine's own $ORIGIN RPATH).

Every function used gets explicit argtypes and restype. Handles are int32
(a negative one is an error code); line ids are uint64. The structs are
copied from the reference binding (moonshine_voice 0.1.6, moonshine_api.py)
and their sizes are checked as it does: a drifted layout would walk the
library's arrays with the wrong stride, a crash rather than an error. The
library must also report MOONSHINE_HEADER_VERSION 30000, the version these
layouts are for.

Error messages are fixed text and never carry recognized text: they may
reach a log. The library writes a harmless tokenizer warning on stderr when
the Spanish model loads; with log_output_text off it never prints text.

Nothing here runs at import, and the module imports on Windows (the tests
run there with a fake library).
"""

import array
import ctypes
import os
import stat
import sys

HEADER_VERSION = 30000          # MOONSHINE_HEADER_VERSION of the vendored 0.1.6
# MOONSHINE_MODEL_ARCH_TINY_STREAMING. Always passed: the library's own
# catalog would pick arch 4 (small streaming) for Spanish, a model we do not ship.
ARCH_TINY_STREAMING = 2
ORT_NAME = "libonnxruntime-ab8c4363.so.1"   # libmoonshine.so's DT_NEEDED
RATE = 16000                    # Hz; the worker records S16_LE mono at this rate
_SCALE = 1.0 / 32768            # S16 -> the float -1..1 the library wants

# Load options, all explicit. return_audio_data defaults to TRUE in the
# library (a copy of each line's audio in every transcript): off. No speaker
# identification, no word timestamps, and the library never logs the text it
# recognized. An unknown name makes the load fail (-1, the reason on stderr).
# (The voice worker may add one more for a trial, vad_max_segment_duration,
# with one of its fixed values: voice_worker.VAD_MAX_CHOICES.)
OPTIONS = (
    ("return_audio_data", "false"),
    ("identify_speakers", "false"),
    ("word_timestamps", "false"),
    ("log_output_text", "false"),
)


class MoonshineError(Exception):
    pass


# ------------------------------------------------- moonshine-c-api.h structs
class TranscriptWordC(ctypes.Structure):
    _fields_ = [
        ("text", ctypes.POINTER(ctypes.c_char)),
        ("start", ctypes.c_float),
        ("end", ctypes.c_float),
        ("confidence", ctypes.c_float),
    ]


class SpeakerSpanC(ctypes.Structure):
    _fields_ = [
        ("start_time", ctypes.c_float),
        ("duration", ctypes.c_float),
        ("speaker_id", ctypes.c_uint64),
        ("speaker_index", ctypes.c_uint32),
        ("start_char", ctypes.c_uint64),
        ("end_char", ctypes.c_uint64),
    ]


class TranscriptLineC(ctypes.Structure):
    _fields_ = [
        ("text", ctypes.POINTER(ctypes.c_char)),
        ("audio_data", ctypes.POINTER(ctypes.c_float)),
        ("audio_data_count", ctypes.c_size_t),
        ("start_time", ctypes.c_float),
        ("duration", ctypes.c_float),
        ("id", ctypes.c_uint64),
        ("is_complete", ctypes.c_int8),
        ("is_updated", ctypes.c_int8),
        ("is_new", ctypes.c_int8),
        ("has_text_changed", ctypes.c_int8),
        ("have_speakers_changed", ctypes.c_int8),
        ("speaker_spans", ctypes.POINTER(SpeakerSpanC)),
        ("speaker_span_count", ctypes.c_uint64),
        ("last_transcription_latency_ms", ctypes.c_uint32),
        ("words", ctypes.POINTER(TranscriptWordC)),
        ("word_count", ctypes.c_uint64),
    ]


class TranscriptC(ctypes.Structure):
    _fields_ = [
        ("lines", ctypes.POINTER(TranscriptLineC)),
        ("line_count", ctypes.c_uint64),
    ]


class OptionC(ctypes.Structure):
    """struct moonshine_option_t."""
    _fields_ = [("name", ctypes.c_char_p), ("value", ctypes.c_char_p)]


# The compiled C ABI's sizes on LP64 (aarch64 Linux), from the reference
# binding's _require_struct_size. Other ABIs are not checked (nor shipped).
STRUCT_SIZES = ((TranscriptWordC, 24), (SpeakerSpanC, 40), (TranscriptLineC, 88), (TranscriptC, 16))


def check_layout():
    if ctypes.sizeof(ctypes.c_void_p) != 8 or ctypes.sizeof(ctypes.c_size_t) != 8:
        return
    for struct, size in STRUCT_SIZES:
        if ctypes.sizeof(struct) != size:
            raise MoonshineError("%s is %d bytes, the library's is %d"
                                 % (struct.__name__, ctypes.sizeof(struct), size))


def check_library(path):
    """Refuse a library that is not an absolute path to a regular file only
    its owner (root, or the user running the worker) can change: loading it
    runs its code in the worker."""
    name = os.path.basename(path)
    if not os.path.isabs(path):
        raise MoonshineError("%s: the path must be absolute" % name)
    try:
        st = os.stat(path)
    except OSError as e:
        raise MoonshineError("cannot use %s: %s" % (name, e.strerror))
    if not stat.S_ISREG(st.st_mode):
        raise MoonshineError("%s is not a regular file" % name)
    if st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise MoonshineError("%s is writable by other users" % name)
    uid = getattr(os, "geteuid", lambda: 0)()
    if st.st_uid not in (0, uid):
        raise MoonshineError("%s belongs to another user" % name)


class Lib:
    """The loaded libmoonshine.so and its ONNX Runtime (one per process).

    `cdll` is ctypes.CDLL; the tests pass a fake one."""

    def __init__(self, path, cdll=None, check=True):
        if not os.path.isabs(path):
            raise MoonshineError("libmoonshine path must be absolute")
        ort = os.path.join(os.path.dirname(path), ORT_NAME)
        if check:
            check_library(ort)
            check_library(path)
        check_layout()
        load = cdll or ctypes.CDLL
        # RTLD_NOW: a missing symbol fails here, not in the middle of a
        # dictation. ONNX Runtime goes first and global (see the module
        # docstring); libmoonshine's own symbols stay local to its handle.
        # (Looked up here: Windows has neither flag.)
        now = getattr(os, "RTLD_NOW", 2)
        try:
            self._ort = load(ort, mode=now | getattr(os, "RTLD_GLOBAL", 0))
            self._lib = load(path, mode=now | getattr(os, "RTLD_LOCAL", 0))
        except OSError as e:        # e.g. "GLIBC_2.34 not found"
            raise MoonshineError("cannot load libmoonshine: %s" % e)
        i32, u32, u64 = ctypes.c_int32, ctypes.c_uint32, ctypes.c_uint64
        self.get_version = self._fn("moonshine_get_version", i32)
        self.load_transcriber = self._fn("moonshine_load_transcriber_from_files", i32,
                                         ctypes.c_char_p, u32, ctypes.POINTER(OptionC), u64, i32)
        self.free_transcriber = self._fn("moonshine_free_transcriber", None, i32)
        self.create_stream = self._fn("moonshine_create_stream", i32, i32, u32)
        self.free_stream = self._fn("moonshine_free_stream", i32, i32, i32)
        self.start_stream = self._fn("moonshine_start_stream", i32, i32, i32)
        self.stop_stream = self._fn("moonshine_stop_stream", i32, i32, i32)
        self.add_audio = self._fn("moonshine_transcribe_add_audio_to_stream", i32,
                                  i32, i32, ctypes.POINTER(ctypes.c_float), u64, i32, u32)
        # The transcript belongs to the transcriber and stays valid only
        # until its next call: Stream.transcribe copies what it needs at once.
        self.transcribe = self._fn("moonshine_transcribe_stream", i32,
                                   i32, i32, u32, ctypes.POINTER(ctypes.POINTER(TranscriptC)))
        version = self.get_version()
        if version != HEADER_VERSION:
            raise MoonshineError("libmoonshine is version %d, not %d" % (version, HEADER_VERSION))

    def _fn(self, name, restype, *argtypes):
        try:
            f = getattr(self._lib, name)
        except AttributeError:
            raise MoonshineError("libmoonshine has no %s" % name)
        f.restype = restype
        f.argtypes = argtypes
        return f


class Transcriber:
    """A loaded model folder (3.5-7 s and ~120-140 MB on the CardputerZero).
    Its streams share it."""

    def __init__(self, lib, path, options=OPTIONS):
        if not os.path.isabs(path):
            raise MoonshineError("the model path must be absolute")
        self.lib = lib
        # The option structs point into these bytes: they live until the call returns.
        opts = (OptionC * len(options))(*[OptionC(k.encode(), v.encode()) for k, v in options])
        h = lib.load_transcriber(os.fsencode(path), ARCH_TINY_STREAMING, opts, len(options),
                                 HEADER_VERSION)
        if h < 0:
            raise MoonshineError("the speech model could not be loaded")
        self.h = h

    def close(self):
        if self.h is not None:
            self.lib.free_transcriber(self.h)
            self.h = None


class Stream:
    """One stream of audio (a dictation, until stop()): add() feeds it,
    transcribe() decodes what was added since the last call and returns
    every line so far."""

    def __init__(self, transcriber):
        if transcriber.h is None:
            raise MoonshineError("the speech model is closed")
        self.lib, self.t = transcriber.lib, transcriber.h
        h = self.lib.create_stream(self.t, 0)
        if h < 0:
            raise MoonshineError("moonshine_create_stream failed")
        self.h = h
        if self.lib.start_stream(self.t, h) != 0:
            self.close()
            raise MoonshineError("moonshine_start_stream failed")

    def add(self, pcm):
        """pcm: S16_LE mono bytes at RATE (cheap: the library only buffers it)."""
        if len(pcm) % 2:
            raise ValueError("odd PCM length")
        samples = array.array("h")
        samples.frombytes(pcm)
        if not samples:
            return
        if sys.byteorder == "big":
            samples.byteswap()
        audio = array.array("f", map(_SCALE.__mul__, samples))
        buf = (ctypes.c_float * len(audio)).from_buffer(audio)
        if self.lib.add_audio(self.t, self.h, buf, len(audio), RATE, 0) != 0:
            raise MoonshineError("moonshine_transcribe_add_audio_to_stream failed")

    def transcribe(self):
        """Decodes the new audio (the slow part: 0.3-1 s on the device):
        every line so far as (id, complete, text), oldest first. Completed
        lines stay in every later transcript; only the last may be
        incomplete; a line can end with no text."""
        out = ctypes.POINTER(TranscriptC)()
        if self.lib.transcribe(self.t, self.h, 0, ctypes.byref(out)) != 0:
            raise MoonshineError("moonshine_transcribe_stream failed")
        if not out:
            return []
        transcript = out.contents
        lines = []
        for i in range(transcript.line_count):
            line = transcript.lines[i]
            text = ctypes.string_at(line.text).decode("utf-8", "replace") if line.text else ""
            lines.append((line.id, bool(line.is_complete), text))
        return lines

    def stop(self):
        """No more audio: the next transcribe() decodes the rest and
        completes every line (the flush)."""
        if self.lib.stop_stream(self.t, self.h) != 0:
            raise MoonshineError("moonshine_stop_stream failed")

    def close(self):
        if self.h is not None:
            self.lib.free_stream(self.t, self.h)
            self.h = None
