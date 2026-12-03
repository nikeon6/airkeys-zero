"""The CardputerZero Store's catalog, read the same way by the app and by root.

AirKeys checks for a newer version of itself in the Store's public catalog,
and "Update now" installs exactly the package the Store would install. It does
not run the Store's own program for that: the Store fetches its default
catalog through a redirect to plain HTTP and keeps its download state in the
user's home, so trusting it would let anyone on the network path, or any
program running as the user, choose what root installs. Instead both sides of
AirKeys use the code below:

- The two official catalogs, HTTPS only (constants, never taken from the
  environment or the settings). A redirect to anything but https:// is
  refused, and TLS is checked against the system's CA certificates.
- Only an approved "airkeys-zero" Debian package with share code AIRK counts,
  and its download URL must be exactly one of the Store's own release paths
  for that version and an architecture AirKeys knows (URL_PINS, ARCHES). A
  newer approved release that fails that URL check, or the size and
  checksum checks, is not installed: the app says it is in the Store and
  points to the Store app (store_only).
- Versions are compared with dpkg's rules (a port of dpkg's verrevcmp), and an
  offered version must match a strict pattern before it is shown, compared or
  passed to sudo.

The app (as the desktop user) uses this for the check; the root helper
(airkeys/update_root.py) fetches the catalog again itself and downloads,
verifies and installs the package. Nothing is sent but an HTTPS GET with the
User-Agent "AirKeys-Zero/<version>": no device, user or PC data.

Standard library only: the root helper imports it under "python3 -I".
"""

import hashlib
import http.client
import json
import os
import re
import ssl
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

from . import __version__

PACKAGE = "airkeys-zero"
SHARE_CODE = "AIRK"

# The Store's own catalogs (main/backend/appstore_native.cpp, kDefaultUrl and
# kCnUrl). The default one is fetched straight from cardputer.cc over HTTPS:
# the Store's github.io address answers with a redirect to plain HTTP there,
# which AirKeys never follows.
CATALOG_DEFAULT = "https://cardputer.cc/generated/registry.json"
CATALOG_CN = "https://cardputer-zero-repo.oss-cn-shenzhen.aliyuncs.com/packages/cn/registry.json"
# The Store's "Auto" region: these timezones try the China mirror first.
CHINA_ZONES = frozenset({"Asia/Shanghai", "Asia/Chongqing", "Asia/Harbin", "Asia/Urumqi",
                         "Asia/Kashgar", "Asia/Hong_Kong", "Asia/Macau", "PRC"})

# Where the Store's release pipeline publishes AirKeys. Only its own pipeline
# can put files there ("apt-pool", not the "staging" releases), so a forged
# catalog entry cannot point root at somebody else's package. GitHub renames
# release files with "~" in the version ("~" becomes "."; the Store's own
# validator accepts both spellings), so that spelling of the same pins counts
# too: it is still the Store's directory and the version's own file name, and
# root checks the package's Version field before installing it anyway.
# {v} is the version, {a} the architecture in the file name: "all" (pure
# Python, up to 0.2.x) or "arm64" (a release with native code, e.g. 0.3.0's
# speech library). Root installs a package only if its Architecture field is
# the one in its URL, and an arm64 one only on a system dpkg says is arm64.
ARCHES = ("all", "arm64")
URL_PINS = (
    "https://github.com/CardputerZero/packages/releases/download/apt-pool/airkeys-zero_{v}_{a}.deb",
    "https://cardputer-zero-repo.oss-cn-shenzhen.aliyuncs.com/packages/pool/main/"
    "airkeys-zero/airkeys-zero_{v}_{a}.deb",
)

# An offered version: plain numbers with an optional Debian suffix
# ("0.2.1", "0.10.0-1", "0.2.0~test2"), short enough to draw on the screen.
# No epoch (":") and no "/": it goes into a URL, a file name and sudo's argv.
OFFER_RE = re.compile(r"[0-9]{1,4}(?:\.[0-9]{1,4}){1,3}(?:[~+-][0-9A-Za-z][0-9A-Za-z.~+]{0,11})?")
MAX_OFFER = 20
# Any Debian version (dpkg-query's answer for the installed package).
DEBIAN_RE = re.compile(r"(?:[0-9]{1,9}:)?[0-9][A-Za-z0-9.+~-]{0,62}")

SAFE_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
DPKG_QUERY = "/usr/bin/dpkg-query"

TIMEOUT = 30                    # s, each connect/read
CATALOG_DEADLINE = 120          # s, a whole catalog download
MAX_CATALOG = 16 * 1024 * 1024  # bytes, decompressed (the catalog is ~1.3 MB)
MAX_DEB = 50 * 1024 * 1024      # bytes, the largest package accepted
MAX_REDIRECTS = 3
CHUNK = 64 * 1024
USER_AGENT = "AirKeys-Zero/" + __version__


class FetchError(Exception):
    """A download that failed. kind: "offline" (no answer: DNS, connection,
    TLS, timeout) or "bad" (an answer that is not usable: HTTP error, refused
    redirect, wrong encoding, too big, cut short)."""

    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


class TooBig(FetchError):
    def __init__(self, message):
        super().__init__("bad", message)


# ------------------------------------------------------------------ versions
def valid_version(v):
    """Is v a version AirKeys accepts from a catalog?"""
    return isinstance(v, str) and len(v) <= MAX_OFFER and OFFER_RE.fullmatch(v) is not None


def debian_version(v):
    return isinstance(v, str) and DEBIAN_RE.fullmatch(v) is not None


def _order(c):
    # dpkg lib/dpkg/version.c order(): "~" sorts before anything, even the end.
    if c == "" or _digit(c):
        return 0
    if c.isascii() and c.isalpha():
        return ord(c)
    if c == "~":
        return -1
    return ord(c) + 256


def _digit(c):
    return c != "" and "0" <= c <= "9"


def _verrevcmp(a, b):
    """dpkg's verrevcmp(): compare two upstream (or revision) strings."""
    i = j = 0
    at = lambda s, k: s[k] if k < len(s) else ""    # noqa: E731
    while i < len(a) or j < len(b):
        first_diff = 0
        while (i < len(a) and not _digit(a[i])) or (j < len(b) and not _digit(b[j])):
            ac, bc = _order(at(a, i)), _order(at(b, j))
            if ac != bc:
                return ac - bc
            i += 1
            j += 1
        while at(a, i) == "0":
            i += 1
        while at(b, j) == "0":
            j += 1
        while _digit(at(a, i)) and _digit(at(b, j)):
            if not first_diff:
                first_diff = ord(a[i]) - ord(b[j])
            i += 1
            j += 1
        if _digit(at(a, i)):
            return 1
        if _digit(at(b, j)):
            return -1
        if first_diff:
            return first_diff
    return 0


def _split(v):
    epoch, colon, rest = v.partition(":")
    if not colon:
        epoch, rest = "0", v
    upstream, hyphen, revision = rest.rpartition("-")
    if not hyphen:
        upstream, revision = rest, ""
    return int(epoch or "0"), upstream, revision


def compare_versions(a, b):
    """-1, 0 or 1 as dpkg --compare-versions would order two Debian versions
    (epoch, then upstream, then revision; "~" sorts first; "1.0" == "1.0-0").
    Never the Store's own prefix test, which would offer downgrades."""
    ea, ua, ra = _split(a)
    eb, ub, rb = _split(b)
    r = (ea > eb) - (ea < eb)
    if not r:
        r = _verrevcmp(ua, ub) or _verrevcmp(ra, rb)
    return (r > 0) - (r < 0)


def is_newer(a, b):
    """a is a valid offer and a later version than the installed b."""
    return valid_version(a) and debian_version(b) and compare_versions(a, b) > 0


def pinned_arch(url, version):
    """The architecture ("all" or "arm64") if url is exactly one of the
    Store's release URLs for that version (its file name as published, or
    with GitHub's "~" -> "." renaming), else None."""
    if not (valid_version(version) and isinstance(url, str)):
        return None
    for arch in ARCHES:
        if url in [pin.format(v=v, a=arch) for pin in URL_PINS
                   for v in (version, version.replace("~", "."))]:
            return arch
    return None


def pinned(url, version):
    """Is url exactly one of the Store's release URLs for that version?"""
    return pinned_arch(url, version) is not None


def dpkg_installed(run=subprocess.run):
    """airkeys-zero's version if dpkg has it installed, else None."""
    try:
        r = run([DPKG_QUERY, "-W", "-f=${db:Status-Status}\t${Version}", PACKAGE],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                env={"PATH": SAFE_PATH, "LC_ALL": "C"}, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    status, _, version = r.stdout.decode("utf-8", "replace").strip().partition("\t")
    return version if status == "installed" and debian_version(version) else None


# ------------------------------------------------------------------ catalogs
def _after_zoneinfo(path):
    marker = "zoneinfo/"
    k = path.find(marker)
    return path[k + len(marker):] if k >= 0 else ""


def timezone_name(environ=None, timezone_file="/etc/timezone", localtime="/etc/localtime"):
    """The system timezone's name, as the Store reads it: TZ, /etc/timezone,
    then the /etc/localtime link. No network lookup. ("" if unknown.)"""
    env = os.environ if environ is None else environ
    tz = (env.get("TZ") or "").strip()
    if tz.startswith(":"):
        tz = tz[1:]
    if tz:
        return (_after_zoneinfo(tz) if tz.startswith("/") else "") or tz
    try:
        with open(timezone_file, encoding="utf-8", errors="replace") as f:
            line = f.readline(256).strip()
        if line:
            return line
    except OSError:
        pass
    try:
        zone = _after_zoneinfo(os.path.normpath(os.readlink(localtime)))
        if zone:
            return zone
    except (OSError, ValueError):
        pass
    return _after_zoneinfo(os.path.realpath(localtime))


def system_timezone():
    """The system's own timezone, never TZ: the root helper runs with an
    emptied environment, and the app must pick the catalogs in the same
    order, or the two could read different catalogs (which may disagree for
    a while) and an offer the app saw would be "gone" for root."""
    return timezone_name(environ={})


def catalog_urls(zone):
    """The catalogs to try, in order: the China mirror first in Chinese
    timezones (like the Store's Auto region), the default one otherwise."""
    if zone in CHINA_ZONES:
        return [CATALOG_CN, CATALOG_DEFAULT]
    return [CATALOG_DEFAULT, CATALOG_CN]


class RedirectRefused(urllib.error.URLError):
    pass


class _HttpsOnlyRedirects(urllib.request.HTTPRedirectHandler):
    """Follows at most MAX_REDIRECTS redirects, and only to https:// (GitHub's
    release downloads redirect to its https asset servers)."""

    max_redirections = MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme.lower() != "https":
            fp.close()
            raise RedirectRefused("refused a redirect to a non-HTTPS address")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def make_opener(context=None):
    """An opener that can only speak HTTPS with certificate checks. No proxy
    from the environment is used (the root side has none, and both sides must
    reach the same servers), and there is no http://, file:// or ftp://
    handler at all."""
    opener = urllib.request.OpenerDirector()
    for handler in (urllib.request.UnknownHandler(),
                    urllib.request.HTTPSHandler(context=context or ssl.create_default_context()),
                    _HttpsOnlyRedirects(), urllib.request.HTTPDefaultErrorHandler(),
                    urllib.request.HTTPErrorProcessor()):
        opener.add_handler(handler)
    return opener


def _open(url, headers, opener, timeout):
    if urllib.parse.urlsplit(url).scheme != "https":
        raise FetchError("bad", "not an HTTPS address")
    req = urllib.request.Request(url, headers=dict(headers, **{"User-Agent": USER_AGENT}))
    try:
        resp = (opener or make_opener()).open(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        e.close()
        raise FetchError("bad", "HTTP %s" % e.code)
    except urllib.error.URLError as e:
        raise FetchError("bad" if isinstance(e, RedirectRefused) else "offline",
                         str(getattr(e, "reason", e)))
    except (OSError, ValueError, http.client.HTTPException) as e:   # timeouts, resets...
        raise FetchError("offline", str(e) or type(e).__name__)
    if urllib.parse.urlsplit(resp.geturl()).scheme != "https" or getattr(resp, "status", 200) != 200:
        resp.close()
        raise FetchError("bad", "unexpected answer")
    return resp


def _chunks(resp, deadline, clock=time.monotonic):
    """The response's data as it arrives, until deadline. read1() returns
    after at most one read from the socket (each within TIMEOUT), so the
    deadline holds against a server that sends a byte now and then; read()
    would wait for a whole CHUNK however long that takes."""
    while True:
        if clock() > deadline:
            raise FetchError("offline", "too slow")
        try:
            data = resp.read1(CHUNK)
        except (OSError, ValueError, http.client.HTTPException) as e:
            raise FetchError("offline", str(e) or type(e).__name__)
        if not data:
            return
        yield data


def fetch_catalog(url, opener=None, timeout=TIMEOUT, max_bytes=MAX_CATALOG,
                  clock=time.monotonic):
    """The catalog's bytes (gzip accepted and unpacked, at most max_bytes).
    Raises FetchError."""
    resp = _open(url, {"Accept-Encoding": "gzip", "Accept": "application/json"}, opener, timeout)
    try:
        encoding = (resp.headers.get("Content-Encoding") or "identity").strip().lower()
        deadline = clock() + CATALOG_DEADLINE
        out = bytearray()
        if encoding == "gzip":
            unzip = zlib.decompressobj(16 + zlib.MAX_WBITS)
            for data in _chunks(resp, deadline, clock):
                while data:
                    try:
                        out += unzip.decompress(data, max_bytes + 1 - len(out))
                    except zlib.error as e:
                        raise FetchError("bad", "gzip: %s" % e)
                    if len(out) > max_bytes:
                        raise TooBig("catalog too big")
                    data = unzip.unconsumed_tail
                if unzip.eof:
                    break
            out += unzip.flush()
            if len(out) > max_bytes:
                raise TooBig("catalog too big")
            if not unzip.eof:
                raise FetchError("bad", "catalog cut short")
        elif encoding == "identity":
            for data in _chunks(resp, deadline, clock):
                out += data
                if len(out) > max_bytes:
                    raise TooBig("catalog too big")
        else:
            raise FetchError("bad", "unexpected encoding")
        return bytes(out)
    finally:
        resp.close()


def download(url, fileobj, size, progress=None, opener=None, timeout=TIMEOUT,
             deadline=900, clock=time.monotonic):
    """Copy url into fileobj, expecting exactly size bytes. Returns (bytes
    written, sha256 hex, md5 hex); fewer bytes show in the count.
    progress(percent) is called as it goes. Raises FetchError, also when the
    server announces or sends more than size bytes: that is a download
    problem (e.g. a mirror still being updated), stopped at once and worth
    another try, not a package that failed its checks. TooBig only for a
    size no catalog entry may have."""
    if not (isinstance(size, int) and 0 < size <= MAX_DEB):
        raise TooBig("bad size")
    resp = _open(url, {"Accept-Encoding": "identity"}, opener, timeout)
    try:
        if (resp.headers.get("Content-Encoding") or "identity").strip().lower() != "identity":
            raise FetchError("bad", "unexpected encoding")
        length = resp.headers.get("Content-Length")
        if length is not None and length.strip().isdigit() and int(length) != size:
            raise FetchError("bad", "the server's file has another size")
        sha256, md5 = hashlib.sha256(), hashlib.md5()
        count, shown = 0, -1
        for data in _chunks(resp, clock() + deadline, clock):
            count += len(data)
            if count > size:
                raise FetchError("bad", "more data than expected")
            sha256.update(data)
            md5.update(data)
            fileobj.write(data)
            pct = count * 100 // size
            if progress and pct != shown:
                shown = pct
                progress(pct)
        return count, sha256.hexdigest(), md5.hexdigest()
    finally:
        resp.close()


def parse_catalog(data):
    """The list of app entries of a catalog (raises ValueError)."""
    raw = json.loads(data.decode("utf-8") if isinstance(data, bytes) else data)
    apps = raw.get("apps") if isinstance(raw, dict) else raw
    if not isinstance(apps, list):
        raise ValueError("no app list")
    return apps


_HEX64 = re.compile(r"[0-9a-fA-F]{64}")
_HEX32 = re.compile(r"[0-9a-fA-F]{32}")


def _short(value):
    text = repr(value)
    return text if len(text) <= 60 else text[:57] + "..."


def entry_of(app):
    """(entry, problem, store_only) for one catalog app: entry is {"version",
    "arch", "url", "sha256", "md5", "size"} if app is a usable AirKeys
    release, problem says why an app that names the airkeys-zero package is
    not (None for other apps). store_only is the version of an approved AIRK
    release of the package that AirKeys must not install but the Store app
    still could (it needs an http(s) URL): its URL is not one of the
    pins (e.g. the Store moved its files, or a new architecture), or its
    size or checksums are not what AirKeys accepts (e.g. a package over
    MAX_DEB). AirKeys only says so; nothing of it is downloaded. uuids are
    ignored: they differ between the two catalogs."""
    if not isinstance(app, dict):
        return None, None, None
    dl = app.get("download")
    if not isinstance(dl, dict) or dl.get("package") != PACKAGE:
        return None, None, None
    version = app.get("version")
    review = app.get("review")
    if app.get("share_code") != SHARE_CODE:
        return None, "share code %s" % _short(app.get("share_code")), None
    if not (isinstance(review, dict) and review.get("status") == "approved"):
        return None, None, None         # under review: not offered yet (normal)
    if dl.get("type") != "deb":
        return None, "download type %s" % _short(dl.get("type")), None
    if not valid_version(version):
        return None, "version %s" % _short(version), None
    sha256, md5, size, url = dl.get("sha256"), dl.get("md5"), dl.get("size"), dl.get("url")
    arch = pinned_arch(url, version)
    if not (isinstance(sha256, str) and _HEX64.fullmatch(sha256)):
        problem = "%s: no sha256" % version
    elif md5 is not None and not (isinstance(md5, str) and _HEX32.fullmatch(md5)):
        problem = "%s: bad md5" % version
    elif not (isinstance(size, int) and not isinstance(size, bool) and 0 < size <= MAX_DEB):
        problem = "%s: size %s" % (version, _short(size))
    elif arch is None:
        problem = "%s: URL %s is not a Store release URL" % (version, _short(url))
    else:
        return {"version": version, "arch": arch, "url": url, "sha256": sha256.lower(),
                "md5": md5.lower() if md5 else None, "size": size}, None, None
    # Approved and AirKeys' own, but not for root: the Store app may still
    # install it, if it has a web address to download it from at all.
    return None, problem, version if _web_url(url) else None


def _web_url(url):
    """Is url an http:// or https:// address with a host? (The Store app
    downloads a package's URL as it is, with curl.)"""
    if not isinstance(url, str):
        return False
    try:
        parts = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return False
    return parts.scheme.lower() in ("http", "https") and bool(parts.netloc)


def select_entry(apps):
    """(the newest usable AirKeys entry or None, [problems], the newest
    store_only version (see entry_of) or None). Entries of both
    architectures compete on their version alone."""
    best, problems, store_only = None, [], None
    for app in apps:
        entry, problem, unpinned = entry_of(app)
        if problem:
            problems.append(problem)
        if entry and (best is None or compare_versions(entry["version"], best["version"]) > 0):
            best = entry
        if unpinned and (store_only is None or compare_versions(unpinned, store_only) > 0):
            store_only = unpinned
    return best, problems, store_only


def find_release(urls, fetch=fetch_catalog):
    """Read the catalogs in order until one answers. Returns (status, entry,
    problems, store_only): status "ok" (a catalog was read; entry may be
    None: no usable AirKeys release in it), "offline" (none could be
    reached) or "error" (an answer that could not be used); store_only as in
    select_entry (only ever shown to the user: never installed)."""
    kinds = []
    for url in urls:
        try:
            apps = parse_catalog(fetch(url))
        except FetchError as e:
            kinds.append(e.kind)
            continue
        except (ValueError, UnicodeDecodeError, RecursionError):
            kinds.append("bad")
            continue
        entry, problems, store_only = select_entry(apps)
        return "ok", entry, problems, store_only
    return ("offline" if kinds and all(k == "offline" for k in kinds) else "error"), None, [], None
