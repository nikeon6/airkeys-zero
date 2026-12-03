"""Root side of AirKeys Zero's "Update now": /usr/bin/airkeys-zero-update.

The app runs it through sudo after the user chose Update now (and typed their
password, if sudo asks for one):

    sudo /usr/bin/airkeys-zero-update install <version>

It trusts nothing the user (or a program running as the user) can write: no
file in the user's home, no environment variable (the launcher clears the
environment), no argument but the version. It does all the work itself:

1. Once its argument and root are checked, prints "AIRKEYS_ROOT<TAB>started"
   before anything else: the app then knows sudo let it run (until then the
   app may still cancel, or give up on a stuck sudo).
2. One run at a time: a lock in /run, root's own directory (O_NOFOLLOW).
3. Requires the version to be newer than the installed one (dpkg
   --compare-versions), then fetches the Store's catalog itself over HTTPS
   (airkeys/store.py: the same constants and checks as the app) and requires
   that it offers exactly this version, at one of the Store's own release
   URLs. That URL says the package's architecture: "all", or "arm64", which
   is only accepted where "dpkg --print-architecture" says arm64 (if dpkg
   cannot say, nothing is installed). The download, verification and
   install follow only then.
4. Downloads the package over HTTPS into /run/airkeys-zero-update/ (created
   0700 by root; files opened with O_EXCL|O_NOFOLLOW), and checks its size,
   sha256 and md5 against the catalog, then its Package/Version/Architecture
   fields (dpkg-deb -f; the Architecture must be the one in its URL). If the
   download itself fails (no answer, an HTTP error, a wrong size: not a
   checksum), the catalogs after the one that answered are read too, and the
   same release (same version, architecture, size and sha256) is downloaded
   from its pinned URL there: e.g. GitHub unreachable from a device whose
   timezone does not say it is in China.
5. Installs it with apt-get (dpkg if apt-get is missing), which refuses
   downgrades; the versions are checked again right before. --no-remove:
   apt-get must never remove another package to make room for this one (a
   future release with a Conflicts or Breaks the user never saw); it fails
   instead, and the error screen points to the Store app.

The install must never be cut in half. Before it starts, the helper ignores
SIGHUP, SIGINT, SIGTERM and SIGQUIT (sudo relays these when the app's group or
its systemd unit is stopped) and SIGPIPE (the app may be gone: writing its
pipe then fails with EPIPE instead of killing the helper). apt-get runs in its
own session with stdin from /dev/null and writes into a pipe the helper always
drains: once the app's end is gone the helper stops forwarding lines but keeps
reading, waits for apt-get and still exits with a meaningful status. What this
covers is closing AirKeys, sudo, or the launcher and its process group: sudo
and the helper are the ones that get those signals, and apt-get, in its own
session, gets none of them. It does not make apt-get, dpkg or a maintainer
script immune to a signal sent to them directly: they inherit SIGHUP and
SIGTERM ignored, but apt-get handles SIGINT itself and dpkg resets SIGINT and
SIGQUIT for maintainer scripts, as every Debian install does. Nor does it stop
systemd's final SIGKILL to a whole unit (sudo starts no cgroup of its own: the
install stays in the launcher's), should that unit be stopped and the install
outlast its stop timeout (90 s by default). (Ignored signals
survive exec; SIGPIPE is reset for apt-get by subprocess, but its pipe never
loses its reader.) The helper waits for apt-get itself, not for the end of
its output: a process a maintainer script leaves behind with the pipe open
cannot keep it (and the lock) waiting. Before the install nothing has changed
yet, so until then a signal may stop the helper: the next run clears what a
stopped one left in /run.

Output lines, for the app: "PHASE<TAB>check|download|verify|install",
"PROGRESS<TAB><0-100>" (100 once the install is done: apt's own status
lines stop short of it), "APT<TAB><apt-get's output>" and at the end
"RESULT<TAB>ok<TAB><version>" (success) or "RESULT<TAB>fail<TAB><code>".
Messages for people go to stderr as "airkeys-zero-update: ...".

Exit status:
  0  installed
  1  failed (an unexpected error, or dpkg could not say this system's
     architecture)
  2  usage, or not run as root
  3  busy: another update is running, or the package system is locked
  4  nothing to do: the catalog does not offer that version (any more), it is
     not newer than the installed one, or airkeys-zero is not installed
  5  verification failed: the downloaded file's sha256 or md5, or the
     package's fields, differ from what the catalog and its URL say, or an
     arm64 release on a system that is not arm64
  6  download failed (the catalog or the package: no answer, an HTTP error,
     cut short, or another size than the catalog's)
  7  the installation failed
"""

import collections
import os
import re
import signal
import stat
import subprocess
import sys
import threading

try:
    import fcntl
except ImportError:         # not on Linux: only the unit tests import this there
    fcntl = None

from . import store

OK, FAILED, USAGE, BUSY, NOTHING, VERIFY, DOWNLOAD, INSTALL = range(8)
CODE_NAMES = {OK: "ok", FAILED: "failed", USAGE: "usage", BUSY: "busy", NOTHING: "nothing",
              VERIFY: "verify", DOWNLOAD: "download", INSTALL: "install"}

MARKER = "AIRKEYS_ROOT\tstarted"
RUN_DIR = "/run/airkeys-zero-update"
LOCK = "/run/airkeys-zero-update.lock"
APT_GET = "/usr/bin/apt-get"
DPKG = "/usr/bin/dpkg"
DPKG_DEB = "/usr/bin/dpkg-deb"
ENV = {"PATH": store.SAFE_PATH, "LC_ALL": "C"}
INSTALL_ENV = dict(ENV, DEBIAN_FRONTEND="noninteractive")
SHIELDED = tuple(getattr(signal, name) for name in ("SIGHUP", "SIGINT", "SIGTERM", "SIGQUIT",
                                                    "SIGPIPE") if hasattr(signal, name))
LOCK_WAIT = 120         # s: apt-get waits this long for another package manager
DRAIN_GRACE = 5         # s: apt-get's output may end this long after it exited
DPKG_ARCH_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")     # "arm64", "armhf", "amd64"...


class Lines:
    """Writes whole lines to a file descriptor and never fails: once the
    reader is gone (EPIPE, EIO...) it stops writing for good."""

    def __init__(self, fd):
        self.fd, self.open = fd, True

    def write(self, text):
        if not self.open:
            return
        data = (text.replace("\n", " ") + "\n").encode("utf-8", "replace")
        try:
            while data:
                data = data[os.write(self.fd, data):]
        except OSError:
            self.open = False


class Failure(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


# ------------------------------------------------------------ root-only files
def take_lock(path=LOCK, uid=0):
    """The singleton lock (an fd to keep open), or None if another run holds
    it. In /run itself, which only root can write, never /tmp or /run/lock.
    (uid: the owner it must have; only the tests pass another one.)"""
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_uid != uid:
        os.close(fd)
        raise Failure(FAILED, "%s is not root's file" % path)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


def _safe_dir(st, uid):
    return (stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode) and st.st_uid == uid
            and not st.st_mode & 0o022)


class RunDir:
    """/run/airkeys-zero-update: root's own 0700 directory for the download.
    Refused if it is anything else (a symlink, another owner, other modes).
    Files are created inside it through a directory fd, O_EXCL|O_NOFOLLOW."""

    def __init__(self, path=RUN_DIR, uid=0):
        self.path, self.uid, self.fd = path, uid, None

    def prepare(self):
        parent = os.lstat(os.path.dirname(self.path))
        if not _safe_dir(parent, self.uid):
            raise Failure(FAILED, "%s is not a safe directory" % os.path.dirname(self.path))
        try:
            os.mkdir(self.path, 0o700)
        except FileExistsError:
            pass
        st = os.lstat(self.path)
        if not _safe_dir(st, self.uid) or stat.S_IMODE(st.st_mode) != 0o700:
            raise Failure(FAILED, "%s exists and is not root's 0700 directory" % self.path)
        fd = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        again = os.fstat(fd)
        if (again.st_dev, again.st_ino) != (st.st_dev, st.st_ino):
            os.close(fd)
            raise Failure(FAILED, "%s changed while it was opened" % self.path)
        self.fd = fd
        self.clear()        # left by a run that was killed (we hold the lock)

    def create(self, name):
        """(a new file open for writing, its path)."""
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600, dir_fd=self.fd)
        return os.fdopen(fd, "wb"), os.path.join(self.path, name)

    def clear(self):
        for name in os.listdir(self.fd):
            try:
                os.unlink(name, dir_fd=self.fd)
            except OSError:
                pass

    def cleanup(self):
        if self.fd is None:
            return
        self.clear()
        os.close(self.fd)
        self.fd = None
        try:
            os.rmdir(self.path)
        except OSError:
            pass


# ------------------------------------------------------------------ the steps
def apt_progress(line):
    """Percentage from apt-get's machine-readable status line
    ("pmstatus:<package>:<percent>:<text>"), or None."""
    if not line.startswith("pmstatus:"):
        return None
    parts = line.split(":", 3)
    try:
        return max(0, min(100, int(float(parts[2]))))
    except (IndexError, ValueError):
        return None


def is_lock_error(text):
    low = text.lower()
    return ("could not get lock" in low or "unable to acquire the dpkg frontend lock" in low
            or "unable to lock" in low or "locked by another process" in low)


def run_shielded(argv, out, popen=subprocess.Popen, signals=signal.signal, env=None,
                 on_line=None, grace=DRAIN_GRACE):
    """Run argv (the install) so that nothing outside can stop it half-way:
    the signals in SHIELDED are ignored from now on (by argv too, except
    those it handles or resets itself: see the module docstring), argv gets
    its own session and /dev/null as stdin, and its output is always
    drained. Lines go to on_line (which writes them to out, a Lines).

    Waits for argv to exit, not for the end of its output: a process it
    leaves behind (a maintainer script's daemon with the pipe still open)
    would otherwise keep us, and the lock, waiting for good. Once argv has
    exited its output gets grace seconds to end; after that the rest is
    still read, so the leftover never blocks on a full pipe, but no longer
    forwarded. Returns (exit status, last lines)."""
    for sig in SHIELDED:
        signals(sig, signal.SIG_IGN)
    proc = popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                 stderr=subprocess.STDOUT, env=env or INSTALL_ENV, start_new_session=True,
                 close_fds=True)
    tail = collections.deque(maxlen=60)
    lock = threading.Lock()
    forwarding = [True]

    def drain():
        try:
            for raw in iter(proc.stdout.readline, b""):
                with lock:
                    if not forwarding[0]:
                        continue
                    line = raw.decode("utf-8", "replace").rstrip("\r\n")
                    tail.append(line)
                    if on_line:
                        on_line(line)
        finally:
            proc.stdout.close()     # at the end of the output, whoever held it

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    rc = proc.wait()
    reader.join(grace)
    with lock:
        forwarding[0] = False
        lines = list(tail)
    return rc, lines


class Helper:
    """One "install <version>" run. Every outside effect is a parameter, so
    the tests can run it without root, network or dpkg."""

    def __init__(self, out=None, err=None, geteuid=getattr(os, "geteuid", lambda: -1),
                 run=subprocess.run, popen=subprocess.Popen, fetch=store.fetch_catalog,
                 download=store.download, zone=store.system_timezone,
                 workspace=None, lock=take_lock, exists=os.path.exists,
                 signals=signal.signal, installed=None):
        self.out = out or Lines(1)
        self.err = err or Lines(2)
        self.geteuid, self.run, self.popen = geteuid, run, popen
        self.fetch, self.download, self.zone = fetch, download, zone
        self.workspace = workspace or RunDir()
        self.lock, self.exists, self.signals = lock, exists, signals
        self.installed = installed or (lambda: store.dpkg_installed(self.run))

    def say(self, message):
        self.err.write("airkeys-zero-update: " + message)

    def main(self, argv):
        # Explicitly, not by CPython's default: once the app is gone, writing
        # to its pipe must fail with EPIPE (Lines stops), never kill us.
        if hasattr(signal, "SIGPIPE"):
            self.signals(signal.SIGPIPE, signal.SIG_IGN)
        if len(argv) != 2 or argv[0] != "install" or not store.valid_version(argv[1]):
            self.say("usage: airkeys-zero-update install <version> (run by AirKeys Zero)")
            return USAGE
        if self.geteuid() != 0:
            self.say("must run as root (AirKeys runs it through sudo)")
            return USAGE
        self.out.write(MARKER)
        self.version = version = argv[1]
        try:
            lock = self.lock()
        except (OSError, Failure) as e:
            self.say("lock: %s" % e)
            return self.finish(FAILED)
        if lock is None:
            self.say("another update is running")
            return self.finish(BUSY)
        try:
            return self.finish(self.update(version))
        except Failure as e:
            self.say(str(e))
            return self.finish(e.code)
        except Exception as e:      # never a traceback with half the work done
            self.say("unexpected error: %s: %s" % (type(e).__name__, e))
            return self.finish(FAILED)
        finally:
            try:
                self.workspace.cleanup()
            except OSError:
                pass
            if isinstance(lock, int):
                os.close(lock)

    def finish(self, code):
        if code == OK:
            self.out.write("RESULT\tok\t%s" % self.version)
        else:
            self.out.write("RESULT\tfail\t%s" % CODE_NAMES.get(code, "failed"))
        return code

    def newer_than_installed(self, version):
        installed = self.installed()
        if installed is None:
            raise Failure(NOTHING, "airkeys-zero is not installed (dpkg)")
        try:
            r = self.run([DPKG, "--compare-versions", version, "gt", installed],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, env=ENV, timeout=30)
        except (OSError, subprocess.SubprocessError) as e:
            raise Failure(FAILED, "dpkg --compare-versions: %s" % e)
        if r.returncode != 0 or store.compare_versions(version, installed) <= 0:
            raise Failure(NOTHING, "%s is not newer than the installed %s" % (version, installed))
        return installed

    def update(self, version):
        self.out.write("PHASE\tcheck")
        self.newer_than_installed(version)
        urls = store.catalog_urls(self.zone())
        status, entry, _, answered = self.find(urls)
        if status != "ok":
            raise Failure(DOWNLOAD, "could not read the Store's catalog (%s)" % status)
        if entry is None or entry["version"] != version:
            raise Failure(NOTHING, "the Store does not offer AirKeys %s" % version)
        self.check_system(entry)

        self.out.write("PHASE\tdownload")
        self.workspace.prepare()
        name = "airkeys-zero_%s_%s.deb" % (version, entry["arch"])
        try:
            path, sha256, md5 = self.fetch_package(entry, name)
        except store.FetchError as e:
            other = self.same_release_after(urls, answered, entry)
            if other is None:
                raise Failure(DOWNLOAD, "download: %s" % e)
            self.say("download: %s; trying the same release at %s" % (e, other["url"]))
            self.workspace.clear()
            try:
                path, sha256, md5 = self.fetch_package(other, name)
            except store.FetchError as e:
                raise Failure(DOWNLOAD, "download: %s" % e)
            entry = other

        self.out.write("PHASE\tverify")
        if sha256 != entry["sha256"] or (entry["md5"] and md5 != entry["md5"]):
            raise Failure(VERIFY, "the package's checksum does not match the catalog")
        self.check_fields(path, version, entry["arch"])

        self.out.write("PHASE\tinstall")
        self.out.write("PROGRESS\t0")
        installed = self.newer_than_installed(version)      # again, right before
        if self.exists(APT_GET):
            argv = [APT_GET, "install", "-y", "-q", "--no-install-recommends", "--no-remove",
                    "-o", "DPkg::Lock::Timeout=%d" % LOCK_WAIT,
                    "-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold",
                    "-o", "APT::Status-Fd=1", path]
        else:
            argv = [DPKG, "--install", "--force-confdef", "--force-confold", path]

        def on_line(line):
            pct = apt_progress(line)
            self.out.write("PROGRESS\t%d" % pct if pct is not None else "APT\t" + line)

        rc, tail = run_shielded(argv, self.out, self.popen, self.signals, on_line=on_line)
        now = self.installed()
        if now == version:
            self.out.write("PROGRESS\t100")
            return OK
        text = "\n".join(tail)
        for line in tail[-6:]:
            self.say("install: " + line)
        if is_lock_error(text):
            raise Failure(BUSY, "the package system is busy (exit %s)" % rc)
        raise Failure(INSTALL, "installing %s over %s failed (exit %s; now %s)"
                      % (version, installed, rc, now))

    def find(self, urls):
        """store.find_release over urls: (status, entry, problems, the URL
        of the catalog that answered)."""
        answered = []

        def fetch(url):
            data = self.fetch(url)
            answered.append(url)        # (the last one read is the one that answered)
            return data
        # (A release only the Store app may install is never ours to install.)
        status, entry, problems, _ = store.find_release(urls, fetch)
        for problem in problems:
            self.say("catalog entry ignored: " + problem)
        return status, entry, problems, answered[-1] if answered else None

    def same_release_after(self, urls, answered, entry):
        """The same release (version, architecture, size and sha256) at its
        pinned URL in a catalog after the one that answered, or None. Only
        for a download that failed: everything is checked again as for the
        first one."""
        later = urls[urls.index(answered) + 1:] if answered in urls else []
        if not later:
            return None
        status, other, _, _ = self.find(later)
        if (status == "ok" and other and other["url"] != entry["url"]
                and all(other[k] == entry[k] for k in ("version", "arch", "size", "sha256"))):
            return other
        return None

    def check_system(self, entry):
        """An arm64 release only where dpkg itself is arm64 (an "all" one
        anywhere). dpkg not answering is a failure worth another try, never
        a verdict on the release (VERIFY makes the app never offer it
        again)."""
        if entry["arch"] == "all":
            return
        try:
            r = self.run([DPKG, "--print-architecture"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=ENV, timeout=30)
        except (OSError, subprocess.SubprocessError) as e:
            raise Failure(FAILED, "dpkg --print-architecture: %s" % e)
        system = r.stdout.decode("utf-8", "replace").strip() if r.returncode == 0 else ""
        if not DPKG_ARCH_RE.fullmatch(system):
            raise Failure(FAILED, "dpkg --print-architecture gave no architecture (exit %s)"
                          % r.returncode)
        if system != entry["arch"]:
            raise Failure(VERIFY, "AirKeys %s is for %s, this system is %s"
                          % (entry["version"], entry["arch"], system))

    def fetch_package(self, entry, name):
        """Download entry's package into the work directory as name.
        Returns (path, sha256, md5). A download that fails, is cut short or
        has another size raises store.FetchError (another copy may do)."""
        f, path = self.workspace.create(name)
        try:
            with f:
                count, sha256, md5 = self.download(
                    entry["url"], f, entry["size"],
                    progress=lambda pct: self.out.write("PROGRESS\t%d" % pct))
        except store.TooBig as e:       # a size no catalog entry may have
            raise Failure(VERIFY, "download: %s" % e)
        if count != entry["size"]:
            raise store.FetchError("bad", "download cut short (%d of %d bytes)"
                                   % (count, entry["size"]))
        return path, sha256, md5

    def check_fields(self, path, version, arch):
        """The package is airkeys-zero, this version, and the architecture
        its pinned URL names."""
        try:
            r = self.run([DPKG_DEB, "-f", path, "Package", "Version", "Architecture"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, env=ENV, timeout=60)
        except (OSError, subprocess.SubprocessError) as e:
            raise Failure(FAILED, "dpkg-deb: %s" % e)
        fields = {}
        for line in r.stdout.decode("utf-8", "replace").splitlines():
            key, sep, value = line.partition(":")
            if sep:
                fields[key.strip()] = value.strip()
        want = {"Package": store.PACKAGE, "Version": version, "Architecture": arch}
        if r.returncode != 0 or fields != want:
            raise Failure(VERIFY, "the package's fields are not %s" % want)


def main(argv=None):
    # Whatever reaches the password pipe (sudo -S) stays out of every child.
    try:
        null = os.open(os.devnull, os.O_RDONLY)
        os.dup2(null, 0)
        os.close(null)
    except OSError:
        pass
    os.umask(0o077)
    return Helper().main(sys.argv[1:] if argv is None else argv)
