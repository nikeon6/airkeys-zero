"""The ctypes binding for libvosk (vosklib) against a fake library: every
function gets its argtypes and restype, values go through those argtypes
the way ctypes converts them, NULL handles and -1 raise VoskError, results
are decoded as UTF-8, and malloc_trim follows every free. Also the
provenance pins in scripts/fetch-vosk.sh, and that only the voice worker
imports vosklib. Nothing here loads a real libvosk, and it runs on Windows."""

import ast
import ctypes
import os
import re
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys import vosklib  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
SOURCE = os.path.join(ROOT, "airkeys", "vosklib.py")
FETCH = os.path.join(ROOT, "scripts", "fetch-vosk.sh")
MODEL_H = 0x7FFF_DEAD_BEEF_1000        # above 32 bits: a C int restype would cut it
REC_H = 0x7FFF_CAFE_F00D_2000

# vosk_api.h: (restype, argtypes) of each function the binding uses.
SIGNATURES = {
    "vosk_set_log_level": (None, (ctypes.c_int,)),
    "vosk_model_new": (ctypes.c_void_p, (ctypes.c_char_p,)),
    "vosk_model_free": (None, (ctypes.c_void_p,)),
    "vosk_recognizer_new": (ctypes.c_void_p, (ctypes.c_void_p, ctypes.c_float)),
    "vosk_recognizer_set_words": (None, (ctypes.c_void_p, ctypes.c_int)),
    "vosk_recognizer_accept_waveform": (ctypes.c_int, (ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int)),
    "vosk_recognizer_result": (ctypes.c_char_p, (ctypes.c_void_p,)),
    "vosk_recognizer_partial_result": (ctypes.c_char_p, (ctypes.c_void_p,)),
    "vosk_recognizer_final_result": (ctypes.c_char_p, (ctypes.c_void_p,)),
    "vosk_recognizer_free": (None, (ctypes.c_void_p,)),
}


class FakeFn:
    """A foreign function: converts its arguments through argtypes, as
    ctypes does (a wrong type raises), and records the converted values."""

    def __init__(self, lib, name):
        self.lib, self.name = lib, name
        self.argtypes = self.restype = "unset"

    def __call__(self, *args):
        assert self.argtypes != "unset" and self.restype != "unset", self.name + " called untyped"
        assert len(args) == len(self.argtypes), self.name
        values = []
        for t, a in zip(self.argtypes, args):
            t.from_param(a)             # raises on a type ctypes would refuse
            # The value C would see (a char* is kept whole: PCM has NULs).
            values.append(a if t is ctypes.c_char_p else t(a).value)
        self.lib.calls.append((self.name, tuple(values)))
        return self.lib.behaviour[self.name](*values)


class FakeLib:
    def __init__(self, path, mode=None, **behaviour):
        self.path, self.mode = path, mode
        self.calls = []
        self.fns = {}
        self.behaviour = {
            "vosk_set_log_level": lambda level: None,
            "vosk_model_new": lambda path: MODEL_H,
            "vosk_model_free": lambda h: None,
            "vosk_recognizer_new": lambda model, rate: REC_H,
            "vosk_recognizer_set_words": lambda h, on: None,
            "vosk_recognizer_accept_waveform": lambda h, data, n: 0,
            "vosk_recognizer_result": lambda h: b'{"text": "hola"}',
            "vosk_recognizer_partial_result": lambda h: b'{"partial": "ho"}',
            "vosk_recognizer_final_result": lambda h: b'{"text": ""}',
            "vosk_recognizer_free": lambda h: None,
        }
        self.behaviour.update(behaviour)

    def __getattr__(self, name):
        if name not in self.behaviour:
            raise AttributeError(name)
        return self.fns.setdefault(name, FakeFn(self, name))

    def names(self):
        return [c[0] for c in self.calls]


def open_lib(**behaviour):
    made = []

    def cdll(path, mode=None):
        made.append(FakeLib(path, mode, **behaviour))
        return made[0]

    lib = vosklib.Lib("/usr/lib/airkeys-zero/libvosk.so", cdll=cdll, check=False)
    return lib, made[0]


class Trims(unittest.TestCase):
    """Counts malloc_trim calls instead of calling glibc."""

    def setUp(self):
        self.trims = []
        patcher = mock.patch.object(vosklib, "malloc_trim", lambda cdll=None: self.trims.append(1) or 1)
        patcher.start()
        self.addCleanup(patcher.stop)


class LibTest(Trims):
    def test_every_function_typed(self):
        lib, fake = open_lib()
        for name, (restype, argtypes) in SIGNATURES.items():
            fn = fake.fns[name]
            self.assertIs(fn.restype, restype, name)
            self.assertEqual(tuple(fn.argtypes), argtypes, name)
        self.assertEqual(set(fake.fns), set(SIGNATURES))

    def test_loaded_now_and_local(self):
        _, fake = open_lib()
        self.assertEqual(fake.path, "/usr/lib/airkeys-zero/libvosk.so")
        if hasattr(os, "RTLD_NOW"):
            self.assertEqual(fake.mode, os.RTLD_NOW | os.RTLD_LOCAL)

    def test_relative_path_refused(self):
        with self.assertRaises(vosklib.VoskError):
            vosklib.Lib("libvosk.so", cdll=FakeLib, check=False)
        with self.assertRaises(vosklib.VoskError):
            vosklib.Lib("libvosk.so", cdll=FakeLib)

    def test_load_failure_is_vosk_error(self):
        def cdll(path, mode=None):
            raise OSError("libatomic.so.1: cannot open shared object file")
        with self.assertRaises(vosklib.VoskError) as cm:
            vosklib.Lib("/x/libvosk.so", cdll=cdll, check=False)
        self.assertIn("libatomic", str(cm.exception))

    def test_missing_symbol_is_vosk_error(self):
        def cdll(path, mode=None):
            lib = FakeLib(path, mode)
            del lib.behaviour["vosk_recognizer_set_words"]
            return lib
        with self.assertRaises(vosklib.VoskError):
            vosklib.Lib("/x/libvosk.so", cdll=cdll, check=False)


class CheckLibraryTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))
        self.path = os.path.join(self.dir, "libvosk.so")
        with open(self.path, "wb") as f:
            f.write(b"\x7fELF")

    def fake_stat(self, mode, uid=0):
        real = os.stat(self.path)
        values = list(real)
        values[0], values[4] = stat.S_IFREG | mode, uid
        return mock.patch.object(vosklib.os, "stat", lambda p: os.stat_result(values))

    def test_root_owned_0644_ok(self):
        with self.fake_stat(0o644):
            vosklib.check_library(self.path)

    def test_writable_by_others_refused(self):
        for mode in (0o664, 0o646, 0o666):
            with self.fake_stat(mode), self.assertRaises(vosklib.VoskError):
                vosklib.check_library(self.path)

    def test_other_users_file_refused(self):
        with self.fake_stat(0o644, uid=4242), mock.patch.object(vosklib.os, "geteuid", lambda: 1000,
                                                                 create=True):
            with self.assertRaises(vosklib.VoskError):
                vosklib.check_library(self.path)

    def test_missing_and_not_regular(self):
        with self.assertRaises(vosklib.VoskError):
            vosklib.check_library(os.path.join(self.dir, "nothing.so"))
        with self.assertRaises(vosklib.VoskError):
            vosklib.check_library(self.dir)

    @unittest.skipUnless(hasattr(os, "geteuid"), "POSIX permissions")
    def test_real_file(self):
        os.chmod(self.path, 0o644)
        vosklib.check_library(self.path)
        os.chmod(self.path, 0o666)
        with self.assertRaises(vosklib.VoskError):
            vosklib.check_library(self.path)

    def test_the_check_both_bindings_share(self):
        # (tests/test_libcheck.py: the rules, also in a sandbox.)
        with mock.patch.object(vosklib.libcheck, "check_library") as check:
            vosklib.check_library(self.path)
        check.assert_called_once_with(self.path, "libvosk", vosklib.VoskError)

    def test_lib_checks_by_default(self):
        os.chmod(self.path, 0o644)
        with self.fake_stat(0o666), self.assertRaises(vosklib.VoskError):
            vosklib.Lib(self.path, cdll=FakeLib)


class ModelTest(Trims):
    def test_quiet_before_loading(self):
        lib, fake = open_lib()
        model = vosklib.Model(lib, "/home/u/.local/share/airkeys-zero/models/m")
        self.assertEqual(fake.calls[0], ("vosk_set_log_level", (-1,)))
        self.assertEqual(fake.calls[1], ("vosk_model_new", (b"/home/u/.local/share/airkeys-zero/models/m",)))
        self.assertEqual(model.h, MODEL_H)

    def test_non_ascii_path_encoded(self):
        lib, fake = open_lib()
        vosklib.Model(lib, "/home/u/modelos/español")
        self.assertEqual(fake.calls[1][1][0], os.fsencode("/home/u/modelos/español"))

    def test_null_model_raises(self):
        for null in (None, 0):
            lib, _ = open_lib(vosk_model_new=lambda path, null=null: null)
            with self.assertRaises(vosklib.VoskError):
                vosklib.Model(lib, "/m")

    def test_close_frees_once_then_trims(self):
        lib, fake = open_lib()
        model = vosklib.Model(lib, "/m")
        model.close()
        model.close()
        self.assertEqual(fake.names().count("vosk_model_free"), 1)
        self.assertEqual(fake.calls[-1], ("vosk_model_free", (MODEL_H,)))
        self.assertEqual(len(self.trims), 1)


class RecognizerTest(Trims):
    def make(self, words=False, rate=16000, **behaviour):
        lib, fake = open_lib(**behaviour)
        model = vosklib.Model(lib, "/m")
        return vosklib.Recognizer(model, rate, words=words), fake

    def test_rate_is_a_c_float_and_handles_are_64_bit(self):
        rec, fake = self.make(rate=16000)
        call = [c for c in fake.calls if c[0] == "vosk_recognizer_new"][0]
        self.assertEqual(call[1], (MODEL_H, 16000.0))
        self.assertIsInstance(call[1][1], float)
        self.assertEqual(rec.h, REC_H)

    def test_words_on_request(self):
        _, fake = self.make()
        self.assertNotIn("vosk_recognizer_set_words", fake.names())
        _, fake = self.make(words=True)
        self.assertIn(("vosk_recognizer_set_words", (REC_H, 1)), fake.calls)

    def test_null_recognizer_raises(self):
        with self.assertRaises(vosklib.VoskError):
            self.make(vosk_recognizer_new=lambda m, r: None)

    def test_closed_model_refused(self):
        lib, fake = open_lib()
        model = vosklib.Model(lib, "/m")
        model.close()
        with self.assertRaises(vosklib.VoskError):
            vosklib.Recognizer(model)
        self.assertNotIn("vosk_recognizer_new", fake.names())

    def test_accept(self):
        answers = iter([0, 1, -1])
        rec, fake = self.make(vosk_recognizer_accept_waveform=lambda h, d, n: next(answers))
        pcm = b"\x01\x00" * 2000
        self.assertFalse(rec.accept(pcm))
        self.assertTrue(rec.accept(pcm))
        with self.assertRaises(vosklib.VoskError):
            rec.accept(pcm)
        self.assertEqual(fake.calls[-1], ("vosk_recognizer_accept_waveform", (REC_H, pcm, 4000)))
        with self.assertRaises(ValueError):
            rec.accept(b"\x00\x00\x00")

    def test_results_decoded_as_utf8(self):
        rec, _ = self.make(
            vosk_recognizer_result=lambda h: '{"text": "canción pingüino"}'.encode("utf-8"),
            vosk_recognizer_partial_result=lambda h: '{"partial": "año"}'.encode("utf-8"),
            vosk_recognizer_final_result=lambda h: b'{"text": "caf\xc3"}')
        self.assertEqual(rec.result(), {"text": "canción pingüino"})
        self.assertEqual(rec.partial(), {"partial": "año"})
        self.assertEqual(rec.final(), {"text": "caf�"})        # never a crash

    def test_bad_results_raise_without_the_text(self):
        for raw in (None, b"la frase secreta", b'["la frase secreta"]'):
            rec, _ = self.make(vosk_recognizer_result=lambda h, raw=raw: raw)
            with self.assertRaises(vosklib.VoskError) as cm:
                rec.result()
            self.assertNotIn("secreta", str(cm.exception))

    def test_close_frees_then_trims(self):
        order = []
        rec, fake = self.make(vosk_recognizer_free=lambda h: order.append("free"))
        with mock.patch.object(vosklib, "malloc_trim", lambda cdll=None: order.append("trim")):
            rec.close()
            rec.close()
        self.assertEqual(order, ["free", "trim"])
        self.assertIn(("vosk_recognizer_free", (REC_H,)), fake.calls)
        self.assertIsNone(rec.h)


class MallocTrimTest(unittest.TestCase):
    def test_calls_glibc_with_zero(self):
        calls = []

        class Libc:
            def __init__(self, name):
                self.name = name
                self.malloc_trim = FakeFnLibc(calls)

        with mock.patch.object(vosklib, "_libc", []):
            self.assertEqual(vosklib.malloc_trim(cdll=Libc), 1)
            self.assertEqual(vosklib.malloc_trim(cdll=Libc), 1)
        self.assertEqual(calls, [0, 0])

    def test_no_glibc_is_not_an_error(self):
        def cdll(name):
            raise OSError("not found")
        with mock.patch.object(vosklib, "_libc", []):
            self.assertEqual(vosklib.malloc_trim(cdll=cdll), 0)


class FakeFnLibc:
    def __init__(self, calls):
        self.calls = calls
        self.argtypes = self.restype = None

    def __call__(self, pad):
        assert self.argtypes == (ctypes.c_size_t,) and self.restype is ctypes.c_int
        ctypes.c_size_t.from_param(pad)
        self.calls.append(ctypes.c_size_t(pad).value)
        return 1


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
        self.assertEqual(names, {"airkeys", "ctypes", "json", "os"})    # (airkeys: libcheck)

    def test_only_the_worker_imports_it(self):
        """libvosk is only ever loaded in the worker process, never by the
        app, airkeysd or the root helpers."""
        pkg = os.path.join(ROOT, "airkeys")
        users = []
        for name in sorted(os.listdir(pkg)):
            if name.endswith(".py") and name != "vosklib.py":
                with open(os.path.join(pkg, name), encoding="utf-8") as f:
                    text = f.read()
                if re.search(r"^\s*(from airkeys import .*\bvosklib\b|import airkeys\.vosklib|"
                             r"from airkeys\.vosklib|from \. import vosklib|from \.vosklib)", text, re.M):
                    users.append(name)
        self.assertEqual(users, ["voice_worker.py"])


class FetchPinsTest(unittest.TestCase):
    """scripts/fetch-vosk.sh: the pins are whole sha256 values (the values
    measured on the official files) and every download is HTTPS only."""

    def setUp(self):
        with open(FETCH, encoding="utf-8") as f:
            self.text = f.read()

    def pin(self, name):
        m = re.search(r"^%s=([0-9a-f]+)$" % name, self.text, re.M)
        self.assertIsNotNone(m, name)
        return m.group(1)

    def test_pins(self):
        self.assertEqual(self.pin("WHEEL_SHA256"),
                         "54efb47dd890e544e9e20f0316413acec7f8680d04ec095c6140ab4e70262704")
        self.assertEqual(self.pin("ZIP_SHA256"),
                         "45e95d37755deb07568e79497d7feba8c03aee5a9e071df29961aa023fd94541")
        self.assertEqual(self.pin("SO_SHA256"),
                         "0e9df29f060a93cf3df3263a4d3635e1b75688a5fd84e86ade1599372e3c9597")
        self.assertEqual(self.pin("PATCHED_SHA256"),
                         "a860aee40b01d5680cbad8736c1f4b2e015034b4dd318c4c6f14d0ce95bce502")

    def test_https_only_and_strict(self):
        self.assertIn("set -euo pipefail", self.text)
        self.assertIn("--proto =https", self.text)
        url = re.search(r"^WHEEL_URL=(\S+)$", self.text, re.M).group(1)
        self.assertTrue(url.startswith("https://files.pythonhosted.org/"))
        self.assertTrue(url.endswith("/vosk-0.3.45-py3-none-manylinux2014_aarch64.whl"))
        self.assertIn("python3 -I", self.text)
        self.assertIn(".cache/vosk/libvosk.so", self.text)

    def test_lf_line_endings(self):
        with open(FETCH, "rb") as f:
            self.assertNotIn(b"\r\n", f.read())


if __name__ == "__main__":
    unittest.main()
