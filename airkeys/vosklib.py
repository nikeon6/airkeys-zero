"""A minimal ctypes binding for libvosk (Vosk 0.3.45's C API, vosk_api.h).

Only the voice worker (airkeys/voice_worker.py, its own process) imports
this; the app, airkeysd and the root helpers never load libvosk. It needs
nothing but the standard library, so the worker runs under "python3 -IB"
with no pip packages and no virtualenv (about 19 MB less memory than
"import vosk").

Every function used gets explicit argtypes and restype. Without them ctypes
would cut the 64-bit handles down to a C int (its default restype) and could
not pass the sample rate, a C float. Handles are c_void_p; a NULL handle or
a -1 from accept_waveform raises VoskError.

Error messages never carry recognized text: they may reach a log.

Nothing here runs at import, and the module imports on Windows (the tests
run there with a fake library).
"""

import ctypes
import json
import os
import stat

RATE = 16000            # Hz; the worker records S16_LE mono at this rate
LOG_QUIET = -1          # vosk_set_log_level: no Kaldi info lines on stderr


class VoskError(Exception):
    pass


def check_library(path):
    """Refuse a library that is not an absolute path to a regular file only
    its owner (root, or the user running the worker) can change: loading it
    runs its code in the worker."""
    if not os.path.isabs(path):
        raise VoskError("libvosk path must be absolute")
    try:
        st = os.stat(path)
    except OSError as e:
        raise VoskError("cannot use libvosk: %s" % e.strerror)
    if not stat.S_ISREG(st.st_mode):
        raise VoskError("libvosk is not a regular file")
    if st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise VoskError("libvosk is writable by other users")
    uid = getattr(os, "geteuid", lambda: 0)()
    if st.st_uid not in (0, uid):
        raise VoskError("libvosk belongs to another user")


class Lib:
    """The loaded libvosk.so (one per process).

    `cdll` is ctypes.CDLL; the tests pass a fake one."""

    def __init__(self, path, cdll=None, check=True):
        if check:
            check_library(path)
        elif not os.path.isabs(path):
            raise VoskError("libvosk path must be absolute")
        # RTLD_NOW: a missing symbol fails here, not in the middle of a
        # dictation. RTLD_LOCAL: Kaldi's, OpenBLAS's and OpenFst's symbols stay
        # private to this handle. (Looked up here: Windows has neither.)
        mode = getattr(os, "RTLD_NOW", 2) | getattr(os, "RTLD_LOCAL", 0)
        try:
            self._lib = (cdll or ctypes.CDLL)(path, mode=mode)
        except OSError as e:        # e.g. "libatomic.so.1: cannot open shared object file"
            raise VoskError("cannot load libvosk: %s" % e)
        vp, c_int, c_float, c_char_p = ctypes.c_void_p, ctypes.c_int, ctypes.c_float, ctypes.c_char_p
        self.set_log_level = self._fn("vosk_set_log_level", None, c_int)
        self.model_new = self._fn("vosk_model_new", vp, c_char_p)
        self.model_free = self._fn("vosk_model_free", None, vp)
        self.rec_new = self._fn("vosk_recognizer_new", vp, vp, c_float)
        self.rec_set_words = self._fn("vosk_recognizer_set_words", None, vp, c_int)
        self.rec_accept = self._fn("vosk_recognizer_accept_waveform", c_int, vp, c_char_p, c_int)
        # The results are buffers the recognizer owns, valid only until its
        # next call: c_char_p copies them into Python bytes at once.
        self.rec_result = self._fn("vosk_recognizer_result", c_char_p, vp)
        self.rec_partial = self._fn("vosk_recognizer_partial_result", c_char_p, vp)
        self.rec_final = self._fn("vosk_recognizer_final_result", c_char_p, vp)
        self.rec_free = self._fn("vosk_recognizer_free", None, vp)

    def _fn(self, name, restype, *argtypes):
        try:
            f = getattr(self._lib, name)
        except AttributeError:
            raise VoskError("libvosk has no %s" % name)
        f.restype = restype
        f.argtypes = argtypes
        return f


_libc = []


def malloc_trim(cdll=None):
    """Give freed heap pages back to the kernel (glibc's malloc_trim(0)), so
    the memory a recognizer used is free for the rest of the device at once.
    Returns 1 if memory was released, 0 if not or where there is no glibc."""
    if not _libc:
        try:
            libc = (cdll or ctypes.CDLL)("libc.so.6")
            f = libc.malloc_trim
        except (OSError, AttributeError):
            return 0
        f.argtypes = (ctypes.c_size_t,)
        f.restype = ctypes.c_int
        _libc.append(f)
    return _libc[0](0)


def _json(raw):
    if raw is None:
        raise VoskError("libvosk returned no result")
    try:
        value = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        raise VoskError("libvosk returned a result that is not JSON")
    if not isinstance(value, dict):
        raise VoskError("libvosk returned a result that is not an object")
    return value


class Model:
    """A loaded model directory (5-10 s and ~100 MB on the CardputerZero)."""

    def __init__(self, lib, path):
        self.lib = lib
        lib.set_log_level(LOG_QUIET)
        h = lib.model_new(os.fsencode(path))
        if not h:                   # vosk_model_new catches every C++ exception
            raise VoskError("the speech model could not be loaded")
        self.h = h

    def close(self):
        if self.h:
            self.lib.model_free(self.h)     # reference counted: recognizers keep it alive
            self.h = None
            malloc_trim()


class Recognizer:
    """One dictation's decoder. accept() feeds audio; result(), partial() and
    final() return libvosk's JSON as a dict ({"text": ...}, {"partial": ...})."""

    def __init__(self, model, rate=RATE, words=False):
        if not model.h:
            raise VoskError("the speech model is closed")
        self.lib = model.lib
        h = self.lib.rec_new(model.h, float(rate))
        if not h:                   # e.g. a model without its ivector extractor
            raise VoskError("vosk_recognizer_new failed")
        self.h = h
        if words:                   # per-word "conf" in result() and final()
            self.lib.rec_set_words(h, 1)

    def accept(self, pcm):
        """pcm: S16_LE mono bytes. True at an endpoint (then call result())."""
        if len(pcm) % 2:
            raise ValueError("odd PCM length")
        r = self.lib.rec_accept(self.h, pcm, len(pcm))
        if r < 0:
            raise VoskError("vosk_recognizer_accept_waveform failed")
        return r == 1

    def result(self):
        return _json(self.lib.rec_result(self.h))

    def partial(self):
        return _json(self.lib.rec_partial(self.h))

    def final(self):
        return _json(self.lib.rec_final(self.h))

    def close(self):
        if self.h:
            self.lib.rec_free(self.h)
            self.h = None
            malloc_trim()
