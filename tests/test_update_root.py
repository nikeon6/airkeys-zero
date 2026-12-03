"""The root helper (airkeys/update_root.py) with injected catalog, download,
dpkg and process functions: no root, network or dpkg needed. The POSIX-only
tests run the real directory, lock and signal-shield code unprivileged."""

import hashlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys import store, update_root  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
V = "0.2.1"
DEB = b"!<arch>\n" + b"fake airkeys-zero package " * 200


def pin(index, version=V, arch="all"):
    """The Store's release URL (0: GitHub, 1: the China mirror)."""
    return store.URL_PINS[index].format(v=version, a=arch)


URL = pin(0)


def app_entry(version=V, data=DEB, url=None, **dl):
    download = {"type": "deb", "package": "airkeys-zero", "url": url or pin(0, version),
                "sha256": hashlib.sha256(data).hexdigest(), "md5": hashlib.md5(data).hexdigest(),
                "size": len(data)}
    download.update(dl)
    return {"share_code": "AIRK", "version": version, "review": {"status": "approved"},
            "download": download}


def catalog(version=V, data=DEB, url=None, **dl):
    return json.dumps({"apps": [app_entry(version, data, url, **dl)]}).encode()


def fields(version=V, arch="all", package="airkeys-zero"):
    return "Package: %s\nVersion: %s\nArchitecture: %s\n" % (package, version, arch)


class Out:
    def __init__(self):
        self.lines = []

    def write(self, text):
        self.lines.append(text)


class Workspace:
    def __init__(self):
        self.files, self.prepared, self.cleaned = {}, False, False

    def prepare(self):
        self.prepared = True

    def create(self, name):
        f = io.BytesIO()
        f.close = lambda: None              # keep the bytes readable afterwards
        self.files[name] = f
        return f, "/run/airkeys-zero-update/" + name

    def clear(self):
        self.files.clear()

    def cleanup(self):
        self.cleaned = True


class FakeProc:
    def __init__(self, lines, rc):
        self.stdout = io.BytesIO(b"".join(l.encode() + b"\n" for l in lines))
        self.rc = rc

    def wait(self):
        return self.rc


class World:
    """Everything outside the helper, scripted."""

    def __init__(self):
        self.installed = ["0.2.0"]          # what dpkg-query answers, in turn
        self.catalogs = {store.CATALOG_DEFAULT: catalog()}
        self.body = DEB
        self.fields = fields()
        self.dpkg_arch = (0, b"arm64\n")    # dpkg --print-architecture: (rc, stdout) or an exception
        self.compare_rc = None              # None: like dpkg would answer
        self.install_lines, self.install_rc = ["pmstatus:airkeys-zero:50.0:Installing"], 0
        self.after_install = V
        self.apt = True
        self.runs, self.popens, self.signals_set = [], [], []
        self.lock_result = "LOCK"
        self.out, self.err, self.ws = Out(), Out(), Workspace()
        self.fetched, self.tried = [], []
        self.unreachable = set()            # package URLs whose download fails

    def fetch(self, url):
        self.fetched.append(url)
        answer = self.catalogs.get(url, store.FetchError("offline", "no route"))
        if isinstance(answer, Exception):
            raise answer
        return answer

    def download(self, url, f, size, progress=None):
        self.tried.append(url)
        if url in self.unreachable:
            raise store.FetchError("offline", "connection reset")
        if isinstance(self.body, Exception):
            raise self.body
        self.downloaded = url
        progress(0)
        progress(100)
        f.write(self.body)
        return len(self.body), hashlib.sha256(self.body).hexdigest(), hashlib.md5(self.body).hexdigest()

    def run(self, argv, **kw):
        self.runs.append((argv, kw))
        if argv[0] == update_root.DPKG and argv[1] == "--compare-versions":
            rc = self.compare_rc
            if rc is None:
                rc = 0 if store.compare_versions(argv[2], argv[4]) > 0 else 1
            return subprocess.CompletedProcess(argv, rc, b"", b"")
        if argv == [update_root.DPKG, "--print-architecture"]:
            if isinstance(self.dpkg_arch, BaseException):
                raise self.dpkg_arch
            return subprocess.CompletedProcess(argv, self.dpkg_arch[0], self.dpkg_arch[1], b"")
        if argv[0] == update_root.DPKG_DEB:
            return subprocess.CompletedProcess(argv, 0, self.fields.encode(), b"")
        raise AssertionError(argv)

    def popen(self, argv, **kw):
        self.popens.append((argv, kw))
        self.signals_at_popen = list(self.signals_set)
        self.installed = [self.after_install]
        return FakeProc(self.install_lines, self.install_rc)

    def dpkg_installed(self):
        return self.installed.pop(0) if len(self.installed) > 1 else self.installed[0]

    def helper(self):
        return update_root.Helper(
            out=self.out, err=self.err, geteuid=lambda: 0, run=self.run, popen=self.popen,
            fetch=self.fetch, download=self.download, zone=lambda: "Europe/Madrid",
            workspace=self.ws, lock=lambda: self.lock_result,
            exists=lambda p: self.apt or p != update_root.APT_GET,
            signals=lambda sig, how: self.signals_set.append((sig, how)),
            installed=self.dpkg_installed)

    def main(self, argv=("install", V)):
        return self.helper().main(list(argv))


class UsageTest(unittest.TestCase):
    def test_bad_arguments(self):
        for argv in ([], ["install"], ["install", V, "x"], ["remove", V], ["install", "../x"],
                     ["install", "1:0.2.1"], ["install", "0.2.1;id"], ["--transaction", "x"]):
            w = World()
            self.assertEqual(w.main(argv), update_root.USAGE, argv)
            self.assertEqual(w.out.lines, [], argv)          # not even "started"
            self.assertEqual(w.runs + w.popens, [])

    def test_not_root(self):
        w = World()
        h = w.helper()
        h.geteuid = lambda: 1000
        self.assertEqual(h.main(["install", V]), update_root.USAGE)
        self.assertEqual(w.out.lines, [])

    def test_started_marker_comes_first(self):
        w = World()
        self.assertEqual(w.main(), update_root.OK)
        self.assertEqual(w.out.lines[0], "AIRKEYS_ROOT\tstarted")
        self.assertEqual(w.out.lines[-1], "RESULT\tok\t" + V)

    def test_busy(self):
        w = World()
        w.lock_result = None
        self.assertEqual(w.main(), update_root.BUSY)
        self.assertEqual(w.out.lines, ["AIRKEYS_ROOT\tstarted", "RESULT\tfail\tbusy"])
        self.assertEqual(w.runs, [])


class CheckTest(unittest.TestCase):
    def test_happy_path(self):
        w = World()
        self.assertEqual(w.main(), update_root.OK)
        self.assertEqual(w.downloaded, URL)
        phases = [l for l in w.out.lines if l.startswith("PHASE")]
        self.assertEqual(phases, ["PHASE\tcheck", "PHASE\tdownload", "PHASE\tverify", "PHASE\tinstall"])
        self.assertIn("PROGRESS\t100", w.out.lines)
        self.assertIn("PROGRESS\t50", w.out.lines)             # apt's own status line
        self.assertTrue(w.ws.prepared and w.ws.cleaned)
        self.assertEqual(w.ws.files["airkeys-zero_%s_all.deb" % V].getvalue(), DEB)

    def test_not_installed_or_not_newer(self):
        for installed, rc in ((None, None), ("0.2.1", None), ("0.3.0", None), ("0.2.0", 1)):
            w = World()
            w.installed = [installed]
            w.compare_rc = rc
            self.assertEqual(w.main(), update_root.NOTHING, installed)
            self.assertEqual(w.popens, [])

    def test_catalog_must_offer_exactly_this_version(self):
        pending = catalog().replace(b'"approved"', b'"pending"')
        for cat in (catalog("0.2.2"), catalog(url="https://evil.example/airkeys-zero_0.2.1_all.deb"),
                    b'{"apps": []}', pending):
            w = World()
            w.catalogs[store.CATALOG_DEFAULT] = cat
            self.assertEqual(w.main(), update_root.NOTHING)
            self.assertFalse(hasattr(w, "downloaded"))

    def test_china_mirror_and_offline(self):
        w = World()
        w.catalogs = {store.CATALOG_CN: catalog(url=pin(1))}
        self.assertEqual(w.main(), update_root.OK)            # the default one failed
        self.assertEqual(w.downloaded, pin(1))
        w = World()
        w.catalogs = {}
        self.assertEqual(w.main(), update_root.DOWNLOAD)

    def test_download_failures(self):
        # A wrong size (announced or sent) is a failed download, worth another
        # try; only a size no catalog entry may have is a failed check.
        for body, code in ((store.FetchError("offline", "reset"), update_root.DOWNLOAD),
                           (store.FetchError("bad", "the server's file has another size"),
                            update_root.DOWNLOAD),
                           (store.TooBig("bad size"), update_root.VERIFY),
                           (DEB[:-10], update_root.DOWNLOAD)):
            w = World()
            w.body = body
            self.assertEqual(w.main(), code)
            self.assertEqual(w.popens, [])
            self.assertTrue(w.ws.cleaned)

    def both_catalogs(self, cn=None):
        w = World()
        w.catalogs[store.CATALOG_CN] = cn or catalog(url=pin(1))
        return w

    def test_same_release_from_the_next_catalog(self):
        # GitHub unreachable, the China mirror fine (a device in China whose
        # timezone does not say so): the same release from the mirror's pin.
        w = self.both_catalogs()
        w.unreachable = {URL}
        self.assertEqual(w.main(), update_root.OK)
        self.assertEqual(w.tried, [URL, pin(1)])
        self.assertEqual(w.fetched, [store.CATALOG_DEFAULT, store.CATALOG_CN])
        self.assertEqual(list(w.ws.files), ["airkeys-zero_%s_all.deb" % V])
        self.assertEqual(w.ws.files["airkeys-zero_%s_all.deb" % V].getvalue(), DEB)
        self.assertTrue(any("trying the same release" in l for l in w.err.lines))
        # Also the other way round (China first, GitHub as the fallback).
        w = self.both_catalogs()
        w.unreachable = {pin(1)}
        h = w.helper()
        h.zone = lambda: "Asia/Shanghai"
        w.catalogs[store.CATALOG_CN], w.catalogs[store.CATALOG_DEFAULT] = (
            catalog(url=pin(1)), catalog())
        self.assertEqual(h.main(["install", V]), update_root.OK)
        self.assertEqual(w.downloaded, URL)

    def test_no_fallback_unless_it_is_the_same_release(self):
        other = DEB + b"other build"
        cases = [catalog(url=pin(1), data=other),      # another sha256/size
                 catalog("0.2.2", url=pin(1, "0.2.2")),    # another version
                 catalog(),                                                   # the same URL
                 b"garbage"]
        for cn in cases:
            w = self.both_catalogs(cn)
            w.unreachable = {URL}
            self.assertEqual(w.main(), update_root.DOWNLOAD)
            self.assertEqual(w.tried, [URL])
            self.assertEqual(w.popens, [])
        # The mirror answered first (the default one failed): nothing after it.
        w = World()
        w.catalogs = {store.CATALOG_CN: catalog(url=pin(1))}
        w.unreachable = {pin(1)}
        self.assertEqual(w.main(), update_root.DOWNLOAD)
        self.assertEqual(w.fetched, [store.CATALOG_DEFAULT, store.CATALOG_CN])
        # A checksum that does not match is not a download problem: no retry.
        w = self.both_catalogs(catalog(url=pin(1),
                                       sha256=hashlib.sha256(b"x").hexdigest()))
        w.catalogs[store.CATALOG_DEFAULT] = catalog(sha256=hashlib.sha256(b"x").hexdigest())
        self.assertEqual(w.main(), update_root.VERIFY)
        self.assertEqual(w.fetched, [store.CATALOG_DEFAULT])
        # The fallback's own download fails too: a download error.
        w = self.both_catalogs()
        w.unreachable = {URL, pin(1)}
        self.assertEqual(w.main(), update_root.DOWNLOAD)
        self.assertEqual(len(w.tried), 2)

    def test_checksums(self):
        other = DEB[:-1] + b"X"                     # same size, other bytes
        for cat in (catalog(sha256=hashlib.sha256(other).hexdigest()),
                    catalog(md5=hashlib.md5(other).hexdigest())):
            w = World()
            w.catalogs[store.CATALOG_DEFAULT] = cat
            self.assertEqual(w.main(), update_root.VERIFY)
            self.assertEqual(w.popens, [])

    def test_control_fields(self):
        for text in (fields(package="bash"), fields("0.2.2"), fields(arch="arm64"),
                     "Package: airkeys-zero\nVersion: 0.2.1\n", ""):
            w = World()
            w.fields = text
            self.assertEqual(w.main(), update_root.VERIFY, text)
            self.assertEqual(w.popens, [])
        w = World()
        w.main()
        argv, kw = [r for r in w.runs if r[0][0] == update_root.DPKG_DEB][0]
        self.assertEqual(argv, [update_root.DPKG_DEB, "-f", "/run/airkeys-zero-update/airkeys-zero_0.2.1_all.deb",
                                "Package", "Version", "Architecture"])
        self.assertEqual(kw["env"], update_root.ENV)


def arch_queries(w):
    return [r for r in w.runs if r[0] == [update_root.DPKG, "--print-architecture"]]


class ArchTest(unittest.TestCase):
    """"all" and "arm64" releases: the architecture in the pinned URL, the
    package's Architecture field and (for arm64) dpkg's own architecture
    must all agree."""

    def arm64_world(self, version=V, url=None):
        w = World()
        w.catalogs = {store.CATALOG_DEFAULT: catalog(version, url=url or pin(0, version, "arm64"))}
        w.fields = fields(version, "arm64")
        w.after_install = version
        return w

    def test_arm64_release_is_installed(self):
        w = self.arm64_world()
        download = w.download

        def noted_download(url, f, size, progress=None):
            w.runs.append((["(download)", url], {}))        # where it falls among the commands
            return download(url, f, size, progress)
        w.download = noted_download
        self.assertEqual(w.main(), update_root.OK, w.err.lines)
        name = "airkeys-zero_%s_arm64.deb" % V
        self.assertEqual(w.downloaded, pin(0, V, "arm64"))
        self.assertEqual(list(w.ws.files), [name])
        self.assertEqual(w.popens[0][0][-1], "/run/airkeys-zero-update/" + name)
        argv, kw = [r for r in w.runs if r[0][0] == update_root.DPKG_DEB][0]
        self.assertEqual(argv[2], "/run/airkeys-zero-update/" + name)
        (argv, kw), = arch_queries(w)
        self.assertEqual(kw["env"], update_root.ENV)
        self.assertIs(kw["stdin"], subprocess.DEVNULL)
        # Asked before anything is downloaded.
        self.assertLess(w.runs.index((argv, kw)), w.runs.index((["(download)", w.downloaded], {})))

    def test_all_release_never_asks_dpkg(self):
        w = World()
        w.dpkg_arch = (0, b"amd64\n")               # an "all" package installs anywhere
        self.assertEqual(w.main(), update_root.OK)
        self.assertEqual(arch_queries(w), [])

    def test_arm64_with_a_tilde_version(self):
        # GitHub's "~" -> "." file name, and the published one: both pinned.
        version = "0.3.0~test1"
        for url in (pin(0, "0.3.0.test1", "arm64"), pin(0, version, "arm64")):
            w = self.arm64_world(version, url)
            self.assertEqual(w.main(["install", version]), update_root.OK, (url, w.err.lines))
            self.assertEqual(w.downloaded, url)
            self.assertEqual(list(w.ws.files), ["airkeys-zero_0.3.0~test1_arm64.deb"])

    def test_arm64_from_the_china_mirror(self):
        w = self.arm64_world()
        w.catalogs = {store.CATALOG_CN: catalog(url=pin(1, V, "arm64"))}
        self.assertEqual(w.main(), update_root.OK, w.err.lines)
        self.assertEqual(w.downloaded, pin(1, V, "arm64"))
        # GitHub unreachable: the same arm64 release from the mirror.
        w = self.arm64_world()
        w.catalogs[store.CATALOG_CN] = catalog(url=pin(1, V, "arm64"))
        w.unreachable = {pin(0, V, "arm64")}
        self.assertEqual(w.main(), update_root.OK, w.err.lines)
        self.assertEqual(w.tried, [pin(0, V, "arm64"), pin(1, V, "arm64")])
        # ...but never the "same" version built for another architecture.
        w = self.arm64_world()
        w.catalogs[store.CATALOG_CN] = catalog(url=pin(1, V, "all"))
        w.unreachable = {pin(0, V, "arm64")}
        self.assertEqual(w.main(), update_root.DOWNLOAD)
        self.assertEqual(w.tried, [pin(0, V, "arm64")])

    def test_disagreements_are_refused(self):
        cases = [("all", "arm64", b"arm64\n"),         # URL all, package arm64
                 ("arm64", "all", b"arm64\n"),         # URL arm64, package all
                 ("arm64", "arm64", b"armhf\n"),       # a 32-bit system
                 ("arm64", "arm64", b"amd64\n")]       # a PC (a test container...)
        for url_arch, control, system in cases:
            w = World()
            w.catalogs = {store.CATALOG_DEFAULT: catalog(url=pin(0, V, url_arch))}
            w.fields = fields(arch=control)
            w.dpkg_arch = (0, system)
            self.assertEqual(w.main(), update_root.VERIFY, (url_arch, control, system))
            self.assertEqual(w.popens, [])
            self.assertEqual(w.out.lines[-1], "RESULT\tfail\tverify")
            if system != b"arm64\n":
                self.assertEqual(w.tried, [])           # refused before the download
                self.assertTrue(any("this system is" in l for l in w.err.lines))

    def test_unknown_system_architecture_is_not_a_verdict(self):
        # dpkg cannot say: a failure worth another try (never VERIFY, which
        # makes the app never offer that version again), and nothing is done.
        for answer in (OSError(2, "No such file"), subprocess.TimeoutExpired("dpkg", 30),
                       (2, b""), (0, b""), (0, b"\n"), (0, b"arm64 extra\n"), (0, b"ARM64\n"),
                       (0, b"\xff\xfe")):
            w = self.arm64_world()
            w.dpkg_arch = answer
            self.assertEqual(w.main(), update_root.FAILED, answer)
            self.assertEqual((w.tried, w.popens), ([], []), answer)
            self.assertEqual(w.out.lines[-1], "RESULT\tfail\tfailed")

    def test_mixed_catalog_newest_wins(self):
        newer_arm64 = json.dumps({"apps": [app_entry("0.2.1"),
                                           app_entry("0.2.2", url=pin(0, "0.2.2", "arm64"))]}).encode()
        w = World()
        w.catalogs = {store.CATALOG_DEFAULT: newer_arm64}
        w.fields, w.after_install = fields("0.2.2", "arm64"), "0.2.2"
        self.assertEqual(w.main(["install", "0.2.2"]), update_root.OK, w.err.lines)
        self.assertEqual(w.downloaded, pin(0, "0.2.2", "arm64"))
        w = World()
        w.catalogs = {store.CATALOG_DEFAULT: newer_arm64}
        self.assertEqual(w.main(["install", "0.2.1"]), update_root.NOTHING)   # not the newest
        newer_all = json.dumps({"apps": [app_entry("0.2.2", url=pin(0, "0.2.2", "all")),
                                         app_entry("0.2.1", url=pin(0, "0.2.1", "arm64"))]}).encode()
        w = World()
        w.catalogs = {store.CATALOG_DEFAULT: newer_all}
        w.fields, w.after_install = fields("0.2.2"), "0.2.2"
        self.assertEqual(w.main(["install", "0.2.2"]), update_root.OK, w.err.lines)
        self.assertEqual(w.downloaded, pin(0, "0.2.2", "all"))
        self.assertEqual(arch_queries(w), [])

    def test_releases_only_the_store_app_may_install_are_refused(self):
        # A newer release at an address AirKeys does not pin (another
        # architecture, another directory): the app only points to the Store
        # app; root never downloads it, whatever the version asked for.
        base = "https://github.com/CardputerZero/packages/releases/download/"
        for url in (base + "apt-pool/airkeys-zero_0.2.1_armhf.deb",
                    base + "apt-pool/airkeys-zero_0.2.1_amd64.deb",
                    base + "apt-pool/airkeys-zero_0.2.1_arm64.deb.zip",
                    base + "staging/airkeys-zero_0.2.1_arm64.deb",
                    "https://cardputer.cc/pool/airkeys-zero_0.2.1_arm64.deb"):
            w = self.arm64_world(url=url)
            self.assertEqual(w.main(), update_root.NOTHING, url)
            self.assertEqual((w.tried, w.popens, arch_queries(w)), ([], [], []), url)
        # Nor one at a pinned address that is bigger than MAX_DEB.
        w = self.arm64_world()
        w.catalogs = {store.CATALOG_DEFAULT: catalog(url=pin(0, V, "arm64"), size=store.MAX_DEB + 1)}
        self.assertEqual(w.main(), update_root.NOTHING)
        self.assertEqual((w.tried, w.popens, arch_queries(w)), ([], [], []))


class InstallTest(unittest.TestCase):
    def test_apt_get_command(self):
        w = World()
        self.assertEqual(w.main(), update_root.OK)
        argv, kw = w.popens[0]
        self.assertEqual(argv, [
            "/usr/bin/apt-get", "install", "-y", "-q", "--no-install-recommends", "--no-remove",
            "-o", "DPkg::Lock::Timeout=120", "-o", "Dpkg::Options::=--force-confdef",
            "-o", "Dpkg::Options::=--force-confold", "-o", "APT::Status-Fd=1",
            "/run/airkeys-zero-update/airkeys-zero_0.2.1_all.deb"])
        self.assertEqual(kw["env"], {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C",
                                     "DEBIAN_FRONTEND": "noninteractive"})
        self.assertIs(kw["stdin"], subprocess.DEVNULL)
        self.assertTrue(kw["start_new_session"])
        self.assertIs(kw["stderr"], subprocess.STDOUT)

    def test_signals_are_ignored_before_the_install(self):
        w = World()
        w.main()
        ignored = {sig for sig, how in w.signals_at_popen if how == signal.SIG_IGN}
        for name in ("SIGHUP", "SIGINT", "SIGTERM", "SIGQUIT", "SIGPIPE"):
            if hasattr(signal, name):
                self.assertIn(getattr(signal, name), ignored, name)
        # Only SIGPIPE before that (no shield while nothing is changed yet).
        w = World()
        w.fields = ""
        w.main()
        self.assertEqual({sig for sig, _ in w.signals_set},
                         {signal.SIGPIPE} if hasattr(signal, "SIGPIPE") else set())

    def test_dpkg_when_there_is_no_apt_get(self):
        w = World()
        w.apt = False
        self.assertEqual(w.main(), update_root.OK)
        self.assertEqual(w.popens[0][0], ["/usr/bin/dpkg", "--install", "--force-confdef",
                                          "--force-confold",
                                          "/run/airkeys-zero-update/airkeys-zero_0.2.1_all.deb"])

    def test_versions_checked_again_right_before(self):
        w = World()
        w.installed = ["0.2.0", "0.2.1"]        # something installed 0.2.1 meanwhile
        self.assertEqual(w.main(), update_root.NOTHING)
        self.assertEqual(w.popens, [])

    def test_failures(self):
        w = World()
        w.install_lines, w.install_rc, w.after_install = [
            "E: Could not get lock /var/lib/dpkg/lock-frontend. It is held by process 99 (apt)"], 100, "0.2.0"
        self.assertEqual(w.main(), update_root.BUSY)
        self.assertEqual(w.out.lines[-1], "RESULT\tfail\tbusy")
        w = World()
        w.install_lines, w.install_rc, w.after_install = ["dpkg: error processing archive"], 100, "0.2.0"
        self.assertEqual(w.main(), update_root.INSTALL)
        self.assertTrue(any("dpkg: error" in l for l in w.err.lines))
        self.assertIn("APT\tdpkg: error processing archive", w.out.lines)

    def test_progress_ends_at_100(self):
        # apt's status lines stop short of 100 (e.g. at 80 for one package).
        w = World()
        w.install_lines = ["pmstatus:airkeys-zero:%d:x" % p for p in (0, 20, 40, 60, 80)]
        self.assertEqual(w.main(), update_root.OK)
        self.assertEqual(w.out.lines[-2:], ["PROGRESS\t100", "RESULT\tok\t" + V])
        w = World()
        w.after_install = "0.2.0"
        w.install_rc = 100
        w.main()
        self.assertNotIn("PROGRESS\t100", w.out.lines[w.out.lines.index("PHASE\tinstall"):])

    def test_dpkg_has_the_last_word(self):
        w = World()
        w.install_rc = 100                      # e.g. another package's trigger failed
        self.assertEqual(w.main(), update_root.OK)
        w = World()
        w.after_install = None                  # rc 0, but not installed: no success
        self.assertEqual(w.main(), update_root.INSTALL)

    def test_unexpected_errors_still_clean_up(self):
        w = World()

        def boom():
            raise RuntimeError("disk on fire")
        w.ws.prepare = boom
        self.assertEqual(w.main(), update_root.FAILED)
        self.assertTrue(w.ws.cleaned)
        self.assertEqual(w.out.lines[-1], "RESULT\tfail\tfailed")

    def test_environment_is_not_read(self):
        saved = dict(os.environ)
        try:
            os.environ.update({"TZ": "Asia/Shanghai", "AIRKEYS_UPDATE_TEST": "available:9.9.9",
                               "M5APPSTORE_STATE_DIR": "/tmp/x", "https_proxy": "http://evil:1",
                               "SSL_CERT_FILE": "/tmp/ca.pem", "STORE": "/tmp/fake"})
            w = World()
            h = w.helper()
            h.zone = update_root.Helper().zone       # the default: TZ is not looked at
            self.assertEqual(h.main(["install", V]), update_root.OK)
            self.assertEqual(w.downloaded, URL)      # the default catalog first, as without TZ
            for _, kw in w.runs + w.popens:
                self.assertNotIn("TZ", kw["env"])
                self.assertFalse(any(k.startswith(("M5APP", "AIRKEYS", "SSL", "https")) for k in kw["env"]))
        finally:
            os.environ.clear()
            os.environ.update(saved)


class ProgressTest(unittest.TestCase):
    def test_apt_status_lines(self):
        self.assertEqual(update_root.apt_progress("pmstatus:airkeys-zero:42.8571:Installing x"), 42)
        self.assertEqual(update_root.apt_progress("pmstatus:dpkg-exec:150:Running"), 100)
        for line in ("dlstatus:1:20:x", "Unpacking airkeys-zero", "pmstatus:x", "pmstatus:x:y:z"):
            self.assertIsNone(update_root.apt_progress(line), line)

    def test_lock_errors(self):
        for text in ("E: Could not get lock /var/lib/dpkg/lock-frontend",
                     "E: Unable to acquire the dpkg frontend lock",
                     "dpkg: error: dpkg frontend lock was locked by another process with pid 5",
                     "E: Unable to lock directory /var/cache/apt/archives/"):
            self.assertTrue(update_root.is_lock_error(text), text)
        self.assertFalse(update_root.is_lock_error("dpkg: error processing archive"))


class LinesTest(unittest.TestCase):
    def test_stops_when_the_reader_is_gone(self):
        r, w = os.pipe()
        out = update_root.Lines(w)
        out.write("one\ttwo")
        self.assertEqual(os.read(r, 100), b"one\ttwo\n")
        os.close(r)
        out.write("nobody reads this")              # EPIPE: no exception, no signal death
        self.assertFalse(out.open)
        out.write("nor this")
        os.close(w)

    def test_one_line_per_write(self):
        r, w = os.pipe()
        update_root.Lines(w).write("a\nb")
        os.close(w)
        self.assertEqual(os.read(r, 100), b"a b\n")
        os.close(r)


class LeftoverTest(unittest.TestCase):
    """The helper waits for the installer, not for the end of its output: a
    process left behind with the pipe open must not keep it (and its lock)
    waiting for good."""

    def test_pipe_held_open_after_the_installer_exited(self):
        r, w = os.pipe()
        os.write(w, b"Setting up airkeys-zero\n")
        stdout = os.fdopen(r, "rb")

        class Proc:
            def __init__(self):
                self.stdout = stdout

            def wait(self):
                return 0

        def cleanup():
            os.close(w)                         # the leftover goes away at last
            time.sleep(0.2)
            stdout.close()
        self.addCleanup(cleanup)
        seen = []
        start = time.monotonic()
        rc, tail = update_root.run_shielded(["apt-get"], None, popen=lambda argv, **kw: Proc(),
                                            signals=lambda sig, how: None, on_line=seen.append,
                                            grace=0.3)
        self.assertLess(time.monotonic() - start, 3)
        self.assertEqual((rc, tail, seen), (0, ["Setting up airkeys-zero"], ["Setting up airkeys-zero"]))
        os.write(w, b"late\n")                  # still drained, no longer forwarded
        time.sleep(0.1)
        self.assertEqual(seen, ["Setting up airkeys-zero"])

    @unittest.skipUnless(os.name == "posix" and os.path.exists("/bin/sh"), "POSIX only")
    def test_real_installer_leaving_a_process_behind(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        pidfile = os.path.join(d, "pid")

        def kill_leftover():
            try:
                with open(pidfile) as f:
                    os.kill(int(f.read()), signal.SIGKILL)
            except (OSError, ValueError):
                pass
        self.addCleanup(kill_leftover)
        start = time.monotonic()
        rc, tail = update_root.run_shielded(
            ["/bin/sh", "-c", "echo installed; sleep 30 & echo $! > %s; exit 0" % pidfile],
            None, signals=lambda sig, how: None, env={"PATH": "/usr/bin:/bin"}, grace=0.5)
        self.assertLess(time.monotonic() - start, 10)
        self.assertEqual((rc, tail), (0, ["installed"]))


class LauncherTest(unittest.TestCase):
    def test_launcher(self):
        with open(os.path.join(ROOT, "packaging", "bin", "airkeys-zero-update"), "rb") as f:
            data = f.read()
        self.assertTrue(data.startswith(b"#!/usr/bin/python3 -IB\n"))
        self.assertNotIn(b"\r", data)               # a CRLF shebang would break it
        self.assertIn(b"os.environ.clear()", data)
        self.assertIn(b"sys.dont_write_bytecode = True", data)
        self.assertIn(b"from airkeys.update_root import main", data)
        self.assertLess(data.index(b"os.environ.clear()"), data.index(b"from airkeys"))

    def test_packaged(self):
        with open(os.path.join(ROOT, "scripts", "build-deb.sh")) as f:
            self.assertIn("packaging/bin/airkeys-zero-update", f.read())


@unittest.skipUnless(os.name == "posix" and hasattr(os, "O_NOFOLLOW"), "POSIX only")
class RunDirTest(unittest.TestCase):
    def setUp(self):
        self.parent = tempfile.mkdtemp()            # 0700, ours: stands for /run
        self.addCleanup(shutil.rmtree, self.parent, True)
        self.path = os.path.join(self.parent, "airkeys-zero-update")
        self.uid = os.getuid()

    def test_create_and_cleanup(self):
        ws = update_root.RunDir(self.path, self.uid)
        ws.prepare()
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o700)
        f, path = ws.create("a.deb")
        with f:
            f.write(b"x")
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        with self.assertRaises(FileExistsError):
            ws.create("a.deb")                      # O_EXCL
        ws.cleanup()
        self.assertFalse(os.path.exists(self.path))

    def test_leftovers_are_removed(self):
        os.mkdir(self.path, 0o700)
        with open(os.path.join(self.path, "old.deb"), "w") as f:
            f.write("x")
        ws = update_root.RunDir(self.path, self.uid)
        ws.prepare()
        self.assertEqual(os.listdir(self.path), [])
        ws.cleanup()

    def test_refuses_unsafe_places(self):
        target = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, target, True)
        os.symlink(target, self.path)               # a symlink
        with self.assertRaises(update_root.Failure):
            update_root.RunDir(self.path, self.uid).prepare()
        os.unlink(self.path)
        os.mkdir(self.path, 0o755)                  # not 0700
        with self.assertRaises(update_root.Failure):
            update_root.RunDir(self.path, self.uid).prepare()
        os.rmdir(self.path)
        with open(self.path, "w"):                  # not a directory
            pass
        with self.assertRaises(update_root.Failure):
            update_root.RunDir(self.path, self.uid).prepare()
        os.unlink(self.path)
        with self.assertRaises(update_root.Failure):    # someone else's
            update_root.RunDir(self.path, self.uid + 1).prepare()
        os.chmod(self.parent, 0o777)                # a parent others can write
        try:
            with self.assertRaises(update_root.Failure):
                update_root.RunDir(self.path, self.uid).prepare()
        finally:
            os.chmod(self.parent, 0o700)

    def test_symlinked_file_inside_is_not_followed(self):
        ws = update_root.RunDir(self.path, self.uid)
        ws.prepare()
        victim = os.path.join(self.parent, "victim")
        with open(victim, "w") as f:
            f.write("keep")
        os.symlink(victim, os.path.join(self.path, "a.deb"))
        with self.assertRaises(OSError):
            ws.create("a.deb")
        with open(victim) as f:
            self.assertEqual(f.read(), "keep")
        ws.cleanup()


@unittest.skipUnless(os.name == "posix" and hasattr(os, "O_NOFOLLOW"), "POSIX only")
class LockTest(unittest.TestCase):
    def test_one_at_a_time(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "lock")
        fd = update_root.take_lock(path, os.getuid())
        self.assertIsInstance(fd, int)
        self.assertEqual(os.stat(path).st_mode & 0o777 & ~0o600, 0)
        code = ("import sys; sys.path.insert(0, %r); from airkeys import update_root; "
                "print(update_root.take_lock(%r, %d))" % (ROOT, path, os.getuid()))
        out = subprocess.run([sys.executable, "-c", code], stdout=subprocess.PIPE).stdout
        self.assertEqual(out.strip(), b"None")      # held: busy
        os.close(fd)
        os.unlink(path)
        os.symlink(os.path.join(d, "elsewhere"), path)
        with self.assertRaises(OSError):            # O_NOFOLLOW
            update_root.take_lock(path, os.getuid())
        self.assertFalse(os.path.exists(os.path.join(d, "elsewhere")))
        with self.assertRaises(update_root.Failure):    # not root's
            update_root.take_lock(os.path.join(d, "lock2"), os.getuid() + 1)


FAKE_INSTALL = textwrap.dedent("""
    import os, sys, time
    done, pidfile = sys.argv[1], sys.argv[2]
    with open(pidfile, "w") as f:
        f.write(str(os.getpid()))
    print("pmstatus:airkeys-zero:10:Preparing", flush=True)
    print("installing", flush=True)
    for i in range(30):                 # ~3 s of "dpkg", printing all along
        time.sleep(0.1)
        print("still unpacking %d" % i, flush=True)
    with open(done, "w") as f:
        f.write("installed")
    print("pmstatus:airkeys-zero:100:Done", flush=True)
""")

DRIVER = textwrap.dedent("""
    import sys
    sys.path.insert(0, sys.argv[1])
    from airkeys import update_root
    out = update_root.Lines(1)
    out.write(update_root.MARKER)
    rc, tail = update_root.run_shielded([sys.executable, sys.argv[2], sys.argv[3], sys.argv[4]],
                                        out, on_line=lambda l: out.write("APT\\t" + l))
    out.write("still alive")            # the app is gone: must not kill us
    with open(sys.argv[5], "w") as f:
        f.write("%d %d" % (rc, len(tail)))
    sys.exit(0 if rc == 0 else 7)
""")


@unittest.skipUnless(os.name == "posix" and hasattr(os, "killpg"), "POSIX only")
class ShieldTest(unittest.TestCase):
    """The app dies and its group is signalled mid-install: the install still
    finishes and the helper exits with a meaningful status."""

    def test_install_survives_the_app(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        fake, driver = os.path.join(d, "fake_install.py"), os.path.join(d, "driver.py")
        done, pidfile, result = (os.path.join(d, n) for n in ("done", "pid", "result"))
        for path, text in ((fake, FAKE_INSTALL), (driver, DRIVER)):
            with open(path, "w") as f:
                f.write(text)
        # The "app" side: read the helper's output like updater.run_root does.
        proc = subprocess.Popen([sys.executable, driver, ROOT, fake, done, pidfile, result],
                                stdout=subprocess.PIPE, start_new_session=True)
        seen = []
        for raw in iter(proc.stdout.readline, b""):
            seen.append(raw.decode().rstrip("\n"))
            if seen[-1] == "APT\tinstalling":
                break
        self.assertEqual(seen[0], "AIRKEYS_ROOT\tstarted")
        proc.stdout.close()                         # the app is gone (EPIPE from now on)
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT, signal.SIGQUIT):
            os.killpg(proc.pid, sig)                # the launcher stops the app's group
            time.sleep(0.05)
        with open(pidfile) as f:
            child = int(f.read())
        os.kill(child, signal.SIGTERM)              # even the installer itself
        self.assertEqual(proc.wait(timeout=30), 0)
        with open(done) as f:
            self.assertEqual(f.read(), "installed")
        with open(result) as f:
            self.assertTrue(f.read().startswith("0 "))


def _dpkg_arch():
    """This system's architecture as dpkg says ("amd64", "arm64"...), or None."""
    if not os.path.exists("/usr/bin/dpkg"):
        return None
    try:
        return subprocess.run(["/usr/bin/dpkg", "--print-architecture"], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL).stdout.decode().strip() or None
    except OSError:
        return None


DPKG_ARCH = _dpkg_arch()


def serve(data):
    """A download function that "fetches" these bytes."""
    def download(url, f, size, progress=None):
        f.write(data)
        return len(data), hashlib.sha256(data).hexdigest(), hashlib.md5(data).hexdigest()
    return download


@unittest.skipUnless(os.environ.get("AIRKEYS_ROOT_E2E") == "1" and hasattr(os, "geteuid")
                     and os.geteuid() == 0 and os.path.exists("/usr/bin/dpkg-deb"),
                     "Docker end-to-end only (root, dpkg, AIRKEYS_ROOT_E2E=1)")
class EndToEndTest(unittest.TestCase):
    """As root in a throwaway Debian container: real /run directory, lock,
    dpkg-deb, dpkg --compare-versions and apt-get on a small stand-in package
    named airkeys-zero (only the catalog and the download are injected)."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        old = self.build("0.2.0~test1")[0]
        subprocess.run(["dpkg", "-i", old], check=True, stdout=subprocess.DEVNULL)
        self.addCleanup(subprocess.run, ["dpkg", "--purge", "airkeys-zero"],
                        stdout=subprocess.DEVNULL)

    def build(self, version, package="airkeys-zero", extra="", arch="all"):
        root = os.path.join(self.dir, "pkg-%s-%s-%s" % (package, version, arch))
        os.makedirs(os.path.join(root, "DEBIAN"))
        os.makedirs(os.path.join(root, "usr", "share", "doc", package))
        with open(os.path.join(root, "DEBIAN", "control"), "w") as f:
            f.write("Package: %s\nVersion: %s\nArchitecture: %s\n"
                    "Maintainer: test <test@example.invalid>\nDescription: stand-in\n%s"
                    % (package, version, arch, extra))
        with open(os.path.join(root, "usr", "share", "doc", package, "v"), "w") as f:
            f.write(version)
        out = os.path.join(self.dir, "%s_%s_%s.deb" % (package, version, arch))
        subprocess.run(["dpkg-deb", "--root-owner-group", "--build", root, out], check=True,
                       stdout=subprocess.DEVNULL)
        with open(out, "rb") as f:
            return out, f.read()

    def helper(self, cat, data, out=None, err=None):
        return update_root.Helper(out=out or Out(), err=err or Out(), fetch=lambda url: cat,
                                  download=serve(data))

    def installed_arch(self):
        return subprocess.run(["dpkg-query", "-W", "-f=${Architecture}", "airkeys-zero"],
                              stdout=subprocess.PIPE).stdout.decode()

    # An arm64 release (0.3.0 ships native code) over the installed "all"
    # one, with a "~" version published under GitHub's "." spelling.
    ARM64 = "0.2.0~test2"

    def arm64_catalog(self, data):
        return catalog(self.ARM64, data, url=pin(0, "0.2.0.test2", "arm64"))

    @unittest.skipUnless(DPKG_ARCH == "arm64", "needs an arm64 container (--platform linux/arm64)")
    def test_arm64_release(self):
        # The URL says arm64 and the package too, but it is an "all" build:
        # refused (and so is the other way round).
        wrong = self.build(self.ARM64)[1]
        self.assertEqual(self.helper(self.arm64_catalog(wrong), wrong).main(
            ["install", self.ARM64]), update_root.VERIFY)
        arm = self.build(self.ARM64, arch="arm64")[1]
        self.assertEqual(self.helper(catalog(self.ARM64, arm), arm).main(
            ["install", self.ARM64]), update_root.VERIFY)
        self.assertEqual((store.dpkg_installed(), self.installed_arch()), ("0.2.0~test1", "all"))
        # All three agree: all -> arm64 with apt-get --no-remove.
        out, err = Out(), Out()
        self.assertEqual(self.helper(self.arm64_catalog(arm), arm, out, err).main(
            ["install", self.ARM64]), update_root.OK, err.lines)
        self.assertEqual((store.dpkg_installed(), self.installed_arch()), (self.ARM64, "arm64"))
        self.assertEqual(out.lines[-1], "RESULT\tok\t" + self.ARM64)
        self.assertFalse(os.path.exists(update_root.RUN_DIR))

    @unittest.skipIf(DPKG_ARCH == "arm64", "the refusal only shows on a system that is not arm64")
    def test_arm64_release_refused_elsewhere(self):
        arm = self.build(self.ARM64, arch="arm64")[1]
        err = Out()
        self.assertEqual(self.helper(self.arm64_catalog(arm), arm, err=err).main(
            ["install", self.ARM64]), update_root.VERIFY)
        self.assertTrue(any("this system is " + DPKG_ARCH in l for l in err.lines), err.lines)
        self.assertEqual((store.dpkg_installed(), self.installed_arch()), ("0.2.0~test1", "all"))
        self.assertFalse(os.path.exists(update_root.RUN_DIR))

    def test_real_install(self):
        data = self.build("0.2.0~test2")[1]
        cat = catalog("0.2.0~test2", data)
        out, err = Out(), Out()
        self.assertEqual(self.helper(cat, data, out, err).main(["install", "0.2.0~test2"]),
                         update_root.OK, err.lines)
        self.assertEqual(store.dpkg_installed(), "0.2.0~test2")
        self.assertFalse(os.path.exists(update_root.RUN_DIR))
        self.assertIn("PHASE\tinstall", out.lines)
        self.assertEqual(out.lines[-1], "RESULT\tok\t0.2.0~test2")
        # The same again: nothing newer to install.
        self.assertEqual(self.helper(cat, data).main(["install", "0.2.0~test2"]),
                         update_root.NOTHING)

    def test_wrong_packages_are_refused(self):
        # Another package, even one the catalog vouches for: refused before apt.
        bad = self.build("0.2.0~test3", package="bash")[1]
        self.assertEqual(self.helper(catalog("0.2.0~test3", bad), bad).main(
            ["install", "0.2.0~test3"]), update_root.VERIFY)
        # Bytes that differ from the catalog's checksum: refused too.
        good = self.build("0.2.0~test3")[1]
        self.assertEqual(self.helper(catalog("0.2.0~test3", good), good[:-1] + b"\0").main(
            ["install", "0.2.0~test3"]), update_root.VERIFY)
        # An older version (apt would refuse the downgrade anyway).
        self.assertEqual(self.helper(catalog("0.1.1", good), good).main(["install", "0.1.1"]),
                         update_root.NOTHING)
        self.assertEqual(store.dpkg_installed(), "0.2.0~test1")

    def test_busy_package_system(self):
        data = self.build("0.2.0~test2")[1]
        # apt and dpkg lock with fcntl (POSIX record locks): flock(1) would
        # not stop them. Another package manager holding the lock, then:
        holder = subprocess.Popen([sys.executable, "-c", (
            "import fcntl, sys, time\n"
            "f = open('/var/lib/dpkg/lock-frontend', 'w')\n"
            "fcntl.lockf(f, fcntl.LOCK_EX)\n"
            "print('held', flush=True)\n"
            "time.sleep(60)\n")], stdout=subprocess.PIPE)
        # (Cleanups run last first: kill, then wait, then close the pipe.)
        self.addCleanup(holder.stdout.close)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), b"held")
        old_wait, update_root.LOCK_WAIT = update_root.LOCK_WAIT, 2
        try:
            self.assertEqual(self.helper(catalog("0.2.0~test2", data), data).main(
                ["install", "0.2.0~test2"]), update_root.BUSY)
        finally:
            update_root.LOCK_WAIT = old_wait
        self.assertEqual(store.dpkg_installed(), "0.2.0~test1")

    def test_never_removes_another_package(self):
        # A release that conflicts with something installed: apt-get would
        # remove it to make room (with -y, silently). --no-remove: it fails.
        victim = self.build("1.0", package="airkeys-victim")[0]
        subprocess.run(["dpkg", "-i", victim], check=True, stdout=subprocess.DEVNULL)
        self.addCleanup(subprocess.run, ["dpkg", "--purge", "airkeys-victim"],
                        stdout=subprocess.DEVNULL)
        data = self.build("0.2.0~test2", extra="Conflicts: airkeys-victim\n")[1]
        err = Out()
        self.assertEqual(self.helper(catalog("0.2.0~test2", data), data, err=err).main(
            ["install", "0.2.0~test2"]), update_root.INSTALL, err.lines)
        r = subprocess.run(["dpkg-query", "-W", "-f=${db:Status-Status}", "airkeys-victim"],
                           stdout=subprocess.PIPE)
        self.assertEqual(r.stdout, b"installed")
        self.assertEqual(store.dpkg_installed(), "0.2.0~test1")

    def test_one_helper_at_a_time(self):
        fd = update_root.take_lock()
        try:
            data = self.build("0.2.0~test2")[1]
            self.assertEqual(self.helper(catalog("0.2.0~test2", data), data).main(
                ["install", "0.2.0~test2"]), update_root.BUSY)
        finally:
            os.close(fd)

    def test_launcher_as_root(self):
        """The packaged launcher, run as sudo would run it: usage errors only
        (no network here), with a clean environment and no bytecode written."""
        env = dict(os.environ, PYTHONPATH="/nonexistent", PYTHONINSPECT="1")
        script = os.path.join(ROOT, "packaging", "bin", "airkeys-zero-update")
        code = ("import runpy, sys; sys.argv = [%r, 'install', '../x']; "
                "sys.path.insert(0, %r); runpy.run_path(%r, run_name='__main__')"
                % (script, os.path.abspath(ROOT), script))
        r = subprocess.run([sys.executable, "-IB", "-c", code], env=env, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(r.returncode, update_root.USAGE, r.stderr)
        self.assertIn(b"usage", r.stderr)


if __name__ == "__main__":
    unittest.main()
