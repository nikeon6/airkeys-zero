"""The ctypes binding for libmoonshine (moonshinelib) against a fake library:
ONNX Runtime is loaded first by its absolute path next to libmoonshine.so
and global, every function gets its argtypes and restype, values go through
those argtypes the way ctypes converts them, the struct layouts and the
library's header version are checked, the load options are explicit, S16
audio goes in as float32, transcripts are read from real ctypes structs
(64-bit ids, UTF-8, NULL text), negative handles and error codes raise
fixed-text errors, and every handle is freed once, also when a step fails.
Nothing here loads a real libmoonshine, and it runs on Windows."""

import ast
import ctypes
import os
import re
import stat
import struct
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys import moonshinelib as ml  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
SOURCE = os.path.join(ROOT, "airkeys", "moonshinelib.py")
LIB = "/usr/lib/airkeys-zero/moonshine/libmoonshine.so"
# Where ONNX Runtime is looked for: next to libmoonshine.so (os.path.join: "\\" on Windows).
ORT = os.path.join("/usr/lib/airkeys-zero/moonshine", "libonnxruntime-ab8c4363.so.1")
I32, U32, U64 = ctypes.c_int32, ctypes.c_uint32, ctypes.c_uint64

# moonshine-c-api.h: (restype, argtypes) of each function the binding uses.
SIGNATURES = {
    "moonshine_get_version": (I32, ()),
    "moonshine_load_transcriber_from_files": (I32, (ctypes.c_char_p, U32, ctypes.POINTER(ml.OptionC),
                                                    U64, I32)),
    "moonshine_free_transcriber": (None, (I32,)),
    "moonshine_create_stream": (I32, (I32, U32)),
    "moonshine_free_stream": (I32, (I32, I32)),
    "moonshine_start_stream": (I32, (I32, I32)),
    "moonshine_stop_stream": (I32, (I32, I32)),
    "moonshine_transcribe_add_audio_to_stream": (I32, (I32, I32, ctypes.POINTER(ctypes.c_float),
                                                       U64, I32, U32)),
    "moonshine_transcribe_stream": (I32, (I32, I32, U32, ctypes.POINTER(ctypes.POINTER(ml.TranscriptC)))),
}
SIMPLE = (ctypes.c_int32, ctypes.c_uint32, ctypes.c_uint64, ctypes.c_char_p)


class FakeFn:
    """A foreign function: converts its arguments through argtypes, as
    ctypes does (a wrong type raises), and records what C would see."""

    def __init__(self, lib, name):
        self.lib, self.name = lib, name
        self.argtypes = self.restype = "unset"

    def __call__(self, *args):
        assert self.argtypes != "unset" and self.restype != "unset", self.name + " called untyped"
        assert len(args) == len(self.argtypes), self.name
        values = []
        for t, a in zip(self.argtypes, args):
            t.from_param(a)             # raises on a type ctypes would refuse
            values.append(a if t is ctypes.c_char_p or t not in SIMPLE else t(a).value)
        self.lib.calls.append((self.name, tuple(values)))
        return self.lib.behaviour[self.name](*values)


class FakeLib:
    def __init__(self, path, mode=None, **behaviour):
        self.path, self.mode = path, mode
        self.calls = []
        self.fns = {}
        self.behaviour = {
            "moonshine_get_version": lambda: 30000,
            "moonshine_load_transcriber_from_files": lambda path, arch, opts, n, version: 0,
            "moonshine_free_transcriber": lambda h: None,
            "moonshine_create_stream": lambda t, flags: 1,
            "moonshine_free_stream": lambda t, s: 0,
            "moonshine_start_stream": lambda t, s: 0,
            "moonshine_stop_stream": lambda t, s: 0,
            "moonshine_transcribe_add_audio_to_stream": lambda t, s, data, n, rate, flags: 0,
            "moonshine_transcribe_stream": lambda t, s, flags, out: 0,
        }
        self.behaviour.update(behaviour)

    def __getattr__(self, name):
        if name not in self.behaviour:
            raise AttributeError(name)
        return self.fns.setdefault(name, FakeFn(self, name))

    def names(self):
        return [c[0] for c in self.calls]


class FakeOrt:
    def __init__(self, path, mode=None):
        self.path, self.mode = path, mode


def open_lib(**behaviour):
    """(Lib, the fake libmoonshine, [every CDLL call in order])."""
    loads = []

    def cdll(path, mode=None):
        loads.append((path, mode))
        if path.endswith(ml.ORT_NAME):
            return FakeOrt(path, mode)
        lib = FakeLib(path, mode, **behaviour)
        loads.append(lib)
        return lib

    lib = ml.Lib(LIB, cdll=cdll, check=False)
    return lib, loads[-1], loads


def transcript(*lines):
    """A real TranscriptC with lines (id, complete, text or None), and what
    keeps its memory alive."""
    arr = (ml.TranscriptLineC * max(1, len(lines)))()
    keep = [arr]
    for i, (line_id, complete, text) in enumerate(lines):
        arr[i].id = line_id
        arr[i].is_complete = int(complete)
        if text is not None:
            raw = ctypes.create_string_buffer(text.encode("utf-8"))
            keep.append(raw)
            arr[i].text = ctypes.cast(raw, ctypes.POINTER(ctypes.c_char))
    t = ml.TranscriptC(ctypes.cast(arr, ctypes.POINTER(ml.TranscriptLineC)), len(lines))
    keep.append(t)
    return t, keep


def filler(t, keep):
    def fill(th, sh, flags, out):
        out._obj.contents = t           # what the library does with *out_transcript
        return 0
    return fill


class LibTest(unittest.TestCase):
    def test_every_function_typed(self):
        _, fake, _ = open_lib()
        for name, (restype, argtypes) in SIGNATURES.items():
            fn = fake.fns[name]
            self.assertIs(fn.restype, restype, name)
            self.assertEqual(tuple(fn.argtypes), argtypes, name)
        self.assertEqual(set(fake.fns), set(SIGNATURES))

    def test_onnx_runtime_first_by_absolute_path_and_global(self):
        _, fake, loads = open_lib()
        self.assertEqual([x[0] for x in loads if isinstance(x, tuple)], [ORT, LIB])
        modes = dict(x for x in loads if isinstance(x, tuple))
        if hasattr(os, "RTLD_GLOBAL"):
            self.assertEqual(modes[ORT], os.RTLD_NOW | os.RTLD_GLOBAL)
            self.assertEqual(modes[LIB], os.RTLD_NOW | os.RTLD_LOCAL)
        self.assertTrue(os.path.isabs(ORT) and os.path.dirname(ORT) == os.path.dirname(LIB))

    def test_relative_path_refused(self):
        for check in (True, False):
            with self.assertRaises(ml.MoonshineError):
                ml.Lib("libmoonshine.so", cdll=FakeLib, check=check)

    def test_load_failure_is_moonshine_error(self):
        def cdll(path, mode=None):
            raise OSError("libonnxruntime-ab8c4363.so.1: cannot open shared object file")
        with self.assertRaises(ml.MoonshineError) as cm:
            ml.Lib(LIB, cdll=cdll, check=False)
        self.assertIn("cannot load libmoonshine", str(cm.exception))

    def test_missing_symbol_is_moonshine_error(self):
        def cdll(path, mode=None):
            lib = FakeLib(path, mode)
            del lib.behaviour["moonshine_transcribe_stream"]
            return lib
        with self.assertRaises(ml.MoonshineError):
            ml.Lib(LIB, cdll=cdll, check=False)

    def test_other_header_version_refused(self):
        for version in (20000, 30001, -1):
            with self.assertRaises(ml.MoonshineError) as cm:
                open_lib(moonshine_get_version=lambda v=version: v)
            self.assertIn("30000", str(cm.exception))

    def test_struct_sizes_of_the_c_abi(self):
        self.assertEqual(ml.HEADER_VERSION, 30000)
        if ctypes.sizeof(ctypes.c_void_p) == 8 and ctypes.sizeof(ctypes.c_size_t) == 8:
            self.assertEqual([ctypes.sizeof(s) for s in (ml.TranscriptWordC, ml.SpeakerSpanC,
                                                         ml.TranscriptLineC, ml.TranscriptC)],
                             [24, 40, 88, 16])
            self.assertEqual(ml.TranscriptLineC.id.offset, 32)
            self.assertEqual(ml.TranscriptLineC.is_complete.offset, 40)
            ml.check_layout()

    @unittest.skipUnless(ctypes.sizeof(ctypes.c_void_p) == 8, "the sizes are the 64-bit ABI's")
    def test_a_drifted_layout_is_refused_before_loading(self):
        class Short(ctypes.Structure):
            _fields_ = [("text", ctypes.c_void_p)]
        loads = []
        with mock.patch.object(ml, "STRUCT_SIZES", ((Short, 88),)):
            with self.assertRaises(ml.MoonshineError) as cm:
                ml.Lib(LIB, cdll=lambda p, mode=None: loads.append(p), check=False)
        self.assertEqual(str(cm.exception), "Short is 8 bytes, the library's is 88")
        self.assertEqual(loads, [])


class CheckLibraryTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))
        self.lib = os.path.join(self.dir, "libmoonshine.so")
        self.ort = os.path.join(self.dir, ml.ORT_NAME)
        for p in (self.lib, self.ort):
            with open(p, "wb") as f:
                f.write(b"\x7fELF")

    def fake_stat(self, modes, uid=0):
        """modes: {path: mode}; other paths are stat'ed for real."""
        real = os.stat

        def fake(p):
            values = list(real(p))
            if p in modes:
                values[0], values[4] = stat.S_IFREG | modes[p], uid
            return os.stat_result(values)
        return mock.patch.object(ml.os, "stat", fake)

    def test_both_files_are_checked(self):
        loads = []
        for bad in (self.lib, self.ort):
            modes = {self.lib: 0o644, self.ort: 0o644}
            modes[bad] = 0o666
            with self.fake_stat(modes), self.assertRaises(ml.MoonshineError) as cm:
                ml.Lib(self.lib, cdll=lambda p, mode=None: loads.append(p))
            self.assertIn("writable", str(cm.exception))
        self.assertEqual(loads, [])                     # nothing loaded before the checks

    def test_missing_onnx_runtime_refused(self):
        os.remove(self.ort)
        with self.assertRaises(ml.MoonshineError) as cm:
            ml.check_library(self.ort)
        self.assertIn(ml.ORT_NAME, str(cm.exception))

    def test_root_owned_0644_ok_other_user_refused(self):
        with self.fake_stat({self.lib: 0o644}):
            ml.check_library(self.lib)
        with self.fake_stat({self.lib: 0o644}, uid=4242), \
                mock.patch.object(ml.os, "geteuid", lambda: 1000, create=True):
            with self.assertRaises(ml.MoonshineError):
                ml.check_library(self.lib)

    def test_the_check_both_bindings_share(self):
        # (tests/test_libcheck.py: the rules, also in a sandbox.) ONNX Runtime
        # first, each under its own name.
        with mock.patch.object(ml.libcheck, "check_library") as check, \
                self.assertRaises(ml.MoonshineError):
            ml.Lib(self.lib, cdll=mock.Mock(side_effect=OSError("not a library")))
        self.assertEqual(check.call_args_list, [
            mock.call(self.ort, ml.ORT_NAME, ml.MoonshineError),
            mock.call(self.lib, "libmoonshine.so", ml.MoonshineError)])

    def test_not_regular_and_relative(self):
        with self.assertRaises(ml.MoonshineError):
            ml.check_library(self.dir)
        with self.assertRaises(ml.MoonshineError):
            ml.check_library("libmoonshine.so")


class TranscriberTest(unittest.TestCase):
    def test_load_arguments(self):
        lib, fake, _ = open_lib()
        t = ml.Transcriber(lib, "/home/u/.local/share/airkeys-zero/models/m")
        call = [c for c in fake.calls if c[0] == "moonshine_load_transcriber_from_files"][0]
        path, arch, opts, n, version = call[1]
        self.assertEqual(path, b"/home/u/.local/share/airkeys-zero/models/m")
        self.assertEqual((arch, n, version), (2, 4, 30000))
        self.assertEqual([(opts[i].name, opts[i].value) for i in range(n)],
                         [(b"return_audio_data", b"false"), (b"identify_speakers", b"false"),
                          (b"word_timestamps", b"false"), (b"log_output_text", b"false")])
        self.assertEqual(t.h, 0)                        # handle 0 is a good one

    def test_extra_options_are_all_passed(self):
        # A trial's --vad-max adds one: the library gets it, and the count with it.
        lib, fake, _ = open_lib()
        ml.Transcriber(lib, "/m", ml.OPTIONS + (("vad_max_segment_duration", "8"),))
        call = [c for c in fake.calls if c[0] == "moonshine_load_transcriber_from_files"][0]
        _, _, opts, n, _ = call[1]
        self.assertEqual(n, 5)
        self.assertEqual((opts[4].name, opts[4].value), (b"vad_max_segment_duration", b"8"))

    def test_non_ascii_path_encoded(self):
        lib, fake, _ = open_lib()
        ml.Transcriber(lib, "/home/u/modelos/español")
        self.assertEqual(fake.calls[-1][1][0], os.fsencode("/home/u/modelos/español"))

    def test_failed_load_and_relative_path(self):
        lib, fake, _ = open_lib(moonshine_load_transcriber_from_files=lambda *a: -1)
        with self.assertRaises(ml.MoonshineError) as cm:
            ml.Transcriber(lib, "/m")
        self.assertEqual(str(cm.exception), "the speech model could not be loaded")
        self.assertNotIn("moonshine_free_transcriber", fake.names())    # no handle to free
        with self.assertRaises(ml.MoonshineError):
            ml.Transcriber(lib, "models/es")

    def test_close_frees_once(self):
        lib, fake, _ = open_lib(moonshine_load_transcriber_from_files=lambda *a: 3)
        t = ml.Transcriber(lib, "/m")
        t.close()
        t.close()
        self.assertEqual([c for c in fake.calls if c[0] == "moonshine_free_transcriber"],
                         [("moonshine_free_transcriber", (3,))])
        with self.assertRaises(ml.MoonshineError):
            ml.Stream(t)                                # a closed model makes no stream


class StreamTest(unittest.TestCase):
    def make(self, **behaviour):
        behaviour.setdefault("moonshine_load_transcriber_from_files", lambda *a: 5)
        behaviour.setdefault("moonshine_create_stream", lambda t, f: 7)
        lib, fake, _ = open_lib(**behaviour)
        return ml.Stream(ml.Transcriber(lib, "/m")), fake

    def test_created_and_started(self):
        s, fake = self.make()
        self.assertEqual(fake.calls[-2:], [("moonshine_create_stream", (5, 0)),
                                           ("moonshine_start_stream", (5, 7))])
        self.assertEqual(s.h, 7)

    def test_failed_create_and_failed_start_free_everything(self):
        with self.assertRaises(ml.MoonshineError):
            self.make(moonshine_create_stream=lambda t, f: -2)
        freed = []
        with self.assertRaises(ml.MoonshineError) as cm:
            self.make(moonshine_start_stream=lambda t, s: -1,
                      moonshine_free_stream=lambda t, s: freed.append((t, s)) or 0)
        self.assertEqual(str(cm.exception), "moonshine_start_stream failed")
        self.assertEqual(freed, [(5, 7)])

    def test_add_converts_s16_to_float(self):
        got = []

        def add(t, s, data, n, rate, flags):
            got.append(([data[i] for i in range(n)], n, rate, flags))
            return 0
        s, fake = self.make(moonshine_transcribe_add_audio_to_stream=add)
        pcm = struct.pack("<5h", 0, 16384, -16384, 32767, -32768)
        s.add(pcm)
        values, n, rate, flags = got[0]
        self.assertEqual((n, rate, flags), (5, 16000, 0))
        self.assertEqual(values, [0.0, 0.5, -0.5, 32767 / 32768, -1.0])
        s.add(b"")                                      # nothing to add: no call
        self.assertEqual(len(got), 1)
        with self.assertRaises(ValueError):
            s.add(b"\x00\x00\x00")

    def test_add_error(self):
        s, _ = self.make(moonshine_transcribe_add_audio_to_stream=lambda *a: -3)
        with self.assertRaises(ml.MoonshineError):
            s.add(b"\x00\x00")

    def test_transcribe_reads_the_lines(self):
        big = 2 ** 64 - 1                               # ids are uint64
        t, keep = transcript((big - 1, True, "hola, qué tal."), (big, True, None), (5, False, "año"))
        s, fake = self.make(moonshine_transcribe_stream=filler(t, keep))
        self.assertEqual(s.transcribe(), [(big - 1, True, "hola, qué tal."), (big, True, ""),
                                          (5, False, "año")])
        self.assertEqual(fake.calls[-1][0], "moonshine_transcribe_stream")
        self.assertEqual(fake.calls[-1][1][:3], (5, 7, 0))

    def test_transcribe_bad_utf8_and_no_transcript(self):
        t, keep = transcript((1, True, "x"))
        raw = ctypes.create_string_buffer(b"caf\xc3")
        keep.append(raw)
        t.lines[0].text = ctypes.cast(raw, ctypes.POINTER(ctypes.c_char))
        s, _ = self.make(moonshine_transcribe_stream=filler(t, keep))
        self.assertEqual(s.transcribe(), [(1, True, "caf�")])       # never a crash
        s, _ = self.make()                              # success with a NULL transcript
        self.assertEqual(s.transcribe(), [])

    def test_errors_carry_no_text(self):
        t, keep = transcript((1, True, "la frase secreta"))

        def fail(th, sh, flags, out):
            out._obj.contents = t
            return -1
        s, _ = self.make(moonshine_transcribe_stream=fail)
        with self.assertRaises(ml.MoonshineError) as cm:
            s.transcribe()
        self.assertEqual(str(cm.exception), "moonshine_transcribe_stream failed")

    def test_stop_and_close(self):
        s, fake = self.make()
        s.stop()
        s.close()
        s.close()
        self.assertEqual([c for c in fake.calls if c[0] in ("moonshine_stop_stream", "moonshine_free_stream")],
                         [("moonshine_stop_stream", (5, 7)), ("moonshine_free_stream", (5, 7))])
        self.assertIsNone(s.h)
        s, _ = self.make(moonshine_stop_stream=lambda t, h: -2)
        with self.assertRaises(ml.MoonshineError):
            s.stop()


class ModuleTest(unittest.TestCase):
    def test_standard_library_only(self):
        with open(SOURCE, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                names.add(node.module.split(".")[0])
        self.assertEqual(names, {"airkeys", "array", "ctypes", "os", "sys"})    # (airkeys: libcheck)

    def test_only_the_worker_imports_it(self):
        """libmoonshine is only ever loaded in the worker process, never by
        the app, airkeysd or the root helpers."""
        pkg = os.path.join(ROOT, "airkeys")
        users = []
        for name in sorted(os.listdir(pkg)):
            if name.endswith(".py") and name != "moonshinelib.py":
                with open(os.path.join(pkg, name), encoding="utf-8") as f:
                    text = f.read()
                if re.search(r"^\s*(from airkeys import .*\bmoonshinelib\b|import airkeys\.moonshinelib|"
                             r"from airkeys\.moonshinelib|from \. import moonshinelib|from \.moonshinelib)",
                             text, re.M):
                    users.append(name)
        self.assertEqual(users, ["voice_worker.py"])


if __name__ == "__main__":
    unittest.main()
