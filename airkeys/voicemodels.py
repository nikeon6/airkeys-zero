"""The speech models for voice dictation: which ones, where they live, and
their download, checks, install and removal (runs as the desktop user).

There are two speech engines (ENGINES), each with its own model per
language (LANGS):
- "moonshine" (MOONSHINE): Moonshine Voice's tiny streaming models, more
  accurate, heavier. From AirKeys Zero's own GitHub release
  "voice-models-2" (MOONSHINE_RELEASE): each zip holds the model's files of
  Useful Sensors Inc. dba Moonshine AI, unchanged (MIT), plus LICENSE.txt
  and NOTICE.txt, under a top folder named like the zip. MOONSHINE_MODELS.
- "vosk" (VOSK): the official Vosk small models of Alpha Cephei Inc.,
  unchanged (Apache-2.0), from the release "voice-models-1" (RELEASE).
  MODELS.
Which engine the app uses by default is the app's choice, not this module's.

AirKeys ships no speech model in its package (each is 27-41 MB zipped).
Only when the user turns dictation on and confirms the download screen is
the model of that engine and language fetched, once, from its release.
Everything about each model is pinned here: the address, the zip's size and
sha256, and the name, size and sha256 of every file inside. Nothing else is
ever installed.

- The download goes through store.download (HTTPS only, certificates
  checked, exact size, User-Agent "AirKeys-Zero/<version>" and nothing
  else). Redirects may only go to GitHub's own release hosts
  (ALLOWED_HOSTS), so the host that serves the bytes is the one disclosed.
- Free space is checked first (the zip and the unpacked model coexist for a
  moment). Leftovers of an install that was killed (a .part file, a half
  unpacked folder) are removed at the start of the next one: they would
  break the space check and nobody else would ever remove them.
- The zip goes into a fresh O_EXCL 0600 ".part" file in the models folder,
  is checked against its pins, and is unpacked into a private mkdtemp
  folder next to its final place: only pinned names, no absolute paths,
  "..", backslashes, NUL, symlinks, special files or encryption, at most
  MAX_ENTRIES entries, and every file must have exactly its pinned size and
  sha256 (a zip bomb is stopped at the first byte past the pinned size).
- Vosk models only (their pin has a "conf"): conf/model.conf gets the
  search width measured on the device (--max-active=700 --beam=8.0
  --lattice-beam=2.0, half the decoding memory at the same accuracy);
  everything else in it, like the endpoint rules, stays the model's own. The
  result is pinned too. Moonshine models ("conf" None) have no such file and
  are installed exactly as pinned.
- A marker file (MARKER) is written last and the folder is renamed into
  place in one step, so a model folder either is complete or is not there.
- Hashes are checked at install only. installed() just checks the marker
  and that every pinned file is there with its size (cheap: no reading).
- delete() removes a model folder, never what a symlink points to.

Models live in $XDG_DATA_HOME/airkeys-zero/models/<name> (~/.local/share
when XDG_DATA_HOME is not an absolute path), folders 0700 and files 0600:
only the user's own speech worker reads them. Every model of every engine
has its own folder name, so installing or deleting one never touches
another. Uninstalling AirKeys keeps them (packages never touch home
folders); the menu can delete them.

The engine-aware names (every engine= is keyword-only and defaults to
"vosk", so callers from before Moonshine keep their meaning):
- VOSK, MOONSHINE, ENGINES: the engines' names, and the tuple of both.
- CATALOGS: engine -> lang -> pinned model (MODELS for "vosk",
  MOONSHINE_MODELS for "moonshine"); RELEASES and LICENSES: engine -> its
  release address and its models' licence (RELEASE and LICENSE stay Vosk's).
- model(lang, engine=): a model's catalog entry (KeyError if none).
- Models(..., catalogs=): path, installed, delete, start_install and install
  take engine=; FakeModels the same; InstallJob(models, lang, engine=) and
  its state()["engine"].
- model_path, installed, install, delete (the shortcuts) take engine=.

AIRKEYS_VOICE_TEST (screenshots, smoke tests) selects FakeModels: it never
touches the network or the disk. Its value is a list of words separated by
spaces or commas; this module reads "model:es" and "model:en" (pretend that
Vosk model is installed), "model:<engine>:<lang>" (that engine's model, e.g.
"model:moonshine:es") and "dl:<code>" (a pretend download that ends with
that error code); other words belong to other parts of the voice code.

Standard library only.
"""

import errno
import hashlib
import json
import os
import secrets
import shutil
import ssl
import stat
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import zipfile
import zlib

from . import store

TEST_ENV = "AIRKEYS_VOICE_TEST"

# AirKeys Zero's own release of the unchanged Vosk models (Apache-2.0).
RELEASE = "https://github.com/nikeon6/airkeys-zero/releases/download/voice-models-1/"
LICENSE = "Apache-2.0"
# Where a release download may be redirected: GitHub answers the release
# address with a redirect to its asset servers (release-assets today,
# objects in the past). Any other host is refused.
ALLOWED_HOSTS = ("github.com", "release-assets.githubusercontent.com",
                 "objects.githubusercontent.com")

MARKER = ".airkeys-model.json"
MARKER_FORMAT = 1
MAX_MARKER = 4096
CONF = "conf/model.conf"
# Search width measured on the device: half the decoding memory at the same
# accuracy. The endpoint rules (when a phrase ends) stay the model's own.
TUNED = (("--max-active", "700"), ("--beam", "8.0"), ("--lattice-beam", "2.0"))

MIB = 1024 * 1024
CHUNK = 64 * 1024
MAX_ENTRIES = 64                 # the real zips have 20 (Vosk) or 10 (Moonshine)
DOWNLOAD_DEADLINE = 3600         # s for the whole zip, even on a slow link
# s a new install waits for a cancelled one to end. Before its first byte a
# download notices no cancel: DNS, connect, TLS and headers, for GitHub and
# again after its redirect, can each take store.TIMEOUT s on a stalled link.
BUSY_WAIT = 10 * store.TIMEOUT
BUSY_STEP = 0.25                 # s between looks at the new install's own cancel

# Names of our own temporary files and folders inside the models folder.
PART_PREFIX = ".dl-"
TMP_PREFIX = ".unzip-"
OLD_PREFIX = ".old-"

# Results of an install besides success. "offline": no answer from the
# network; "space": not enough free space; "bad": the download is not the
# pinned file (or the server's answer was unusable); "cancelled"; "error":
# anything else (e.g. the folder cannot be written).
CODES = ("offline", "space", "bad", "cancelled", "error")

LANGS = ("es", "en")

# The speech engines. Each has a model per language in CATALOGS (below).
# The app picks its default; the keyword default of this module's functions
# is VOSK only so that callers from before Moonshine keep their meaning.
MOONSHINE = "moonshine"
VOSK = "vosk"
ENGINES = (MOONSHINE, VOSK)

# Vosk: lang -> the pinned model. size and sha256 are the zip's; files maps
# each file in the zip (relative to the model folder) to (size, sha256); conf
# is (size, sha256) of conf/model.conf after the rewrite. zip_mb is the
# download as the screens say it (decimal MB, rounded), disk_mb the installed
# model (MiB, rounded up), free_mb the free space an install needs (zip +
# model + margin, MiB), need_mb the memory the loaded model needs (for the
# memory guard).
MODELS = {
    "es": {
        "lang": "es",
        "name": "vosk-model-small-es-0.42",
        "url": RELEASE + "vosk-model-small-es-0.42.zip",
        "size": 39817833,
        "sha256": "09b239888f633ef2f0b4e09736e3d9936acfd810bc65d53fad45261762c6511f",
        "files": {
            "README": (483, "94132a6f5334701d8c0b4d25ef6890f74972909d8824c6c5974c41bca0542d88"),
            "am/final.mdl":
                (16098256, "ff9508e4db01d2e2375da3887973f94ef8057ee85411f4cb10a5c174ce7a4425"),
            "conf/mfcc.conf":
                (155, "e3c6cae9faa5da8a5a952cede8729af15166f325bb512789ec1ad6c0fd99e97f"),
            "conf/model.conf":
                (289, "330c1b50575d0c1c0402276c9cdc7a589ebd04de5d3de17695dd7e6db701da54"),
            "graph/Gr.fst":
                (21818215, "0ddc8aacbc80b2e8d470060a429eb26706b2ae1d32615a499befd60cc86a0304"),
            "graph/HCLr.fst":
                (12226498, "ce42fba42b99076f16bfe2892c3cab0936fb7409edba95c545be81c74f2f59e5"),
            "graph/disambig_tid.int":
                (50, "de29a2e1ae927c7207d93e93687e25242f7dcdcc9d7246b092364427aca54c24"),
            "graph/phones/word_boundary.int":
                (1131, "581390c44961af08d79afc2b36ac41289b219810c85c049ddf5c6de0442ea92a"),
            "ivector/final.dubm":
                (168048, "71b6830ae8cbef8764ccc9a6c65943a0e80f28b32982ae4e32f2d1ff15fadf14"),
            "ivector/final.ie":
                (9927287, "601057024fc8292ed8c8bd82686f254c390868024b20c4978dfc37d82529ba05"),
            "ivector/final.mat":
                (44975, "81a445f1589de2251562879efd0ca55d2954d937d4ae5f653aa3f11e6fdea5ef"),
            "ivector/global_cmvn.stats":
                (1081, "489e52a6f34fdf3dac2293784e6e096803c5b5387fe8ad9fbdcd03a65be8917c"),
            "ivector/online_cmvn.conf":
                (95, "a2f3571754b64297cb7efb2e7ca3df61995c5a45fcbb97188f90613552bb2dfe"),
            "ivector/splice.conf":
                (35, "9f0c5f7c82d18eaf25d8bce470efa9f7741f88411fe428774bc0a9bb69a24756"),
        },
        "conf": (287, "a2deb806972282501235c99a855946d6688a71f524828d7d6c9cf5c0c6fe3714"),
        "zip_mb": 40,
        "disk_mb": 58,
        "free_mb": 110,
        "need_mb": 125,
    },
    "en": {
        "lang": "en",
        "name": "vosk-model-small-en-us-0.15",
        "url": RELEASE + "vosk-model-small-en-us-0.15.zip",
        "size": 41205931,
        "sha256": "30f26242c4eb449f948e42cb302dd7a686cb29a3423a8367f99ff41780942498",
        "files": {
            "README": (199, "c0cf286e4f7783306c5f6469b37db69228fb16803b03cae661edb2d7bba64ebb"),
            "am/final.mdl":
                (15962575, "75370a0137f9daf8f469dedd7daa4513ae7a621f03240c6e512e2b50b656a7b6"),
            "conf/mfcc.conf":
                (131, "1e2228006d01d805ad1c267fee9f79709ca87ac51bd82b0e3f5c69ba543f0fc4"),
            "conf/model.conf":
                (290, "8f14cb1eeb07c762c371db648c6be688d347236155ca0f64fb13b6567a8ce81f"),
            "graph/Gr.fst":
                (24013795, "023c8b7e30704a9e37765c635c252e608a02f361235bf94abdcf2a5225d85b20"),
            "graph/HCLr.fst":
                (22416994, "5caafba3081e1646545ac6bff0dd7a318e53dcbdc86f237909ce1d2ac1293d34"),
            "graph/disambig_tid.int":
                (102, "9ad87cc166d0998f08f758f47a6223a120dfffcbee805c4849c3aa5e6bb3c0fc"),
            "graph/phones/word_boundary.int":
                (1761, "da199d9c991e0e84681ddbb34627b915b26302d50a8fdaa23c51e2bc3a50b5c3"),
            "ivector/final.dubm":
                (168048, "8c5d7dd69d2122313baaf19f61f35dd3fa18b70c62ac0687e311e1c46e6daca7"),
            "ivector/final.ie":
                (8288887, "3f37faf90c375b9e4740b569398b5829ed9cc07d19be6d441f72c3b71d7efcc6"),
            "ivector/final.mat":
                (44975, "ddd83586dc5f928cda8738b922c85ffe38fc789cb5f9151a712ca12f37265382"),
            "ivector/global_cmvn.stats":
                (1080, "33be09afcc80059847a275c3d043b51f1ab954c7c2438ddbbf4745e8ba144ff9"),
            "ivector/online_cmvn.conf":
                (95, "a2f3571754b64297cb7efb2e7ca3df61995c5a45fcbb97188f90613552bb2dfe"),
            "ivector/splice.conf":
                (35, "9f0c5f7c82d18eaf25d8bce470efa9f7741f88411fe428774bc0a9bb69a24756"),
        },
        "conf": (288, "2cfdc8f5eed0492f8469f36566a88161202365cf7a0c8ca8ddfe88a255e22d67"),
        "zip_mb": 41,
        "disk_mb": 68,
        "free_mb": 122,
        "need_mb": 150,
    },
}

# AirKeys Zero's own release of the Moonshine Voice tiny streaming models
# (model_arch 2), MIT, Useful Sensors Inc. dba Moonshine AI. Each zip holds
# the model's 8 files exactly as Moonshine AI serves them (size and CRC32C
# checked against libmoonshine 0.1.6's own manifest when the zips were made)
# plus LICENSE.txt (the MIT text) and NOTICE.txt (where the files come from).
# Which models are MIT, from the LICENSE of github.com/moonshine-ai/moonshine
# at v0.1.6 (lines 2-5, then 19-20):
#   "Moonshine models are released under the MIT License by default, in every
#   language and at every size. This includes all streaming speech-to-text
#   models and all English-language models."
#   "Any speech-to-text model not named in that list is MIT, including every
#   streaming model and the English Tiny and Base models."
MOONSHINE_RELEASE = "https://github.com/nikeon6/airkeys-zero/releases/download/voice-models-2/"
MOONSHINE_LICENSE = "MIT"

# Moonshine: lang -> the pinned model, with the keys of MODELS. conf is
# None: there is no model.conf and nothing is rewritten. free_mb is figured
# like Vosk's (zip in MiB rounded up + disk_mb + 14). need_mb: a process
# dictating with the Spanish model peaked at 121-139 MB RSS in the device
# benchmark; the English model loads about 34 MB more (emulated). Both are
# estimates: calibrate on the device.
MOONSHINE_MODELS = {
    "es": {
        "lang": "es",
        "name": "moonshine-tiny-streaming-es-26_08_24",
        "url": MOONSHINE_RELEASE + "moonshine-tiny-streaming-es-26_08_24.zip",
        "size": 27086851,
        "sha256": "53d83aea6b64bd0ca6b8cabfb98adf0a0c3d18ed133800c7d2189954a2830a7f",
        "files": {
            "LICENSE.txt":
                (1096, "3e23ddd917b4f4d76f2f2543ffda0d02be1decd2e49591383bf8097509911fcf"),
            "NOTICE.txt":
                (883, "175066214ff472c219c338d4c3570e54038279b42acc679ef4fc74e10e7bea9d"),
            "adapter.ort":
                (1318472, "2efd97cd2ee7d89578dd1d429a849be9fe37ac81dd9c4e1d31c8a2e7f85d43e6"),
            "cross_kv.ort":
                (1288120, "9e268b1b3bb0f9ff79bca6e76055d41298de0a5ba52505ee04907a2642efa3ae"),
            "decoder_kv.ort":
                (19717336, "7adf56b982df98e385d71823b9a40cf9296ae3a746efcf03f3d7bb4604032db0"),
            "encoder.ort":
                (7772792, "ec9eb43a01fbfe242a2c6a86050cffe4a31050e1c9f084e98560d6c100004505"),
            "frontend.model.ort":
                (23176, "9d19434b861de0c1d2aff52556911ae565cf3212ebe6d7f797c76c5c5066c2fc"),
            "frontend.weights.ort":
                (2093280, "5e4d5471cd5d984d4b94a603d861539ebf1dc72de11b0cf13f38316725d5ce48"),
            "streaming_config.json":
                (509, "d31afd7c2dd5ee9ae3fa232312c5b42cb3e4fe1c6e9c53d885f2bea63023790a"),
            "tokenizer.bin":
                (102888, "5fbb7d4314dcb18e03c5f975609e4a4cd572b22b01d2b2accb1b3e6830696f36"),
        },
        "conf": None,
        "zip_mb": 27,
        "disk_mb": 31,
        "free_mb": 71,
        "need_mb": 140,
    },
    "en": {
        "lang": "en",
        "name": "moonshine-tiny-streaming-en-26_11_02",
        "url": MOONSHINE_RELEASE + "moonshine-tiny-streaming-en-26_11_02.zip",
        "size": 38858938,
        "sha256": "b7004c0adc372005643888939e2afbb120bc114e6809e1e0ed402c3d0891d146",
        "files": {
            "LICENSE.txt":
                (1096, "3e23ddd917b4f4d76f2f2543ffda0d02be1decd2e49591383bf8097509911fcf"),
            "NOTICE.txt":
                (883, "03a93dd26a9fdee72f5b3c5326febbae3d9e8444f4c21048eedd0faa980887b5"),
            "adapter.ort":
                (1319616, "c5f9f7cc98c27a965d8e200816f7e5c07b892712bb30cf07444bbde4ffd38199"),
            "cross_kv.ort":
                (1287504, "5f68900da4ea20f40fbe67bbec36399f0d47faedbd7198b29abd9dc5f472ef9f"),
            "decoder_kv.ort":
                (32748720, "6564f2c9a19de44195a53e336e07d05108f14babab57105d623bb68b79572d75"),
            "encoder.ort":
                (7675392, "617e403b2aae48f2474e0b148bf835deb9510bc8692efeabfe27203959a3256e"),
            "frontend.model.ort":
                (23392, "5662679f0e5758646d8eade3bc4b5d9ebda875feb6e696c0cc5f1a08fea2219e"),
            "frontend.weights.ort":
                (2093416, "55c91d7efab9f7506d7d753131cba72145ff016be3447319fe414a31e13f25b4"),
            "streaming_config.json":
                (509, "74fe5ddebd63b17caf59e8a3b18c17547ff7bce1642050edbb1c3962674f8950"),
            "tokenizer.bin":
                (249974, "6884b35fd6377d4c4d32336a0bc152f36b64d1e45b6503683cdc238250a8472d"),
        },
        "conf": None,
        "zip_mb": 39,
        "disk_mb": 44,
        "free_mb": 96,
        "need_mb": 175,
    },
}

# engine -> lang -> model, and each engine's release and licence.
CATALOGS = {MOONSHINE: MOONSHINE_MODELS, VOSK: MODELS}
RELEASES = {MOONSHINE: MOONSHINE_RELEASE, VOSK: RELEASE}
LICENSES = {MOONSHINE: MOONSHINE_LICENSE, VOSK: LICENSE}

# os.open flags for a new private file: never through a symlink, never
# inherited by a child, binary on Windows (where the tests also run).
_NEW_FILE = (os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0))
_READ_FILE = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) \
    | getattr(os, "O_BINARY", 0)

# A full disk (or quota) while writing: reported as "space", like the check.
_FULL = (errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC))

# One install at a time: an install starts by removing leftovers of earlier
# ones, which must never be the files of one still running.
_busy = threading.Lock()


def log(*args):
    print("voice models:", *args, file=sys.stderr, flush=True)


class InstallError(Exception):
    """An install that did not end with the model in place. code is one of
    CODES; the message is for the log (no user data in it)."""

    def __init__(self, code, message=""):
        super().__init__(message or code)
        self.code = code


class Refused(Exception):
    """The download is not the pinned model (reported as "bad")."""


class Cancelled(Exception):
    """The user cancelled (raised from the download and unpack loops)."""


# ------------------------------------------------------------------ places
def models_dir(environ=None):
    """$XDG_DATA_HOME/airkeys-zero/models, or ~/.local/share/... when
    XDG_DATA_HOME is unset or not an absolute path (as the XDG spec says)."""
    env = os.environ if environ is None else environ
    base = env.get("XDG_DATA_HOME") or ""
    if not os.path.isabs(base):
        home = env.get("HOME") or os.path.expanduser("~")
        base = os.path.join(home, ".local", "share")
    return os.path.join(base, "airkeys-zero", "models")


def _find(catalogs, lang, engine):
    """The pinned model of (engine, lang) in catalogs, or None."""
    catalog = catalogs.get(engine) if isinstance(engine, str) else None
    return catalog.get(lang) if catalog is not None and isinstance(lang, str) else None


def _model(catalogs, lang, engine):
    model = _find(catalogs, lang, engine)
    if model is None:
        raise InstallError("error", "unknown engine or language")
    return model


def model(lang, *, engine=VOSK):
    """The catalog entry of an engine's model for lang (the dict of keys
    "name", "zip_mb", "need_mb"...). KeyError for an unknown engine or
    language."""
    return CATALOGS[engine][lang]


def _dirs(files):
    """The folders a model's pinned files live in ("graph", "graph/phones"...)."""
    out = set()
    for rel in files:
        parts = rel.split("/")[:-1]
        for k in range(1, len(parts) + 1):
            out.add("/".join(parts[:k]))
    return out


# ------------------------------------------------------------------ conf
def tuned_conf(stock):
    """model.conf (bytes) with the TUNED values; every other line, like the
    endpoint rules, as it was. A tuned key the file lacks is added."""
    lines, seen = [], set()
    values = dict(TUNED)
    for line in stock.decode("ascii").splitlines():
        key = line.split("=", 1)[0].strip()
        if key in values:
            seen.add(key)
            line = "%s=%s" % (key, values[key])
        lines.append(line)
    lines += ["%s=%s" % (k, v) for k, v in TUNED if k not in seen]
    return ("\n".join(lines) + "\n").encode("ascii")


# ------------------------------------------------------------------ archive checks
def check_member(info, name, files, dirs=None):
    """The member's path inside the model folder, or None for a folder entry
    the model has. Raises Refused for anything else."""
    fn, raw = info.filename, info.orig_filename
    if ("\\" in fn or "\\" in raw or "\0" in fn or "\0" in raw or ":" in fn
            or fn.startswith("/")):
        raise Refused("bad path")
    if info.flag_bits & 0x1:
        raise Refused("encrypted member")
    kind = stat.S_IFMT(info.external_attr >> 16)
    if fn.endswith("/"):
        if kind not in (0, stat.S_IFDIR):
            raise Refused("special folder entry")
        rel = fn[:-1]
        dirs = _dirs(files) if dirs is None else dirs
        if rel == name or (rel.startswith(name + "/") and rel[len(name) + 1:] in dirs):
            return None
        raise Refused("unexpected folder")
    if kind not in (0, stat.S_IFREG):
        raise Refused("not a regular file")         # symlinks, devices, fifos
    if not fn.startswith(name + "/") or fn[len(name) + 1:] not in files:
        raise Refused("unexpected file")
    rel = fn[len(name) + 1:]
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise Refused("unexpected compression")
    if info.file_size != files[rel][0]:
        raise Refused("a member has another size")
    return rel


def plan(z, model):
    """[(ZipInfo, relative path)] of an archive that has exactly the model's
    pinned files and folders, checked before anything is written."""
    infos = z.infolist()
    if len(infos) > MAX_ENTRIES:
        raise Refused("too many entries")
    files, dirs = model["files"], _dirs(model["files"])
    out, seen = [], set()
    for info in infos:
        rel = check_member(info, model["name"], files, dirs)
        if rel is None:
            continue
        if rel in seen:
            raise Refused("duplicate member")
        seen.add(rel)
        out.append((info, rel))
    if seen != set(files):
        raise Refused("members missing")
    return out


# ------------------------------------------------------------------ file helpers
def _new_file(path, mode="wb"):
    fd = os.open(path, _NEW_FILE | (os.O_RDWR if "+" in mode else os.O_WRONLY), 0o600)
    return os.fdopen(fd, mode)


def _read_small(path, limit):
    fd = os.open(path, _READ_FILE)
    with os.fdopen(fd, "rb") as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise ValueError("too big")
    return data


def _fsync_dir(path):
    """Make a rename in path survive a power cut (Linux; nothing elsewhere)."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _remove(path):
    """Remove a file, link or folder; a symlink is removed itself, never its
    target. Errors are ignored (leftovers go at the next install)."""
    try:
        st = os.lstat(path)
    except OSError:
        return
    try:
        if stat.S_ISDIR(st.st_mode):
            shutil.rmtree(path, ignore_errors=True)
        else:
            os.unlink(path)
    except OSError:
        pass


def _disk_free(path):
    return shutil.disk_usage(path).free


class _Sink:
    """The .part file as store.download sees it: counts the bytes, reports
    progress when the percentage changes, and stops at once on cancel."""

    def __init__(self, f, total, progress, cancelled):
        self.f, self.total, self.progress, self.cancelled = f, total, progress, cancelled
        self.done, self.shown = 0, -1

    def write(self, data):
        if self.cancelled():
            raise Cancelled()
        self.f.write(data)
        self.done += len(data)
        pct = self.done * 100 // self.total
        if pct != self.shown:
            self.shown = pct
            self.progress("download", self.done, self.total)


# ------------------------------------------------------------------ network
class _ReleaseRedirects(urllib.request.HTTPRedirectHandler):
    """At most store.MAX_REDIRECTS redirects, only to https:// on
    ALLOWED_HOSTS (port 443)."""

    max_redirections = store.MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urllib.parse.urlsplit(newurl)
        try:
            port = parts.port
        except ValueError:
            port = -1
        if (parts.scheme.lower() != "https" or (parts.hostname or "").lower() not in ALLOWED_HOSTS
                or port not in (None, 443)):
            fp.close()
            raise store.RedirectRefused("refused a redirect off GitHub's release hosts")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def make_opener(context=None):
    """store.make_opener, with redirects limited to GitHub's release hosts.
    HTTPS only: there is no http://, file:// or ftp:// handler at all."""
    opener = urllib.request.OpenerDirector()
    for handler in (urllib.request.UnknownHandler(),
                    urllib.request.HTTPSHandler(context=context or ssl.create_default_context()),
                    _ReleaseRedirects(), urllib.request.HTTPDefaultErrorHandler(),
                    urllib.request.HTTPErrorProcessor()):
        opener.add_handler(handler)
    return opener


# ------------------------------------------------------------------ the real models
class Models:
    """The models on disk. root: the models folder (models_dir() by
    default). catalogs (engine -> lang -> model; CATALOGS by default),
    catalog (Vosk's alone, as before engines), opener, download and
    disk_free are for tests. Every method takes engine= (VOSK by default)."""

    def __init__(self, root=None, catalog=None, opener=None, download=None, disk_free=None,
                 catalogs=None):
        self.root = root or models_dir()
        self.catalogs = dict(CATALOGS if catalogs is None else catalogs)
        if catalog is not None:
            self.catalogs[VOSK] = catalog
        self.catalog = self.catalogs.get(VOSK, {})
        self._opener = opener
        self._download = download
        self._disk_free = disk_free or _disk_free

    # -- queries
    def path(self, lang, *, engine=VOSK):
        """The model's folder (it may not exist): what the worker loads."""
        return os.path.join(self.root, _model(self.catalogs, lang, engine)["name"])

    def installed(self, lang, *, engine=VOSK):
        """Is the model there, complete, with our marker? Never raises."""
        model = _find(self.catalogs, lang, engine)
        if model is None:
            return False
        path = os.path.join(self.root, model["name"])
        try:
            if not stat.S_ISDIR(os.lstat(path).st_mode):
                return False
            marker = json.loads(_read_small(os.path.join(path, MARKER), MAX_MARKER).decode("utf-8"))
            if not (isinstance(marker, dict) and marker.get("format") == MARKER_FORMAT
                    and marker.get("name") == model["name"]
                    and marker.get("zip_sha256") == model["sha256"]):
                return False
            for rel, (size, _) in model["files"].items():
                if rel == CONF and model.get("conf"):      # rewritten (Vosk only)
                    size = model["conf"][0]
                st = os.lstat(os.path.join(path, *rel.split("/")))
                if not stat.S_ISREG(st.st_mode) or st.st_size != size:
                    return False
        except (OSError, ValueError):
            return False
        return True

    # -- removal
    def delete(self, lang, *, engine=VOSK):
        """Remove the model's folder (a symlink in its place is removed
        itself, never its target); the other models, of this engine or
        another, are not touched. True if something was there, False if
        not; raises OSError if it cannot be removed. The folder is renamed
        away first, so it is never seen half deleted. Quit a worker that
        has this model loaded first."""
        path = self.path(lang, engine=engine)
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            return False
        if not stat.S_ISDIR(st.st_mode):
            try:
                os.unlink(path)
            except (IsADirectoryError, PermissionError):
                os.rmdir(path)      # a directory link on Windows: removes the link only
            return True
        old = os.path.join(self.root, OLD_PREFIX + secrets.token_hex(8))
        os.rename(path, old)
        _remove(old)
        return True

    def _cleanup(self):
        """Remove leftovers of an install that was killed: our .part files,
        unpack folders and renamed-away folders. Nothing else is touched;
        symlinks are removed themselves. Only called under _busy, so never
        the files of an install still running."""
        try:
            entries = list(os.scandir(self.root))
        except OSError:
            return
        for entry in entries:
            if entry.name.startswith((PART_PREFIX, TMP_PREFIX, OLD_PREFIX)):
                _remove(entry.path)

    # -- install
    def start_install(self, lang, *, engine=VOSK):
        """An InstallJob for the engine's lang model, already running in its
        own thread."""
        return InstallJob(self, lang, engine=engine).start()

    def install(self, lang, progress=None, cancelled=None, *, engine=VOSK):
        """Download, check and install the engine's model for lang; returns
        its folder. Blocking: run it in a thread (see InstallJob).
        progress(phase, done, total) is called from that thread: "download"
        (bytes, at most once per percent), "check" (0, 0), then "install"
        (bytes unpacked). cancelled() is polled often; when it says True the
        install stops, leaves nothing behind and raises
        InstallError("cancelled"). Every failure raises InstallError with a
        code from CODES."""
        progress = progress or (lambda phase, done, total: None)
        cancelled = cancelled or (lambda: False)
        model = _model(self.catalogs, lang, engine)
        give_up = time.monotonic() + BUSY_WAIT
        while not _busy.acquire(timeout=max(0.0, min(BUSY_STEP, give_up - time.monotonic()))):
            if cancelled():
                raise InstallError("cancelled")
            if time.monotonic() >= give_up:
                raise InstallError("error", "another install is running")
        try:
            return self._install(model, progress, cancelled)
        except Cancelled:
            raise InstallError("cancelled")
        except Refused as e:
            raise InstallError("bad", str(e))
        except store.FetchError as e:
            raise InstallError("offline" if e.kind == "offline" else "bad", str(e))
        except (zipfile.BadZipFile, zlib.error, EOFError) as e:
            raise InstallError("bad", type(e).__name__)
        except OSError as e:
            code = "space" if e.errno in _FULL else "error"
            raise InstallError(code, "%s (errno %s)" % (type(e).__name__, e.errno))
        finally:
            _busy.release()

    def _install(self, model, progress, cancelled):
        os.makedirs(self.root, mode=0o700, exist_ok=True)
        self._cleanup()
        if self._disk_free(self.root) < model["free_mb"] * MIB:
            raise InstallError("space", "not enough free space")
        if cancelled():
            raise Cancelled()
        part = os.path.join(self.root, PART_PREFIX + secrets.token_hex(8) + ".part")
        f = _new_file(part, "w+b")
        try:
            progress("download", 0, model["size"])
            download = self._download or store.download
            count, sha256, _ = download(model["url"], _Sink(f, model["size"], progress, cancelled),
                                        model["size"], opener=self._opener or make_opener(),
                                        deadline=DOWNLOAD_DEADLINE)
            f.flush()
            if cancelled():
                raise Cancelled()
            progress("check", 0, 0)
            if (count != model["size"] or os.fstat(f.fileno()).st_size != model["size"]
                    or sha256 != model["sha256"]):
                raise Refused("the archive is not the pinned one")
            f.seek(0)
            with zipfile.ZipFile(f) as z:
                return self._unpack(z, plan(z, model), model, progress, cancelled)
        finally:
            try:
                # Flushes what is still buffered: on a full disk that fails
                # again, and the .part must go all the same (the first error
                # is the one that counts).
                f.close()
            except OSError:
                pass
            _remove(part)

    def _unpack(self, z, members, model, progress, cancelled):
        tmp = tempfile.mkdtemp(prefix=TMP_PREFIX, dir=self.root)     # 0700, same filesystem
        try:
            total = sum(size for size, _ in model["files"].values())
            done = [0, -1]

            def unpacked(n):
                done[0] += n
                pct = done[0] * 100 // total
                if pct != done[1]:
                    done[1] = pct
                    progress("install", done[0], total)

            progress("install", 0, total)
            for info, rel in members:
                _extract(z, info, tmp, rel, model["files"][rel], unpacked, cancelled)
            marker = {"format": MARKER_FORMAT, "lang": model["lang"], "name": model["name"],
                      "zip_sha256": model["sha256"]}
            # The search width rewrite is Vosk's: a model pinned without a
            # "conf" (Moonshine) stays exactly as its pins say.
            if model.get("conf"):
                _tune(tmp, model)
                marker["conf_sha256"] = model["conf"][1]
            with _new_file(os.path.join(tmp, MARKER)) as f:
                f.write(json.dumps(marker, sort_keys=True).encode())
                f.flush()
                os.fsync(f.fileno())
            if cancelled():
                raise Cancelled()
            final = os.path.join(self.root, model["name"])
            self._replace(tmp, final)
            tmp = None
            return final
        finally:
            if tmp is not None:
                _remove(tmp)

    def _replace(self, tmp, final):
        """Rename the unpacked folder into place. An older folder (or a link)
        there is renamed away first and removed afterwards."""
        old = None
        if os.path.lexists(final):
            old = os.path.join(self.root, OLD_PREFIX + secrets.token_hex(8))
            os.rename(final, old)
        os.rename(tmp, final)
        _fsync_dir(self.root)
        if old is not None:
            _remove(old)


def _extract(z, info, tmp, rel, pin, unpacked, cancelled):
    """Write one member to tmp/rel (O_EXCL, 0600) and check it against its
    pin. Stops at the first byte past the pinned size."""
    size, want = pin
    out = os.path.join(tmp, *rel.split("/"))
    # Every folder level 0700 (os.makedirs gives its mode to the last one
    # only: 'graph' comes first as the parent of 'graph/phones' in the real
    # Spanish zip). rel is a pinned, checked name and tmp a fresh mkdtemp
    # folder, so no level can be a link the zip planted.
    parent = tmp
    for part in rel.split("/")[:-1]:
        parent = os.path.join(parent, part)
        try:
            os.mkdir(parent, 0o700)
        except FileExistsError:
            pass
    h, n = hashlib.sha256(), 0
    with _new_file(out) as f, z.open(info) as src:
        while True:
            if cancelled():
                raise Cancelled()
            data = src.read(CHUNK)
            if not data:
                break
            n += len(data)
            if n > size:
                raise Refused("a member inflates past its size")
            h.update(data)
            f.write(data)
            unpacked(len(data))
        f.flush()
        os.fsync(f.fileno())
    if n != size or h.hexdigest() != want:
        raise Refused("a member does not match its pin")


def _tune(tmp, model):
    """Rewrite conf/model.conf with the TUNED values (a new file renamed over
    it) and check the result against its own pin."""
    path = os.path.join(tmp, *CONF.split("/"))
    data = tuned_conf(_read_small(path, 64 * 1024))
    if (len(data), hashlib.sha256(data).hexdigest()) != tuple(model["conf"]):
        raise InstallError("error", "model.conf rewrite gave an unexpected file")
    new = path + ".new"
    with _new_file(new) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(new, path)


# ------------------------------------------------------------------ the UI's side
class InstallJob:
    """One install running in a daemon thread, for the UI to poll.

    state() -> {"engine", "lang", "phase", "done", "total", "result", "path"}:
    engine and lang the model's (also the job's .engine and .lang); phase
    "start", "download", "check", "install" or "end"; done/total in bytes
    (total 0 while checking); result None while running, then "ok" or a code
    from CODES; path the model's folder after "ok".
    cancel() asks it to stop; the thread then removes what it wrote and ends
    with "cancelled" (a stalled connection may take several store.TIMEOUTs
    to notice while it still opens; the UI need not wait: a new install
    waits for it, up to BUSY_WAIT, and can itself be cancelled meanwhile)."""

    def __init__(self, models, lang, *, engine=VOSK):
        self.engine, self.lang, self._models = engine, lang, models
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        model = _find(getattr(models, "catalogs", None) or {}, lang, engine)
        self._state = {"engine": engine, "lang": lang, "phase": "start", "done": 0,
                       "total": model["size"] if model else 0, "result": None, "path": None}
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._run, name="voice-model-install", daemon=True)
        self._thread.start()
        return self

    def cancel(self):
        self._cancel.set()

    def state(self):
        with self._lock:
            return dict(self._state)

    def done(self):
        return self.state()["result"] is not None

    def join(self, timeout=None):
        if self._thread is not None:
            self._thread.join(timeout)

    def _set(self, **values):
        with self._lock:
            self._state.update(values)

    def _progress(self, phase, done, total):
        self._set(phase=phase, done=done, total=total)

    def _run(self):
        try:
            path = self._models.install(self.lang, self._progress, self._cancel.is_set,
                                        engine=self.engine)
        except InstallError as e:
            log("install of %s %s ended: %s (%s)" % (self.engine, self.lang, e.code, e))
            self._set(phase="end", result=e.code)
        except Exception as e:      # never let the thread die silently
            log("install of %s %s failed: %s" % (self.engine, self.lang, type(e).__name__))
            self._set(phase="end", result="error")
        else:
            self._set(phase="end", result="ok", path=path)


# ------------------------------------------------------------------ fake models
class FakeModels:
    """For screenshots and smoke tests (AIRKEYS_VOICE_TEST): pretends to
    have, download and delete models, with the same methods (and engine=)
    as Models. Never touches the network or the disk. installed: the models
    it starts with, each a language (Vosk's model, as before engines) or
    "<engine>:<lang>"; unknown ones are ignored. fail: the code a pretend
    install ends with (after a pretend download) instead of success."""

    def __init__(self, installed=(), fail=None, sleep=time.sleep, root=None):
        self.catalogs = dict(CATALOGS)
        self.catalog = MODELS
        self.root = root or models_dir()
        self._have = set()
        for item in installed:
            if not isinstance(item, str):
                continue
            # A bare language is Vosk's model, as before engines.
            engine, lang = item.split(":", 1) if ":" in item else (VOSK, item)
            if _find(self.catalogs, lang, engine) is not None:
                self._have.add((engine, lang))
        self.fail, self.sleep = fail, sleep

    def path(self, lang, *, engine=VOSK):
        return os.path.join(self.root, _model(self.catalogs, lang, engine)["name"])

    def installed(self, lang, *, engine=VOSK):
        return (engine, lang) in self._have

    def delete(self, lang, *, engine=VOSK):
        had = (engine, lang) in self._have
        self._have.discard((engine, lang))
        return had

    def start_install(self, lang, *, engine=VOSK):
        return InstallJob(self, lang, engine=engine).start()

    def install(self, lang, progress=None, cancelled=None, *, engine=VOSK):
        progress = progress or (lambda phase, done, total: None)
        cancelled = cancelled or (lambda: False)
        model = _model(self.catalogs, lang, engine)
        if self.fail in ("space", "offline"):
            self.sleep(0.5)
            raise InstallError(self.fail, "pretend")
        size = model["size"]
        for pct in range(0, 101, 5):
            if cancelled():
                raise InstallError("cancelled")
            progress("download", size * pct // 100, size)
            self.sleep(0.15)
        progress("check", 0, 0)
        self.sleep(0.5)
        if self.fail:
            raise InstallError(self.fail if self.fail in CODES else "error", "pretend")
        total = sum(s for s, _ in model["files"].values())
        for pct in range(0, 101, 20):
            progress("install", total * pct // 100, total)
            self.sleep(0.2)
        self._have.add((engine, lang))
        return self.path(lang, engine=engine)


def backend(environ=None):
    """Models() normally; FakeModels when AIRKEYS_VOICE_TEST is set (any
    value: a test run must never reach the network by a typo)."""
    env = os.environ if environ is None else environ
    value = env.get(TEST_ENV)
    if not value:
        return Models(models_dir(env))
    words = value.replace(",", " ").split()
    have = [w[6:] for w in words if w.startswith("model:")]     # FakeModels drops unknown ones
    fail = next((w[3:] for w in words if w.startswith("dl:") and w[3:] in CODES), None)
    return FakeModels(have, fail, root=models_dir(env))


# ------------------------------------------------------------------ shortcuts (real disk)
def model_path(lang, environ=None, *, engine=VOSK):
    return Models(models_dir(environ)).path(lang, engine=engine)


def installed(lang, environ=None, *, engine=VOSK):
    return Models(models_dir(environ)).installed(lang, engine=engine)


def install(lang, progress=None, cancelled=None, *, engine=VOSK):
    return Models().install(lang, progress, cancelled, engine=engine)


def delete(lang, *, engine=VOSK):
    return Models().delete(lang, engine=engine)
