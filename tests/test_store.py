"""The Store catalog code shared by the app and the root helper: versions,
URL pins, entry selection and the HTTPS-only fetch (no network: fake
openers and responses)."""

import gzip
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import socket
import threading
import time
import urllib.error
import urllib.request
from email.message import Message
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys import store  # noqa: E402

GH = "https://github.com/CardputerZero/packages/releases/download/apt-pool/airkeys-zero_{}_all.deb"
CN = ("https://cardputer-zero-repo.oss-cn-shenzhen.aliyuncs.com/packages/pool/main/"
      "airkeys-zero/airkeys-zero_{}_all.deb")
GH64 = GH.replace("_all.deb", "_arm64.deb")
CN64 = CN.replace("_all.deb", "_arm64.deb")

# (a, b, dpkg's answer) -- also checked against the real dpkg when there is one.
ORDER = [
    ("0.2.0", "0.2.0-1", -1), ("0.2.0-1", "0.2.1", -1), ("0.2.0~rc1", "0.2.0", -1),
    ("0.2.0~test2", "0.2.0", -1), ("0.2.0~test2", "0.2.0~test10", -1),
    ("0.2.0~test1", "0.1.1", 1), ("0.2.0+test1", "0.2.0", 1), ("0.2.0+test1", "0.2.1", -1),
    ("1:0.1", "0.9", 1), ("0.10.0", "0.9.9", 1), ("1.0", "1.0-0", 0), ("1.0a", "1.0", 1),
    ("1.0~~", "1.0~", -1), ("1.0~", "1.0", -1), ("0.1.1", "0.1.1", 0), ("0.2", "0.2.0", -1),
    ("1.0-1", "1.0-1~bpo1", 1), ("1.0.0", "1.0.00", 0), ("2.0-1", "10.0-1", -1),
    ("0.2.1-0", "0.2.1", 0), ("1.0+a", "1.0.a", -1), ("1.0-a", "1.0-1", 1),
]


def app(version="0.2.1", url=None, **over):
    entry = {"uuid": "07e157b1-869a-5235-b088-88a9c65b298f", "share_code": "AIRK",
             "title": "AirKeys Zero", "version": version, "review": {"status": "approved"},
             "download": {"type": "deb", "package": "airkeys-zero",
                          "url": GH.format(version) if url is None else url,
                          "md5": "9d04401dc2b84e36ebaeef616be70b07",
                          "sha256": "71cf9f1642b0bb7f98bc429bec23509c54f258af2ab432739764d239bd13c7e2",
                          "size": 61540}}
    for key, value in over.items():
        if key.startswith("dl_"):
            if value is None:
                entry["download"].pop(key[3:], None)
            else:
                entry["download"][key[3:]] = value
        else:
            entry[key] = value
    return entry


class VersionTest(unittest.TestCase):
    def test_order(self):
        for a, b, want in ORDER:
            self.assertEqual(store.compare_versions(a, b), want, (a, b))
            self.assertEqual(store.compare_versions(b, a), -want, (b, a))

    def test_valid_offer_versions(self):
        for v in ("0.2.1", "0.10.10", "1.0", "0.2.0~test2", "0.2.0-1", "0.2.0+test1", "1.2.3.4",
                  "0.2.0~rc1.2"):
            self.assertTrue(store.valid_version(v), v)
        for v in ("", " 0.2", "0.2\n", "../x", "a1", "v0.2", "1:0.2.1", "0.2/1", "0.2.1 ",
                  "0.2.0~" + "a" * 13, "1", "0.2.0~", "0.2.0~~a", "0" * 70, None, 2, b"0.2.1",
                  "0.2.0-1/../x", "0.2.1?x=1", "0.2.1#", "١.٢.٣"):
            self.assertFalse(store.valid_version(v), repr(v))
        self.assertLessEqual(max(len(v) for v in ("0.2.0~abcdefghijkl",)), store.MAX_OFFER)

    def test_installed_versions(self):
        for v in ("0.1.1", "1:0.2.0-1", "0.2.0~test1", "0.2.0+dev.1"):
            self.assertTrue(store.debian_version(v), v)
        for v in ("", "x1", "0.2 1", None, "0.2.1\n"):
            self.assertFalse(store.debian_version(v), repr(v))

    def test_is_newer(self):
        self.assertTrue(store.is_newer("0.2.1", "0.2.0"))
        self.assertTrue(store.is_newer("0.2.0", "0.2.0~test1"))
        self.assertFalse(store.is_newer("0.2.0", "0.2.0"))
        self.assertFalse(store.is_newer("0.1.1", "0.2.0"))       # never a downgrade
        self.assertFalse(store.is_newer("0.2.0", "0.2.0-0"))
        self.assertFalse(store.is_newer("9:0.1", "0.2.0"))        # no epochs on offer
        self.assertFalse(store.is_newer("0.2.1", "garbage"))

    def test_pins(self):
        self.assertTrue(store.pinned(GH.format("0.2.1"), "0.2.1"))
        self.assertTrue(store.pinned(CN.format("0.2.1"), "0.2.1"))
        for url, v in ((GH.format("0.2.1"), "0.2.2"),               # other version
                       (GH.format("0.2.1").replace("https:", "http:"), "0.2.1"),
                       (GH.format("0.2.1").replace("apt-pool", "staging"), "0.2.1"),
                       (GH.format("0.2.1") + "?x", "0.2.1"),
                       (GH.format("0.2.1").replace("github.com", "github.com.evil.example"), "0.2.1"),
                       ("https://evil.example/airkeys-zero_0.2.1_all.deb", "0.2.1"),
                       (GH.format("../0.2.1"), "../0.2.1"), (None, "0.2.1"), (GH, "{}"),
                       (GH.format("0.3.0.b1"), "0.3.0+b1"),     # only "~" is renamed
                       (GH.format("0.3.0.rc1"), "0.3.0~rc2")):
            self.assertFalse(store.pinned(url, v), url)

    def test_github_renamed_tilde(self):
        # GitHub turns "~" into "." in release file names (the Store's own
        # validator accepts both): such a release is still pinned.
        for pin in (GH, CN, GH64, CN64):
            self.assertTrue(store.pinned(pin.format("0.3.0.rc1"), "0.3.0~rc1"))
            self.assertTrue(store.pinned(pin.format("0.3.0~rc1"), "0.3.0~rc1"))
        entry, problems, _ = store.select_entry([app("0.3.0~rc1", url=GH.format("0.3.0.rc1"))])
        self.assertEqual((entry["version"], entry["arch"], problems), ("0.3.0~rc1", "all", []))
        entry, problems, _ = store.select_entry([app("0.3.0~rc1", url=GH64.format("0.3.0.rc1"))])
        self.assertEqual((entry["version"], entry["arch"], problems), ("0.3.0~rc1", "arm64", []))

    def test_architectures(self):
        # The file name's architecture, on both hosts: "all" or "arm64" only.
        self.assertEqual(store.ARCHES, ("all", "arm64"))
        for pin, arch in ((GH, "all"), (CN, "all"), (GH64, "arm64"), (CN64, "arm64")):
            self.assertEqual(store.pinned_arch(pin.format("0.3.0"), "0.3.0"), arch, pin)
            self.assertEqual(store.pinned_arch(pin.format("0.3.0.test1"), "0.3.0~test1"), arch, pin)
        self.assertEqual(store.pinned_arch(CN64.format("0.3.0~test1"), "0.3.0~test1"), "arm64")
        for other in ("amd64", "armhf", "arm64el", "ARM64", "any", "source", "", "arm64.deb_all"):
            url = GH.replace("_all.deb", "_%s.deb" % other).format("0.3.0")
            self.assertIsNone(store.pinned_arch(url, "0.3.0"), url)
            self.assertFalse(store.pinned(url, "0.3.0"), url)
        for url, v in ((GH64.format("0.3.0"), "0.3.1"),                        # other version
                       (GH64.format("0.3.0").replace("apt-pool", "staging"), "0.3.0"),
                       (GH64.format("0.3.0").replace("https:", "http:"), "0.3.0"),
                       (CN64.format("0.3.0").replace("/main/", "/test/"), "0.3.0"),
                       (CN64.format("0.3.0") + "#", "0.3.0"),
                       (GH64.format("0.3.0.b1"), "0.3.0+b1"), (None, "0.3.0"), (GH64, "{}"),
                       (GH64.format("0.3.0"), None)):
            self.assertIsNone(store.pinned_arch(url, v), url)


class TimezoneTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.tzfile = os.path.join(self.dir, "timezone")
        self.missing = os.path.join(self.dir, "nothing")

    def zone(self, env, content=None):
        if content is not None:
            with open(self.tzfile, "w") as f:
                f.write(content)
        return store.timezone_name(env, self.tzfile if content is not None else self.missing,
                                   self.missing)

    def test_sources_in_order(self):
        self.assertEqual(self.zone({"TZ": "Asia/Shanghai"}, "Europe/Madrid\n"), "Asia/Shanghai")
        self.assertEqual(self.zone({"TZ": ":Asia/Macau"}), "Asia/Macau")
        self.assertEqual(self.zone({"TZ": "/usr/share/zoneinfo/Asia/Hong_Kong"}), "Asia/Hong_Kong")
        self.assertEqual(self.zone({}, "  Europe/Madrid \n"), "Europe/Madrid")
        self.assertEqual(self.zone({"TZ": "  "}, "PRC\n"), "PRC")
        self.assertEqual(self.zone({}), "")

    @unittest.skipUnless(hasattr(os, "symlink") and os.name == "posix", "POSIX symlinks")
    def test_localtime_link(self):
        link = os.path.join(self.dir, "localtime")
        os.symlink("/usr/share/zoneinfo/Asia/Urumqi", link)
        self.assertEqual(store.timezone_name({}, self.missing, link), "Asia/Urumqi")

    def test_system_timezone_ignores_tz(self):
        # The app must order the catalogs as root does (root has no TZ).
        with mock.patch.dict(os.environ, {"TZ": "Asia/Shanghai"}):
            self.assertEqual(store.system_timezone(), store.timezone_name(environ={}))
        with mock.patch.object(store, "timezone_name", return_value="PRC") as tz:
            self.assertEqual(store.system_timezone(), "PRC")
        tz.assert_called_once_with(environ={})

    def test_order_of_catalogs(self):
        for zone in ("Asia/Shanghai", "Asia/Hong_Kong", "PRC", "Asia/Kashgar"):
            self.assertEqual(store.catalog_urls(zone), [store.CATALOG_CN, store.CATALOG_DEFAULT])
        for zone in ("Asia/Singapore", "Australia/Perth", "Europe/Madrid", "", "asia/shanghai"):
            self.assertEqual(store.catalog_urls(zone), [store.CATALOG_DEFAULT, store.CATALOG_CN])

    def test_catalogs_are_https(self):
        for url in (store.CATALOG_DEFAULT, store.CATALOG_CN) + store.URL_PINS:
            self.assertTrue(url.startswith("https://"), url)


class SelectTest(unittest.TestCase):
    def test_real_catalog_entries(self):
        for url, arch in ((GH, "all"), (CN, "all"), (GH64, "arm64"), (CN64, "arm64")):
            entry, problems, store_only = store.select_entry([{"x": 1}, "junk",
                                                              app(url=url.format("0.2.1"))])
            self.assertEqual((problems, store_only), ([], None))
            self.assertEqual(entry, {"version": "0.2.1", "arch": arch, "url": url.format("0.2.1"),
                                     "sha256": app()["download"]["sha256"],
                                     "md5": app()["download"]["md5"], "size": 61540})

    def test_uuid_is_ignored(self):
        entry, _, _ = store.select_entry([app(uuid="6d568134-613d-58f1-aa93-17448ffc35c9")])
        self.assertIsNotNone(entry)
        entry, _, _ = store.select_entry([app(uuid=None)])
        self.assertIsNotNone(entry)

    def test_rejected_entries(self):
        cases = [
            dict(share_code="AIRX"), dict(dl_type="zip"), dict(dl_sha256=None),
            dict(dl_sha256="ab" * 31), dict(dl_md5="zz"), dict(dl_size=0), dict(dl_size="61540"),
            dict(dl_size=True), dict(dl_size=store.MAX_DEB + 1), dict(version="v0.2"),
            dict(url="https://evil.example/airkeys-zero_0.2.1_all.deb"),
            dict(url=GH.format("0.2.2")),
        ]
        for over in cases:
            entry, problems, _ = store.select_entry([app(**over)])
            self.assertIsNone(entry, over)
            self.assertEqual(len(problems), 1, over)
        # Not reviewed yet: silently not offered (normal while a version waits).
        for review in ({"status": "pending"}, None, "approved"):
            self.assertEqual(store.select_entry([app(review=review)]), (None, [], None))
        # Another package with the AIRK code, or no package at all: not ours.
        self.assertEqual(store.select_entry([app(dl_package="other")]), (None, [], None))

    def test_store_only(self):
        # A newer approved release at an address AirKeys does not pin
        # (another architecture, a moved pool...; the Store app also takes
        # http://): never an entry, but its version is reported so the app
        # can point to the Store app.
        for url in ("https://evil.example/airkeys-zero_0.3.0_arm64.deb",
                    GH.replace("_all.deb", "_armhf.deb").format("0.3.0"),
                    GH64.format("0.3.0").replace("apt-pool", "apt-pool-v2"),
                    "http://cardputer.cc/airkeys-zero_0.3.0_arm64.deb",
                    "HTTPS://cardputer.cc/airkeys-zero_0.3.0_arm64.deb "):
            entry, problems, store_only = store.select_entry([app("0.2.1"),
                                                              app("0.3.0", url=url)])
            self.assertEqual((entry["version"], store_only), ("0.2.1", "0.3.0"), url)
            self.assertEqual(len(problems), 1)
            self.assertIn("not a Store release URL", problems[0])
        # Its size or checksums are not what root accepts (e.g. bigger than
        # MAX_DEB), even at a pinned address: also only for the Store app.
        bad = "https://evil.example/airkeys-zero_0.3.0_arm64.deb"
        for over in (dict(dl_sha256=None), dict(dl_sha256="ab" * 31), dict(dl_md5="zz"),
                     dict(dl_size=0), dict(dl_size=None), dict(dl_size=store.MAX_DEB + 1)):
            for url in (bad, GH64.format("0.3.0")):
                entry, problems, store_only = store.select_entry([app("0.3.0", url=url, **over)])
                self.assertEqual((entry, len(problems), store_only), (None, 1, "0.3.0"), (over, url))
        # No web address (the Store app could not download it either), or
        # not an approved AIRK .deb of airkeys-zero with a valid version:
        # nothing.
        for over in (dict(url=""), dict(url="  "), dict(url=42), dict(dl_url=None),
                     dict(url="/pool/airkeys-zero_0.3.0_arm64.deb"), dict(url="https:///x.deb"),
                     dict(url="file:///tmp/airkeys-zero_0.3.0_arm64.deb"), dict(url="http://["),
                     dict(share_code="AIRX"), dict(dl_type="zip"), dict(dl_package="other"),
                     dict(review={"status": "pending"})):
            url = over.pop("url", bad)
            self.assertIsNone(store.select_entry([app("0.3.0", url=url, **over)])[2], (url, over))
        self.assertIsNone(store.select_entry([app("v0.3", url=bad)])[2])
        self.assertIsNone(store.select_entry([app("0.3.0;id", url=bad)])[2])
        # The newest of several; a pinned entry is never "store only".
        entry, _, store_only = store.select_entry([
            app("0.3.1", url=bad.replace("0.3.0", "0.3.1")), app("0.3.0", url=bad),
            app("0.2.1", url=GH64.format("0.2.1"))])
        self.assertEqual((entry["version"], entry["arch"], store_only), ("0.2.1", "arm64", "0.3.1"))
        self.assertIsNone(store.select_entry([app("0.3.0")])[2])

    def test_mixed_architectures_newest_wins(self):
        for first, second in ((GH, GH64), (GH64, GH), (CN, CN64), (CN64, CN)):
            entry, problems, _ = store.select_entry([app("0.2.1", url=first.format("0.2.1")),
                                                     app("0.3.0", url=second.format("0.3.0"))])
            self.assertEqual((entry["version"], entry["url"], problems),
                             ("0.3.0", second.format("0.3.0"), []))
            entry, _, _ = store.select_entry([app("0.3.0", url=second.format("0.3.0")),
                                              app("0.2.1", url=first.format("0.2.1"))])
            self.assertEqual(entry["url"], second.format("0.3.0"))

    def test_md5_is_optional(self):
        entry, _, _ = store.select_entry([app(dl_md5=None)])
        self.assertIsNone(entry["md5"])

    def test_newest_wins(self):
        entry, _, _ = store.select_entry([app("0.2.1"), app("0.2.3"), app("0.2.2")])
        self.assertEqual(entry["version"], "0.2.3")

    def test_problems_do_not_echo_long_values(self):
        _, problems, _ = store.select_entry([app(version="x" * 500)])
        self.assertLess(len(problems[0]), 100)

    def test_parse(self):
        self.assertEqual(store.parse_catalog(b'{"apps": [1]}'), [1])
        self.assertEqual(store.parse_catalog(b'[1]'), [1])
        for bad in (b"{}", b'{"apps": 3}', b"null", b"not json", b'"x"'):
            with self.assertRaises(ValueError):
                store.parse_catalog(bad)


class FakeResponse:
    def __init__(self, body, headers=None, url="https://cardputer.cc/x", status=200):
        self.body = io.BytesIO(body)
        self.headers = Message()
        for k, v in (headers or {}).items():
            self.headers[k] = v
        self.url, self.status, self.closed = url, status, False

    def read(self, n=-1):
        return self.body.read(n)

    def read1(self, n=-1):          # one "recv": at most 1000 bytes
        return self.body.read(min(n, 1000) if n >= 0 else 1000)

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
        if isinstance(answer, Exception):
            raise answer
        return answer


class FetchTest(unittest.TestCase):
    def test_plain_and_gzip(self):
        body = json.dumps({"apps": [app()]}).encode()
        for resp in (FakeResponse(body), FakeResponse(gzip.compress(body), {"Content-Encoding": "gzip"})):
            opener = FakeOpener(resp)
            self.assertEqual(store.fetch_catalog(store.CATALOG_DEFAULT, opener), body)
            req = opener.requests[0]
            self.assertEqual(req.get_header("User-agent"), "AirKeys-Zero/" + store.__version__)
            self.assertEqual(req.get_header("Accept-encoding"), "gzip")
            self.assertTrue(resp.closed)

    def test_size_caps(self):
        big = b"x" * 5000
        for resp in (FakeResponse(big), FakeResponse(gzip.compress(big), {"Content-Encoding": "gzip"})):
            with self.assertRaises(store.TooBig):
                store.fetch_catalog(store.CATALOG_DEFAULT, FakeOpener(resp), max_bytes=4096)
        # A gzip bomb is stopped at the cap, not unpacked whole.
        bomb = gzip.compress(b"\0" * (8 * 1024 * 1024))
        with self.assertRaises(store.TooBig):
            store.fetch_catalog(store.CATALOG_DEFAULT,
                                FakeOpener(FakeResponse(bomb, {"Content-Encoding": "gzip"})),
                                max_bytes=1024 * 1024)

    def test_bad_answers(self):
        cases = [FakeResponse(b"{}", {"Content-Encoding": "br"}),
                 FakeResponse(gzip.compress(b"{}" * 100)[:-12], {"Content-Encoding": "gzip"}),
                 FakeResponse(b"not gzip", {"Content-Encoding": "gzip"}),
                 FakeResponse(b"{}", url="http://cardputer.cc/x"),
                 FakeResponse(b"{}", status=203)]
        for resp in cases:
            with self.assertRaises(store.FetchError) as cm:
                store.fetch_catalog(store.CATALOG_DEFAULT, FakeOpener(resp))
            self.assertEqual(cm.exception.kind, "bad")

    def test_errors(self):
        for exc, kind in ((urllib.error.URLError("dns"), "offline"), (TimeoutError(), "offline"),
                          (ConnectionResetError(), "offline"),
                          (urllib.error.HTTPError("u", 404, "no", Message(), io.BytesIO()), "bad"),
                          (store.RedirectRefused("http"), "bad")):
            with self.assertRaises(store.FetchError) as cm:
                store.fetch_catalog(store.CATALOG_DEFAULT, FakeOpener(exc))
            self.assertEqual(cm.exception.kind, kind, exc)

    def test_never_anything_but_https(self):
        opener = FakeOpener()
        for url in ("http://cardputer.cc/x", "file:///etc/passwd", "ftp://x/y", "data:,{}"):
            with self.assertRaises(store.FetchError):
                store.fetch_catalog(url, opener)
        self.assertEqual(opener.requests, [])

    def test_slow_server_is_given_up(self):
        clock = iter(range(0, 10000, 100)).__next__
        resp = FakeResponse(b"x" * (store.CHUNK * 4))
        with self.assertRaises(store.FetchError) as cm:
            store.fetch_catalog(store.CATALOG_DEFAULT, FakeOpener(resp), clock=clock)
        self.assertEqual(cm.exception.kind, "offline")

    def test_download(self):
        data = os.urandom(200000)
        out, seen = io.BytesIO(), []
        count, sha256, md5 = store.download(GH.format("0.2.1"), out, len(data), seen.append,
                                            FakeOpener(FakeResponse(data)))
        import hashlib
        self.assertEqual((count, sha256, md5), (len(data), hashlib.sha256(data).hexdigest(),
                                                hashlib.md5(data).hexdigest()))
        self.assertEqual(out.getvalue(), data)
        self.assertEqual(seen[-1], 100)
        self.assertEqual(seen, sorted(set(seen)))
        # Shorter: the caller sees the count. Longer, or announced longer: a
        # failed download ("bad", worth another try), not TooBig (which the
        # root helper treats as a package that failed its checks).
        count, _, _ = store.download(GH.format("0.2.1"), io.BytesIO(), len(data) + 5, None,
                                     FakeOpener(FakeResponse(data)))
        self.assertEqual(count, len(data))
        for resp in (FakeResponse(data), FakeResponse(data, {"Content-Length": str(len(data))})):
            with self.assertRaises(store.FetchError) as cm:
                store.download(GH.format("0.2.1"), io.BytesIO(), len(data) - 1, None, FakeOpener(resp))
            self.assertNotIsInstance(cm.exception, store.TooBig)
            self.assertEqual(cm.exception.kind, "bad")
        with self.assertRaises(store.FetchError):
            store.download(GH.format("0.2.1"), io.BytesIO(), len(data), None,
                           FakeOpener(FakeResponse(data, {"Content-Encoding": "gzip"})))
        for size in (0, -1, store.MAX_DEB + 1, "5"):
            with self.assertRaises(store.TooBig):
                store.download(GH.format("0.2.1"), io.BytesIO(), size, None, FakeOpener())


class TrickleTest(unittest.TestCase):
    """A real local server that sends a byte now and then: the deadline must
    hold (the socket timeout alone never fires)."""

    def setUp(self):
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(1)
        self.addCleanup(self.server.close)
        self.stop = threading.Event()
        self.addCleanup(self.stop.set)
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        conn, _ = self.server.accept()
        with conn:
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 70000\r\n\r\n")
            while not self.stop.is_set():
                try:
                    conn.sendall(b"x")
                except OSError:
                    return
                time.sleep(0.05)

    def test_deadline_holds(self):
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", self.server.getsockname()[1], timeout=5)
        self.addCleanup(conn.close)
        conn.request("GET", "/")
        resp = conn.getresponse()
        start = time.monotonic()
        with self.assertRaises(store.FetchError) as cm:
            for _ in store._chunks(resp, start + 0.5):
                pass
        self.assertEqual(cm.exception.kind, "offline")
        # read(CHUNK) would wait for 64 KB, about an hour at this pace.
        self.assertLess(time.monotonic() - start, 3)


class RedirectTest(unittest.TestCase):
    """The real opener's redirect rule, without network."""

    def handler(self):
        return [h for h in store.make_opener().handlers if isinstance(h, store._HttpsOnlyRedirects)][0]

    def test_https_redirects_are_followed(self):
        req = urllib.request.Request(GH.format("0.2.1"))
        new = self.handler().redirect_request(
            req, io.BytesIO(), 302, "Found", Message(),
            "https://release-assets.githubusercontent.com/github-production-release-asset/1/x")
        self.assertTrue(new.full_url.startswith("https://release-assets."))

    def test_other_redirects_are_refused(self):
        for target in ("http://cardputer.cc/generated/registry.json", "ftp://x/y", "file:///etc"):
            with self.assertRaises(store.RedirectRefused):
                self.handler().redirect_request(urllib.request.Request(store.CATALOG_DEFAULT),
                                                io.BytesIO(), 301, "Moved", Message(), target)

    def test_opener_has_no_plain_handlers(self):
        names = {type(h).__name__ for h in store.make_opener().handlers}
        self.assertNotIn("HTTPHandler", names)
        self.assertNotIn("FileHandler", names)
        self.assertNotIn("FTPHandler", names)
        self.assertNotIn("DataHandler", names)
        self.assertNotIn("ProxyHandler", names)
        self.assertEqual(self.handler().max_redirections, 3)
        with self.assertRaises(urllib.error.URLError):
            store.make_opener().open("http://127.0.0.1:9/")


class FindReleaseTest(unittest.TestCase):
    def fetcher(self, answers):
        calls = []

        def fetch(url):
            calls.append(url)
            answer = answers[url]
            if isinstance(answer, Exception):
                raise answer
            return answer
        return fetch, calls

    def test_first_catalog_that_answers(self):
        good = json.dumps({"apps": [app(url=CN.format("0.2.1"))]}).encode()
        fetch, calls = self.fetcher({store.CATALOG_DEFAULT: store.FetchError("offline", "dns"),
                                     store.CATALOG_CN: good})
        status, entry, _, _ = store.find_release(store.catalog_urls(""), fetch)
        self.assertEqual((status, entry["version"]), ("ok", "0.2.1"))
        self.assertEqual(calls, [store.CATALOG_DEFAULT, store.CATALOG_CN])

    def test_a_catalog_without_airkeys_is_an_answer(self):
        fetch, calls = self.fetcher({store.CATALOG_DEFAULT: b'{"apps": []}'})
        self.assertEqual(store.find_release(store.catalog_urls(""), fetch), ("ok", None, [], None))
        self.assertEqual(len(calls), 1)

    def test_store_only_release(self):
        cat = json.dumps({"apps": [app("0.3.0", url="https://cardputer.cc/x/airkeys-zero_0.3.0_arm64.deb"),
                                   app("0.2.1", url=CN64.format("0.2.1"))]}).encode()
        fetch, _ = self.fetcher({store.CATALOG_DEFAULT: cat})
        status, entry, problems, store_only = store.find_release(store.catalog_urls(""), fetch)
        self.assertEqual((status, entry["version"], entry["arch"], store_only),
                         ("ok", "0.2.1", "arm64", "0.3.0"))
        self.assertEqual(len(problems), 1)

    def test_failures(self):
        off = store.FetchError("offline", "x")
        fetch, _ = self.fetcher({store.CATALOG_DEFAULT: off, store.CATALOG_CN: off})
        self.assertEqual(store.find_release(store.catalog_urls(""), fetch)[0], "offline")
        fetch, _ = self.fetcher({store.CATALOG_DEFAULT: off, store.CATALOG_CN: b"garbage"})
        self.assertEqual(store.find_release(store.catalog_urls(""), fetch)[0], "error")
        fetch, _ = self.fetcher({store.CATALOG_DEFAULT: b"[" * 100000, store.CATALOG_CN: off})
        self.assertEqual(store.find_release(store.catalog_urls(""), fetch)[0], "error")


class DpkgInstalledTest(unittest.TestCase):
    def run_with(self, rc, out):
        def run(argv, **kw):
            self.argv, self.kw = argv, kw
            return subprocess.CompletedProcess(argv, rc, out, b"")
        return store.dpkg_installed(run)

    def test_answers(self):
        self.assertEqual(self.run_with(0, b"installed\t0.2.0\n"), "0.2.0")
        self.assertEqual(self.argv[:2], ["/usr/bin/dpkg-query", "-W"])
        self.assertEqual(self.kw["env"], {"PATH": store.SAFE_PATH, "LC_ALL": "C"})
        for rc, out in ((0, b"config-files\t0.2.0"), (1, b""), (0, b"installed\tgarbage version"),
                        (0, b"")):
            self.assertIsNone(self.run_with(rc, out), out)

    def test_no_dpkg(self):
        def run(argv, **kw):
            raise FileNotFoundError(argv[0])
        self.assertIsNone(store.dpkg_installed(run))


@unittest.skipUnless(os.path.exists("/usr/bin/dpkg"), "needs dpkg (Debian)")
class DpkgCrossCheckTest(unittest.TestCase):
    """The port must order versions exactly like dpkg itself."""

    def test_same_as_dpkg(self):
        for a, b, _ in ORDER:
            for op, want in (("lt", -1), ("eq", 0), ("gt", 1)):
                rc = subprocess.run(["dpkg", "--compare-versions", a, op, b]).returncode
                self.assertEqual(rc == 0, store.compare_versions(a, b) == want, (a, op, b))


if __name__ == "__main__":
    unittest.main()
