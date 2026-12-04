"""The voice models: the pins, the safe download and unzip, the conf
rewrite, the marker, removal and the fake backend (no network: fake
openers and small stand-in models; the real zips' pins are only checked
for consistency)."""

import errno
import hashlib
import io
import json
import math
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import warnings
import zipfile
from email.message import Message
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys import store, voicemodels as vm  # noqa: E402

POSIX = os.name == "posix"
MIB = 1024 * 1024

# The conf/model.conf of each real zip, as shipped (its sha256 is pinned).
STOCK_CONF = {
    "es": (b"--min-active=200\n--max-active=4000\n--beam=11.0\n--lattice-beam=4.0\n"
           b"--acoustic-scale=1.0\n--frame-subsampling-factor=3\n"
           b"--endpoint.silence-phones=1:2:3:4:5:6:7:8:9:10\n"
           b"--endpoint.rule2.min-trailing-silence=0.5\n"
           b"--endpoint.rule3.min-trailing-silence=1.0\n"
           b"--endpoint.rule4.min-trailing-silence=2.0\n"),
    "en": (b"--min-active=200\n--max-active=3000\n--beam=10.0\n--lattice-beam=2.0\n"
           b"--acoustic-scale=1.0\n--frame-subsampling-factor=3\n"
           b"--endpoint.silence-phones=1:2:3:4:5:6:7:8:9:10\n"
           b"--endpoint.rule2.min-trailing-silence=0.5\n"
           b"--endpoint.rule3.min-trailing-silence=0.75\n"
           b"--endpoint.rule4.min-trailing-silence=1.0\n"),
}

NAME = "vosk-model-test-0.1"
# A small stand-in model with the real layout (folders, ivector, conf).
FILES = {
    "README": b"A test model.\n",
    "am/final.mdl": bytes(range(256)) * 300,
    "conf/model.conf": STOCK_CONF["es"],
    "conf/mfcc.conf": b"--use-energy=false\n",
    "graph/Gr.fst": os.urandom(5000),
    "graph/phones/word_boundary.int": b"1 nonword\n",
    "ivector/final.ie": b"\0" * 20000,
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def build_zip(entries, compression=zipfile.ZIP_DEFLATED):
    """entries: (name, data or None for a folder, unix mode)."""
    buf = io.BytesIO()
    with warnings.catch_warnings(), zipfile.ZipFile(buf, "w", compression) as z:
        warnings.simplefilter("ignore")     # duplicate names are one of the attacks
        for name, data, mode in entries:
            zi = zipfile.ZipInfo(name)
            zi.external_attr = mode << 16
            if data is None:
                z.writestr(zi, b"")
            else:
                zi.compress_type = compression
                z.writestr(zi, data)
    return buf.getvalue()


def real_layout(files=None, name=NAME):
    """The entries of a zip laid out like the real ones: the top folder and
    every folder entry before its files."""
    files = FILES if files is None else files
    entries, made = [(name + "/", None, 0o40755)], set()
    for rel, data in files.items():
        parts = rel.split("/")[:-1]
        for k in range(1, len(parts) + 1):
            d = "/".join(parts[:k])
            if d not in made:
                made.add(d)
                entries.append(("%s/%s/" % (name, d), None, 0o40755))
        entries.append(("%s/%s" % (name, rel), data, 0o100644))
    return entries


def model_for(zip_bytes, files=None, name=NAME, lang="xx"):
    """A catalog entry pinned to zip_bytes and to files' contents."""
    files = FILES if files is None else files
    tuned = vm.tuned_conf(files["conf/model.conf"])
    return {"lang": lang, "name": name, "url": vm.RELEASE + name + ".zip",
            "size": len(zip_bytes), "sha256": sha(zip_bytes),
            "files": {rel: (len(d), sha(d)) for rel, d in files.items()},
            "conf": (len(tuned), sha(tuned)), "zip_mb": 1, "disk_mb": 1, "free_mb": 1,
            "need_mb": 1}


class FakeResponse:
    def __init__(self, body, headers=None, url=None, status=200):
        self.body = io.BytesIO(body)
        self.headers = Message()
        for k, v in (headers or {}).items():
            self.headers[k] = v
        self.url = url or "https://release-assets.githubusercontent.com/x"
        self.status, self.closed = status, False

    def read1(self, n=-1):
        return self.body.read(min(n, 4000) if n >= 0 else 4000)

    def geturl(self):
        return self.url

    def close(self):
        self.closed = True


class FakeOpener:
    def __init__(self, *answers):
        self.answers, self.requests = list(answers), []

    def open(self, req, timeout=None):
        self.requests.append(req)
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "share", "airkeys-zero", "models")
        self.free = 10 ** 12

    def models(self, zip_bytes, model=None, opener=None, response=None):
        model = model or model_for(zip_bytes)
        if opener is None:
            response = response or FakeResponse(zip_bytes, {"Content-Length": str(len(zip_bytes))})
            opener = FakeOpener(response)
        self.opener = opener
        return vm.Models(self.root, catalog={"xx": model}, opener=opener,
                         disk_free=lambda path: self.free)

    def install_code(self, models, **kw):
        with self.assertRaises(vm.InstallError) as cm:
            models.install("xx", **kw)
        return cm.exception.code

    def left(self):
        return sorted(os.listdir(self.root)) if os.path.isdir(self.root) else []


# ------------------------------------------------------------------ the pins
class PinsTest(unittest.TestCase):
    def test_catalog_complete(self):
        self.assertEqual(vm.LANGS, ("es", "en"))
        self.assertEqual(set(vm.MODELS), set(vm.LANGS))
        keys = {"lang", "name", "url", "size", "sha256", "files", "conf", "zip_mb", "disk_mb",
                "free_mb", "need_mb"}
        for lang, m in vm.MODELS.items():
            self.assertEqual(set(m), keys, lang)
            self.assertEqual(m["lang"], lang)
            self.assertEqual(m["url"], vm.RELEASE + m["name"] + ".zip")
            parts = urllib.parse.urlsplit(m["url"])
            self.assertEqual((parts.scheme, parts.hostname), ("https", "github.com"))
            self.assertIn(parts.hostname, vm.ALLOWED_HOSTS)
            self.assertRegex(m["sha256"], r"^[0-9a-f]{64}$")
            # store.download refuses anything over MAX_DEB.
            self.assertTrue(0 < m["size"] <= store.MAX_DEB)
            self.assertEqual(len(m["files"]), 14)
            for rel, (size, digest) in m["files"].items():
                self.assertIsInstance(size, int)
                self.assertRegex(digest, r"^[0-9a-f]{64}$")
                self.assertNotIn("\\", rel)
                self.assertNotIn(":", rel)
                self.assertFalse(rel.startswith("/"))
                self.assertTrue(all(p not in ("", ".", "..") for p in rel.split("/")), rel)
            for needed in ("am/final.mdl", "graph/Gr.fst", "graph/HCLr.fst", vm.CONF,
                           "conf/mfcc.conf", "ivector/final.ie", "ivector/final.dubm"):
                self.assertIn(needed, m["files"])
            # A real zip (20 entries) fits the entry cap.
            self.assertLessEqual(len(m["files"]) + len(vm._dirs(m["files"])) + 1, vm.MAX_ENTRIES)

    def test_pinned_values(self):
        es, en = vm.MODELS["es"], vm.MODELS["en"]
        self.assertEqual((es["name"], es["size"]), ("vosk-model-small-es-0.42", 39817833))
        self.assertEqual(es["sha256"], "09b239888f633ef2f0b4e09736e3d9936acfd810bc65d53fad45261762c6511f")
        self.assertEqual((en["name"], en["size"]), ("vosk-model-small-en-us-0.15", 41205931))
        self.assertEqual(en["sha256"], "30f26242c4eb449f948e42cb302dd7a686cb29a3423a8367f99ff41780942498")
        self.assertEqual(vm.RELEASE, "https://github.com/nikeon6/airkeys-zero/releases/download/voice-models-1/")
        self.assertEqual((es["need_mb"], en["need_mb"]), (125, 150))
        self.assertEqual(vm.LICENSE, "Apache-2.0")

    def test_sizes_for_the_screens(self):
        for m in vm.MODELS.values():
            total = sum(size for size, _ in m["files"].values())
            self.assertEqual(m["zip_mb"], round(m["size"] / 1e6))
            self.assertEqual(m["disk_mb"], math.ceil(total / MIB))
            # The zip and the unpacked model coexist during an install.
            self.assertGreaterEqual(m["free_mb"] * MIB, m["size"] + total + 10 * MIB)
        self.assertEqual([vm.MODELS[l]["zip_mb"] for l in vm.LANGS], [40, 41])
        self.assertEqual([vm.MODELS[l]["disk_mb"] for l in vm.LANGS], [58, 68])
        self.assertEqual([vm.MODELS[l]["free_mb"] for l in vm.LANGS], [110, 122])

    def test_conf_pins(self):
        for lang, m in vm.MODELS.items():
            stock = STOCK_CONF[lang]
            self.assertEqual((len(stock), sha(stock)), m["files"][vm.CONF], lang)
            tuned = vm.tuned_conf(stock)
            self.assertEqual((len(tuned), sha(tuned)), m["conf"], lang)


class TunedConfTest(unittest.TestCase):
    def test_only_three_keys_change(self):
        for stock in STOCK_CONF.values():
            before = stock.decode().splitlines()
            after = vm.tuned_conf(stock).decode().splitlines()
            self.assertEqual(len(before), len(after))
            changed = {a.split("=")[0]: a.split("=")[1] for b, a in zip(before, after) if a != b}
            for key, value in vm.TUNED:
                self.assertIn("%s=%s" % (key, value), after)
            self.assertLessEqual(set(changed), {"--max-active", "--beam", "--lattice-beam"})
            # The endpoint rules and the rest stay the model's own.
            self.assertEqual([l for l in before if l.startswith(("--endpoint", "--min-active",
                                                                 "--acoustic", "--frame"))],
                             [l for l in after if l.startswith(("--endpoint", "--min-active",
                                                                "--acoustic", "--frame"))])
        out = vm.tuned_conf(STOCK_CONF["es"]).decode()
        self.assertIn("--max-active=700\n--beam=8.0\n--lattice-beam=2.0\n", out)
        self.assertIn("--endpoint.rule4.min-trailing-silence=2.0\n", out)

    def test_missing_key_added(self):
        out = vm.tuned_conf(b"--min-active=200\n--beam=13.0\n").decode()
        self.assertEqual(out, "--min-active=200\n--beam=8.0\n--max-active=700\n--lattice-beam=2.0\n")


class ModelsDirTest(unittest.TestCase):
    def test_xdg(self):
        home = os.path.abspath(os.sep + "home-x")
        data = os.path.abspath(os.sep + "data-x")
        self.assertEqual(vm.models_dir({"HOME": home, "XDG_DATA_HOME": data}),
                         os.path.join(data, "airkeys-zero", "models"))
        for rel in ("", "relative/share"):
            self.assertEqual(vm.models_dir({"HOME": home, "XDG_DATA_HOME": rel}),
                             os.path.join(home, ".local", "share", "airkeys-zero", "models"))
        self.assertEqual(vm.models_dir({"HOME": home}),
                         os.path.join(home, ".local", "share", "airkeys-zero", "models"))

    def test_shortcuts_use_the_environment(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        env = {"XDG_DATA_HOME": tmp}
        self.assertEqual(vm.model_path("es", env),
                         os.path.join(tmp, "airkeys-zero", "models", "vosk-model-small-es-0.42"))
        self.assertFalse(vm.installed("es", env))
        self.assertFalse(vm.installed("fr", env))


# ------------------------------------------------------------------ install
class InstallTest(Base):
    def setUp(self):
        super().setUp()
        self.zip = build_zip(real_layout())

    def test_success(self):
        models = self.models(self.zip)
        calls = []
        path = models.install("xx", progress=lambda *a: calls.append(a))
        self.assertEqual(path, os.path.join(self.root, NAME))
        self.assertTrue(models.installed("xx"))
        self.assertEqual(self.left(), [NAME])          # no .part, no unzip folder
        for rel, data in FILES.items():
            with open(os.path.join(path, *rel.split("/")), "rb") as f:
                got = f.read()
            self.assertEqual(got, vm.tuned_conf(data) if rel == vm.CONF else data, rel)
        with open(os.path.join(path, vm.MARKER), "rb") as f:
            marker = json.loads(f.read())
        self.assertEqual(marker, {"format": 1, "lang": "xx", "name": NAME,
                                  "zip_sha256": sha(self.zip),
                                  "conf_sha256": models.catalog["xx"]["conf"][1]})
        self.assertFalse(os.path.exists(os.path.join(path, "conf", "model.conf.new")))
        # Progress: download (ending at the full size), check, then install.
        phases = [c[0] for c in calls]
        self.assertEqual(phases[0], "download")
        self.assertEqual(sorted(set(phases), key=phases.index), ["download", "check", "install"])
        downloads = [c for c in calls if c[0] == "download"]
        self.assertEqual(downloads[-1][1:], (len(self.zip), len(self.zip)))
        self.assertLessEqual(len(downloads), 102)
        total = sum(len(d) for d in FILES.values())
        self.assertEqual([c for c in calls if c[0] == "install"][-1][1:], (total, total))
        # One plain GET of the pinned address, with only AirKeys' User-Agent.
        req = self.opener.requests[0]
        self.assertEqual(req.full_url, vm.RELEASE + NAME + ".zip")
        self.assertEqual(req.get_header("User-agent"), store.USER_AGENT)

    @unittest.skipUnless(POSIX, "file modes")
    def test_private_modes(self):
        path = self.models(self.zip).install("xx")
        self.assertEqual(stat.S_IMODE(os.stat(self.root).st_mode) & 0o077, 0)
        for dirpath, dirnames, filenames in os.walk(path):
            self.assertEqual(stat.S_IMODE(os.stat(dirpath).st_mode), 0o700, dirpath)
            for fn in filenames:
                self.assertEqual(stat.S_IMODE(os.stat(os.path.join(dirpath, fn)).st_mode), 0o600, fn)

    def test_reinstall_replaces_the_old_folder(self):
        old = os.path.join(self.root, NAME)
        os.makedirs(os.path.join(old, "junk"))
        self.models(self.zip).install("xx")
        self.assertEqual(self.left(), [NAME])
        self.assertFalse(os.path.exists(os.path.join(old, "junk")))
        self.assertTrue(self.models(self.zip).installed("xx"))

    def test_free_space_checked_first(self):
        models = self.models(self.zip)
        self.free = models.catalog["xx"]["free_mb"] * MIB - 1
        self.assertEqual(self.install_code(models), "space")
        self.assertEqual(self.opener.requests, [])     # nothing downloaded
        self.free = models.catalog["xx"]["free_mb"] * MIB
        models.install("xx")

    def test_space_runs_out_while_writing(self):
        def full(url, fileobj, size, **kw):
            raise OSError(errno.ENOSPC, "No space left on device")
        models = vm.Models(self.root, catalog={"xx": model_for(self.zip)}, download=full,
                           disk_free=lambda p: self.free)
        self.assertEqual(self.install_code(models), "space")
        self.assertEqual(self.left(), [])

    def test_disk_full_with_bytes_still_buffered(self):
        # The .part is a buffered file: closing it flushes again, which fails
        # again on a full disk. The .part must go all the same (else it keeps
        # the disk full until the next install).
        real_new_file = vm._new_file

        class FullOnClose:
            def __init__(self, f):
                self.f = f

            def __getattr__(self, name):
                return getattr(self.f, name)

            def close(self):
                self.f.close()
                raise OSError(errno.ENOSPC, "No space left on device")

        def new_file(path, mode="wb"):
            f = real_new_file(path, mode)
            return FullOnClose(f) if path.endswith(".part") else f

        def full(url, fileobj, size, **kw):
            fileobj.write(b"x" * 100)                 # still in the file's buffer
            raise OSError(errno.ENOSPC, "No space left on device")

        models = vm.Models(self.root, catalog={"xx": model_for(self.zip)}, download=full,
                           disk_free=lambda p: self.free)
        with mock.patch.object(vm, "_new_file", new_file):
            self.assertEqual(self.install_code(models), "space")
        self.assertEqual(self.left(), [])

    @unittest.skipUnless(POSIX, "file modes")
    def test_private_modes_in_the_spanish_zips_order(self):
        # The real Spanish zip has graph/phones/word_boundary.int before any
        # other graph/ file (and folder entries are skipped): 'graph' is
        # made as the parent of 'graph/phones', and must be 0700 too.
        files = {"graph/phones/word_boundary.int": FILES["graph/phones/word_boundary.int"]}
        files.update((rel, data) for rel, data in FILES.items() if rel not in files)
        zip_bytes = build_zip(real_layout(files))
        old = os.umask(0o022)
        try:
            path = self.models(zip_bytes, model_for(zip_bytes, files)).install("xx")
        finally:
            os.umask(old)
        for dirpath, dirnames, filenames in os.walk(path):
            self.assertEqual(stat.S_IMODE(os.stat(dirpath).st_mode), 0o700, dirpath)
            for fn in filenames:
                self.assertEqual(stat.S_IMODE(os.stat(os.path.join(dirpath, fn)).st_mode), 0o600, fn)

    def test_stale_leftovers_removed(self):
        os.makedirs(self.root)
        stale = [".dl-0123.part", ".unzip-abc", ".old-def"]
        with open(os.path.join(self.root, stale[0]), "wb") as f:
            f.write(b"x" * 100)
        for d in stale[1:]:
            os.makedirs(os.path.join(self.root, d, "graph"))
            with open(os.path.join(self.root, d, "graph", "Gr.fst"), "wb") as f:
                f.write(b"y")
        keep = ["keep.txt", "vosk-model-small-es-0.42"]
        with open(os.path.join(self.root, keep[0]), "w") as f:
            f.write("mine")
        os.makedirs(os.path.join(self.root, keep[1]))
        self.models(self.zip).install("xx")
        self.assertEqual(self.left(), sorted(keep + [NAME]))

    @unittest.skipUnless(POSIX, "symlinks")
    def test_stale_symlink_removed_not_followed(self):
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        with open(os.path.join(outside, "precious"), "w") as f:
            f.write("keep")
        os.makedirs(self.root)
        os.symlink(outside, os.path.join(self.root, ".unzip-evil"))
        self.models(self.zip).install("xx")
        self.assertEqual(self.left(), [NAME])
        self.assertTrue(os.path.exists(os.path.join(outside, "precious")))

    def test_offline(self):
        models = self.models(self.zip, opener=FakeOpener(urllib.error.URLError("no route")))
        self.assertEqual(self.install_code(models), "offline")
        self.assertEqual(self.left(), [])

    def test_http_error_is_bad(self):
        err = urllib.error.HTTPError(vm.RELEASE, 404, "Not Found", Message(), io.BytesIO(b""))
        models = self.models(self.zip, opener=FakeOpener(err))
        self.assertEqual(self.install_code(models), "bad")
        self.assertEqual(self.left(), [])

    def test_other_size_or_bytes_is_bad(self):
        other = bytearray(self.zip)
        other[len(other) // 2] ^= 1
        for resp in (FakeResponse(self.zip + b"x"),                                  # more data
                     FakeResponse(self.zip[:-1]),                                    # cut short
                     FakeResponse(self.zip, {"Content-Length": str(len(self.zip) + 1)}),
                     FakeResponse(bytes(other))):                                    # same size
            models = self.models(self.zip, response=resp)
            self.assertEqual(self.install_code(models), "bad")
            self.assertEqual(self.left(), [])
            self.assertTrue(resp.closed)

    def test_flipped_byte_inside_a_pinned_zip(self):
        """A zip swapped after its hash was taken: even when the zip's own
        pin matches, every file still has its own."""
        files = dict(FILES)
        files["am/final.mdl"] = bytes([FILES["am/final.mdl"][0] ^ 1]) + FILES["am/final.mdl"][1:]
        tampered = build_zip(real_layout(files))
        model = model_for(tampered)
        model["files"] = model_for(self.zip)["files"]      # the true per-file pins
        self.assertEqual(self.install_code(self.models(tampered, model)), "bad")
        self.assertEqual(self.left(), [])

    def test_cancel_during_download(self):
        zip_bytes = build_zip(real_layout(dict(FILES, **{"graph/Gr.fst": os.urandom(60000)})))
        state = {"n": 0}

        def progress(phase, done, total):
            state["n"] += 1

        models = self.models(zip_bytes)
        code = self.install_code(models, progress=progress, cancelled=lambda: state["n"] >= 3)
        self.assertEqual(code, "cancelled")
        self.assertEqual(self.left(), [])
        self.assertFalse(models.installed("xx"))
        self.assertTrue(self.opener.requests)

    def test_cancel_during_unpack(self):
        phases = []
        models = self.models(self.zip)
        code = self.install_code(models, progress=lambda p, d, t: phases.append(p),
                                 cancelled=lambda: "install" in phases)
        self.assertEqual(code, "cancelled")
        self.assertEqual(self.left(), [])

    def test_cancel_before_start(self):
        models = self.models(self.zip)
        self.assertEqual(self.install_code(models, cancelled=lambda: True), "cancelled")
        self.assertEqual(self.opener.requests, [])

    def test_unknown_language(self):
        with self.assertRaises(vm.InstallError) as cm:
            self.models(self.zip).install("fr")
        self.assertEqual(cm.exception.code, "error")

    def test_a_new_install_waits_for_a_cancelled_one(self):
        # A cancelled install only notices it once its connection is open:
        # DNS, connect, TLS and headers, for GitHub and again after its
        # redirect, can each take store.TIMEOUT. The next one waits for that,
        # and its own cancel is not ignored meanwhile.
        self.assertGreaterEqual(vm.BUSY_WAIT, 8 * store.TIMEOUT)
        models = self.models(self.zip)
        held, release = threading.Event(), threading.Event()

        def first():
            with vm._busy:
                held.set()
                release.wait(10)
        t = threading.Thread(target=first)
        t.start()
        self.addCleanup(t.join)
        self.addCleanup(release.set)
        held.wait(5)
        with mock.patch.object(vm, "BUSY_WAIT", 10), mock.patch.object(vm, "BUSY_STEP", 0.01):
            start = time.monotonic()
            code = self.install_code(models, cancelled=lambda: time.monotonic() - start > 0.1)
            self.assertEqual(code, "cancelled")
            self.assertLess(time.monotonic() - start, 2.0)
            threading.Timer(0.2, release.set).start()
            models.install("xx")                    # goes on once the first one ends
        self.assertTrue(models.installed("xx"))

    def test_one_install_at_a_time(self):
        models = self.models(self.zip)
        with mock.patch.object(vm, "BUSY_WAIT", 0.05):
            with vm._busy:
                self.assertEqual(self.install_code(models), "error")
        self.assertEqual(self.opener.requests, [])
        models.install("xx")

    def test_unwritable_folder_is_error(self):
        models = self.models(self.zip)
        os.makedirs(os.path.dirname(self.root))
        with open(self.root, "w") as f:      # a file where the folder should be
            f.write("x")
        self.assertIn(self.install_code(models), ("error", "space"))

    def test_conf_rewrite_checked_against_its_pin(self):
        model = model_for(self.zip)
        model["conf"] = (model["conf"][0], "0" * 64)
        self.assertEqual(self.install_code(self.models(self.zip, model)), "error")
        self.assertEqual(self.left(), [])

    def test_codes(self):
        self.assertEqual(vm.CODES, ("offline", "space", "bad", "cancelled", "error"))


# ------------------------------------------------------------------ hostile archives
class HostileArchiveTest(Base):
    """Each archive is pinned as it is (so the whole-zip check passes): only
    the member checks stand between it and the disk."""

    def refused(self, entries, files=None, compression=zipfile.ZIP_DEFLATED):
        zip_bytes = build_zip(entries, compression)
        model = model_for(zip_bytes, files)
        self.assertEqual(self.install_code(self.models(zip_bytes, model)), "bad")
        self.assertEqual(self.left(), [])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "evil.txt")))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "share", "evil.txt")))

    def good(self):
        return real_layout()

    def test_traversal(self):
        self.refused(self.good() + [(NAME + "/../../evil.txt", b"x", 0o100644)])
        self.refused(self.good() + [(NAME + "/graph/../../evil.txt", b"x", 0o100644)])
        self.refused(self.good() + [(NAME + "/./README2", b"x", 0o100644)])

    def test_absolute(self):
        self.refused(self.good() + [("/etc/evil", b"x", 0o100644)])
        self.refused(self.good() + [("C:/evil", b"x", 0o100644)])

    def test_other_top_folder(self):
        self.refused(self.good() + [("other/README", b"x", 0o100644)])
        self.refused(self.good() + [("other/", None, 0o40755)])
        self.refused(self.good() + [(NAME + "/extra/", None, 0o40755)])

    def test_symlink(self):
        entries = [e for e in self.good() if e[0] != NAME + "/README"]
        self.refused(entries + [(NAME + "/README", b"/etc/passwd", 0o120777)])

    def test_special_files(self):
        entries = [e for e in self.good() if e[0] != NAME + "/README"]
        self.refused(entries + [(NAME + "/README", FILES["README"], 0o010644)])    # fifo
        self.refused(entries + [(NAME + "/README", FILES["README"], 0o020644)])    # char device
        self.refused(self.good()[1:] + [(NAME + "/", None, 0o120777)])             # linked folder

    def test_unexpected_file(self):
        self.refused(self.good() + [(NAME + "/run.sh", b"#!/bin/sh\n", 0o100755)])

    def test_missing_file(self):
        self.refused([e for e in self.good() if e[0] != NAME + "/ivector/final.ie"])

    def test_duplicate(self):
        self.refused(self.good() + [(NAME + "/README", FILES["README"], 0o100644)])

    def test_bomb(self):
        """A member far bigger than its pin is refused from the zip's own
        directory, before anything is inflated."""
        entries = [e for e in self.good() if e[0] != NAME + "/README"]
        self.refused(entries + [(NAME + "/README", b"\0" * (8 << 20), 0o100644)])

    def test_backslash(self):
        self.refused(self.good() + [(NAME + "\\..\\evil", b"x", 0o100644)])

    def test_nul(self):
        self.refused(self.good() + [(NAME + "/READ\0ME", b"x", 0o100644)])

    def test_too_many_entries(self):
        files = dict(FILES)
        for k in range(vm.MAX_ENTRIES):
            files["graph/f%d" % k] = b"%d" % k
        self.refused(real_layout(files), files)

    def test_stored_is_fine_but_bzip2_is_not(self):
        zip_bytes = build_zip(self.good(), zipfile.ZIP_STORED)
        self.models(zip_bytes).install("xx")
        shutil.rmtree(self.root)
        self.refused(self.good(), compression=zipfile.ZIP_BZIP2)

    def test_encrypted_flag(self):
        zip_bytes = build_zip(self.good())
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
            info = z.getinfo(NAME + "/README")
        info.flag_bits |= 0x1
        with self.assertRaises(vm.Refused):
            vm.check_member(info, NAME, model_for(zip_bytes)["files"])

    def test_not_a_zip(self):
        junk = os.urandom(3000)
        self.assertEqual(self.install_code(self.models(junk)), "bad")
        self.assertEqual(self.left(), [])

    def test_check_member_directly(self):
        files = model_for(build_zip(self.good()))["files"]
        for name in (NAME + "/", NAME + "/graph/", NAME + "/graph/phones/"):
            self.assertIsNone(vm.check_member(zipfile.ZipInfo(name), NAME, files))
        info = zipfile.ZipInfo(NAME + "/README")
        info.file_size = len(FILES["README"])
        info.compress_type = zipfile.ZIP_DEFLATED
        self.assertEqual(vm.check_member(info, NAME, files), "README")
        info.file_size += 1
        with self.assertRaises(vm.Refused):
            vm.check_member(info, NAME, files)


# ------------------------------------------------------------------ installed / delete
class InstalledTest(Base):
    def setUp(self):
        super().setUp()
        self.zip = build_zip(real_layout())
        self.m = self.models(self.zip)
        self.path = self.m.install("xx")

    def test_installed(self):
        self.assertTrue(self.m.installed("xx"))
        self.assertEqual(self.m.path("xx"), self.path)
        self.assertFalse(self.m.installed("fr"))
        self.assertFalse(self.m.installed(None))

    def test_marker_missing_or_wrong(self):
        marker = os.path.join(self.path, vm.MARKER)
        with open(marker, "rb") as f:
            good = f.read()
        for bad in (b"", b"garbage", b"[]", json.dumps({"format": 1, "name": NAME,
                                                        "zip_sha256": "0" * 64}).encode(),
                    json.dumps({"format": 2, "name": NAME, "zip_sha256": sha(self.zip)}).encode(),
                    good + b" " * vm.MAX_MARKER):
            with open(marker, "wb") as f:
                f.write(bad)
            self.assertFalse(self.m.installed("xx"), bad[:40])
        os.unlink(marker)
        self.assertFalse(self.m.installed("xx"))
        with open(marker, "wb") as f:
            f.write(good)
        self.assertTrue(self.m.installed("xx"))

    def test_file_missing_or_other_size(self):
        target = os.path.join(self.path, "graph", "Gr.fst")
        with open(target, "ab") as f:
            f.write(b"x")
        self.assertFalse(self.m.installed("xx"))
        os.unlink(target)
        self.assertFalse(self.m.installed("xx"))
        os.makedirs(target)
        self.assertFalse(self.m.installed("xx"))

    def test_stock_conf_is_not_installed(self):
        with open(os.path.join(self.path, "conf", "model.conf"), "wb") as f:
            f.write(FILES["conf/model.conf"])
        self.assertFalse(self.m.installed("xx"))

    @unittest.skipUnless(POSIX, "symlinks")
    def test_symlinked_model_folder_is_not_installed(self):
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.rename(self.path, elsewhere)
        os.symlink(elsewhere, self.path)
        self.assertFalse(self.m.installed("xx"))
        target = os.path.join(elsewhere, "README")
        os.unlink(target)
        os.symlink(os.path.join(elsewhere, "README.x"), target)
        self.assertFalse(self.m.installed("xx"))

    def test_delete(self):
        self.assertTrue(self.m.delete("xx"))
        self.assertFalse(self.m.installed("xx"))
        self.assertEqual(self.left(), [])
        self.assertFalse(self.m.delete("xx"))

    @unittest.skipUnless(POSIX, "symlinks")
    def test_delete_never_follows_symlinks(self):
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        precious = os.path.join(outside, "precious")
        with open(precious, "w") as f:
            f.write("keep")
        # A link inside the model folder: removed, its target kept.
        os.symlink(outside, os.path.join(self.path, "link"))
        self.assertTrue(self.m.delete("xx"))
        self.assertTrue(os.path.exists(precious))
        # A link in the model folder's place: the link goes, not the target.
        os.symlink(outside, os.path.join(self.root, NAME))
        self.assertTrue(self.m.delete("xx"))
        self.assertFalse(os.path.lexists(os.path.join(self.root, NAME)))
        self.assertTrue(os.path.exists(precious))
        self.assertEqual(self.left(), [])


# ------------------------------------------------------------------ redirects
class RedirectTest(unittest.TestCase):
    def redirect(self, newurl):
        handler = vm._ReleaseRedirects()
        fp = mock.Mock()
        req = urllib.request.Request(vm.MODELS["es"]["url"])
        return handler.redirect_request(req, fp, 302, "Found", Message(), newurl), fp

    def test_allowed_hosts(self):
        for url in ("https://release-assets.githubusercontent.com/github-production-release-asset/1/x?y=1",
                    "https://objects.githubusercontent.com/a", "https://github.com/b",
                    "https://release-assets.githubusercontent.com:443/c"):
            new, fp = self.redirect(url)
            self.assertEqual(new.full_url, url)

    def test_refused(self):
        for url in ("http://release-assets.githubusercontent.com/x", "https://example.com/x",
                    "https://github.com.evil.example/x", "https://github.com:8443/x",
                    "ftp://github.com/x", "file:///etc/passwd", "https://alphacephei.com/x"):
            with self.assertRaises(store.RedirectRefused):
                self.redirect(url)

    def test_refused_redirect_is_bad(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        models = vm.Models(tmp, opener=FakeOpener(store.RedirectRefused("x")),
                           disk_free=lambda p: 10 ** 12)
        with self.assertRaises(vm.InstallError) as cm:
            models.install("es")
        self.assertEqual(cm.exception.code, "bad")
        self.assertEqual(os.listdir(tmp), [])

    def test_opener_is_https_only(self):
        opener = vm.make_opener()
        kinds = {type(h) for h in opener.handlers}
        self.assertIn(vm._ReleaseRedirects, kinds)
        for banned in (urllib.request.HTTPHandler, urllib.request.FileHandler,
                       urllib.request.FTPHandler, urllib.request.DataHandler,
                       urllib.request.ProxyHandler):
            self.assertNotIn(banned, kinds)
        self.assertEqual(vm._ReleaseRedirects.max_redirections, store.MAX_REDIRECTS)


# ------------------------------------------------------------------ the UI's job
class InstallJobTest(Base):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(vm, "log")
        self.log = patcher.start()
        self.addCleanup(patcher.stop)

    def test_ok(self):
        models = self.models(build_zip(real_layout()))
        job = models.start_install("xx")
        job.join(10)
        state = job.state()
        self.assertTrue(job.done())
        self.assertEqual((state["result"], state["phase"], state["lang"]), ("ok", "end", "xx"))
        self.assertEqual(state["path"], os.path.join(self.root, NAME))
        self.assertTrue(models.installed("xx"))

    def test_initial_state(self):
        models = self.models(build_zip(real_layout()))
        job = vm.InstallJob(models, "xx")
        self.assertEqual(job.state(), {"lang": "xx", "phase": "start", "done": 0,
                                       "total": models.catalog["xx"]["size"], "result": None,
                                       "path": None})
        self.assertFalse(job.done())

    def test_cancelled(self):
        gate = threading.Event()

        class Slow(vm.Models):
            def install(self, lang, progress=None, cancelled=None):
                progress("download", 10, 100)
                gate.wait(5)
                if cancelled():
                    raise vm.InstallError("cancelled")
                return "x"

        job = Slow(self.root).start_install("es")
        job.cancel()
        gate.set()
        job.join(5)
        self.assertEqual(job.state()["result"], "cancelled")

    def test_failure_codes_and_crashes(self):
        models = self.models(build_zip(real_layout()), opener=FakeOpener(urllib.error.URLError("x")))
        job = models.start_install("xx")
        job.join(5)
        self.assertEqual(job.state()["result"], "offline")

        class Broken(vm.Models):
            def install(self, lang, progress=None, cancelled=None):
                raise ValueError("secret text never logged")

        job = Broken(self.root).start_install("es")
        job.join(5)
        self.assertEqual(job.state()["result"], "error")
        self.assertNotIn("secret", repr(self.log.call_args_list))


# ------------------------------------------------------------------ fake backend
class FakeModelsTest(unittest.TestCase):
    def test_backend_choice(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        real = vm.backend({"XDG_DATA_HOME": tmp})
        self.assertIsInstance(real, vm.Models)
        self.assertEqual(real.root, os.path.join(tmp, "airkeys-zero", "models"))
        fake = vm.backend({vm.TEST_ENV: "1"})
        self.assertIsInstance(fake, vm.FakeModels)
        self.assertFalse(fake.installed("es") or fake.installed("en"))
        fake = vm.backend({vm.TEST_ENV: "listen,model:es dl:bad model:fr other"})
        self.assertTrue(fake.installed("es"))
        self.assertFalse(fake.installed("en"))
        self.assertEqual(fake.fail, "bad")
        self.assertIsNone(vm.backend({vm.TEST_ENV: "dl:nonsense"}).fail)

    def test_pretend_install_and_delete(self):
        fake = vm.FakeModels(sleep=lambda s: None)
        calls = []
        path = fake.install("en", progress=lambda *a: calls.append(a))
        self.assertTrue(fake.installed("en"))
        self.assertTrue(path.endswith("vosk-model-small-en-us-0.15"))
        self.assertEqual(calls[0], ("download", 0, vm.MODELS["en"]["size"]))
        self.assertEqual([c[0] for c in calls][-1], "install")
        self.assertIn(("check", 0, 0), calls)
        self.assertTrue(fake.delete("en"))
        self.assertFalse(fake.installed("en"))
        self.assertFalse(fake.delete("en"))

    def test_pretend_failures_and_cancel(self):
        for code in vm.CODES:
            if code == "cancelled":
                continue
            with self.assertRaises(vm.InstallError) as cm:
                vm.FakeModels(fail=code, sleep=lambda s: None).install("es")
            self.assertEqual(cm.exception.code, code)
        with self.assertRaises(vm.InstallError) as cm:
            vm.FakeModels(sleep=lambda s: None).install("es", cancelled=lambda: True)
        self.assertEqual(cm.exception.code, "cancelled")

    def test_never_touches_network_or_disk(self):
        fake = vm.FakeModels(sleep=lambda s: None, root=os.path.join(tempfile.gettempdir(), "nope-x"))
        with mock.patch.object(store, "download", side_effect=AssertionError("network")), \
                mock.patch("os.open", side_effect=AssertionError("disk")):
            job = fake.start_install("es")
            job.join(10)
        self.assertEqual(job.state()["result"], "ok")
        self.assertTrue(fake.installed("es"))


if __name__ == "__main__":
    unittest.main()
