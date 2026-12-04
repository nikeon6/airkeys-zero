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
5. Installs it. First it takes dpkg's frontend lock itself, as apt-get
   does (waiting up to LOCK_WAIT for another package manager, like
   apt-get's DPkg::Lock::Timeout; then BUSY), so that nothing can change
   the installed packages between its decision and the install. Holding
   it: when every Pre-Depends and Depends of the new package is already
   met by an installed package (dpkg-query; versions compared as dpkg
   does), nothing installed matches its Conflicts or Breaks, and no
   installed package's Breaks or Conflicts matches the new version (or
   names what it Provides), with "dpkg --install" alone (the fast path:
   apt-get would first read every package list, about 25 s on a
   CardputerZero, and then run its hooks), told the lock is already held
   (DPKG_FRONTEND_LOCKED, as apt-get tells it). Otherwise the lock is let
   go and apt-get installs, exactly as before (dpkg if apt-get is
   missing), which refuses downgrades. --no-remove: apt-get must never
   remove another package to make room for this one (a future release
   with a Conflicts or Breaks the user never saw); it fails instead, and
   the error screen points to the Store app. The versions are checked
   again right before either. Should dpkg still find its database locked
   (a tool that skips the frontend lock), it is tried again until
   LOCK_WAIT, deciding again before each try. If dpkg leaves the package
   not installed (a failing maintainer script...), that is an INSTALL
   failure as with apt-get; nothing runs "apt-get -f install" by itself
   (see docs/TROUBLESHOOTING.md).

The install must never be cut in half. Before it starts, the helper ignores
SIGHUP, SIGINT, SIGTERM and SIGQUIT (sudo relays these when the app's group or
its systemd unit is stopped) and SIGPIPE (the app may be gone: writing its
pipe then fails with EPIPE instead of killing the helper). apt-get (or dpkg)
runs in its own session with stdin from /dev/null and writes into a pipe the
helper always drains (dpkg's status lines into a second one): once the app's
end is gone the helper stops forwarding lines but keeps reading, waits for
the installer and still exits with a meaningful status. What this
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

Output lines, for the app: "PHASE<TAB>check|download|verify|preparing|install"
("preparing" from the last version check until the installer's first status
line: apt-get reading its package lists, a busy package system, dpkg reading
its database), "INSTALLER<TAB>dpkg|apt" (the path taken), "PROGRESS<TAB><0-100>"
(of the download, then of the install: from dpkg's --status-fd lines, or
apt-get's status lines scaled to 0-APT_SHARE, and 100 once the install is
done: those stop short of it),
"APT<TAB><the installer's output>" and at the end "RESULT<TAB>ok<TAB><version>"
(success) or "RESULT<TAB>fail<TAB><code>".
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
import errno
import os
import re
import signal
import stat
import subprocess
import sys
import threading
import time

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
DPKG_QUERY = store.DPKG_QUERY
FRONTEND_LOCK = "/var/lib/dpkg/lock-frontend"     # dpkg's and apt's (fcntl record lock)
ENV = {"PATH": store.SAFE_PATH, "LC_ALL": "C"}
INSTALL_ENV = dict(ENV, DEBIAN_FRONTEND="noninteractive")
SHIELDED = tuple(getattr(signal, name) for name in ("SIGHUP", "SIGINT", "SIGTERM", "SIGQUIT",
                                                    "SIGPIPE") if hasattr(signal, name))
LOCK_WAIT = 120         # s: apt-get (and dpkg) wait this long for another package manager
LOCK_RETRY = 2          # s between dpkg's tries while the package system is locked
LOCK_POLL = 1           # s between tries at dpkg's frontend lock
# apt-get's status lines fill only this much of the install's percentage:
# they stop at about 80 % for one package (100 % with triggers) and then
# apt-get runs its DPkg::Post-Invoke hooks, ~30 s on a CardputerZero, with
# nothing to show. The rest comes with the helper's own 100 once the new
# version is installed, so the app's bar still has room to creep meanwhile.
APT_SHARE = 60
DRAIN_GRACE = 5         # s: apt-get's output may end this long after it exited
DPKG_ARCH_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")     # "arm64", "armhf", "amd64"...
# The new package's fields that decide whether dpkg alone can install it.
RELATION_FIELDS = ("Pre-Depends", "Depends", "Conflicts", "Breaks", "Provides")
# Every installed package's own Breaks and Conflicts (on the new version).
REVERSE_FORMAT = "-f=${Package}\t${db:Status-Status}\t${Version}\t${Breaks}\t${Conflicts}\n"
# One relation: "name", "name:any", "name (>= 1.0)"... (no architecture
# lists or build profiles: those never reach a binary package's fields).
RELATION_RE = re.compile(r"([a-z0-9][a-z0-9+.-]*)(?::([a-z0-9][a-z0-9-]*))?"
                         r"(?:\s*\(\s*(<<|<=|>=|>>|=|<|>)\s*([^\s()]+)\s*\))?")
GONE = ("not-installed", "config-files")    # dpkg statuses of a package that is not there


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


def frontend_lock(path=FRONTEND_LOCK):
    """dpkg's frontend lock, taken the way dpkg and apt-get take it (an
    fcntl write lock on the whole file): an fd to keep open, or None while
    another package manager holds it. OSError if it cannot be tried at all
    (dpkg then takes it itself)."""
    if fcntl is None:
        raise OSError(errno.ENOSYS, "no fcntl here")
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o640)
    try:
        fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        os.close(fd)
        if e.errno in (errno.EACCES, errno.EAGAIN):
            return None
        raise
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
    """Did apt-get or dpkg stop because another package manager holds the
    lock? (dpkg 1.22: "dpkg frontend lock was locked by /usr/bin/python3.13
    process with pid 249", older: "... locked by another process".)"""
    low = text.lower()
    return ("could not get lock" in low or "unable to acquire the dpkg frontend lock" in low
            or "unable to lock" in low or "locked by another process" in low
            or "lock was locked by" in low or "lock is locked by" in low)


def parse_relations(text):
    """A Depends-style field -> [[(name, arch qualifier, operator, version),
    ...its alternatives], ...]. ValueError for anything this does not read
    (the install is then left to apt-get)."""
    groups = []
    if not text.strip():
        return groups
    for group in text.split(","):
        alternatives = []
        for alt in group.split("|"):
            m = RELATION_RE.fullmatch(alt.strip())
            if not m:
                raise ValueError("cannot read the relation %r" % alt.strip())
            name, arch, op, version = m.groups()
            if op and not store.debian_version(version):
                raise ValueError("cannot read the version in %r" % alt.strip())
            alternatives.append((name, arch, op, version))
        groups.append(alternatives)
    return groups


def version_matches(have, op, want):
    """Does the installed version have satisfy "(op want)"? (No op: any.)"""
    if op is None:
        return True
    c = store.compare_versions(have, want)
    return {"<<": c < 0, "<=": c <= 0, "<": c <= 0, "=": c == 0,
            ">=": c >= 0, ">": c >= 0, ">>": c > 0}[op]


def relation_text(alternatives):
    return " | ".join(name + (":" + arch if arch else "") + (" (%s %s)" % (op, v) if op else "")
                      for name, arch, op, v in alternatives)


def satisfied(alt, packages, native):
    """Is the dependency alt met by an installed package? packages: name ->
    [(architecture, status, version, Multi-Arch)] from dpkg-query. Strict on
    purpose: only fully installed packages of that name (a virtual package,
    a package of another architecture, ":any" on one that is not
    Multi-Arch: allowed all count as not met: apt-get then decides)."""
    name, arch, op, want = alt
    for pkg_arch, status, version, multiarch in packages.get(name, ()):
        if status != "installed" or not store.debian_version(version):
            continue
        if arch is None:
            ok = pkg_arch in ("all", native)
        elif arch == "any":
            ok = pkg_arch in ("all", native) and multiarch == "allowed"
        elif arch == "native":
            ok = pkg_arch == native
        else:
            ok = pkg_arch == arch
        if ok and version_matches(version, op, want):
            return True
    return False


def present(alt, packages):
    """Does an installed (or half-installed...) package match the Conflicts
    or Breaks relation alt? Broad on purpose: any architecture, and a
    version dpkg's rules cannot compare counts as a match."""
    name, _, op, want = alt
    for _, status, version, _ in packages.get(name, ()):
        if status in GONE:
            continue
        if not store.debian_version(version) or version_matches(version, op, want):
            return True
    return False


def blocked_by(listing, version, provides=()):
    """Why an installed package keeps this version of airkeys-zero from
    being installed by dpkg alone, or None. listing: dpkg-query -W
    REVERSE_FORMAT's lines (every package's status, version, Breaks and
    Conflicts). A package that is not there (GONE) never counts; any
    other one does if an alternative of its Breaks or Conflicts names
    airkeys-zero with a version this one matches, or names something it
    Provides (broad: any version). A field naming either that cannot be
    read counts too. Its own installed version is what is replaced."""
    names = {store.PACKAGE} | set(provides)
    for line in listing.splitlines():
        parts = line.split("\t")
        if len(parts) != 5 or parts[0] == store.PACKAGE or parts[1] in GONE:
            continue
        for field, text in (("Breaks", parts[3]), ("Conflicts", parts[4])):
            if not any(name in text for name in names):
                continue
            try:
                groups = parse_relations(text)
            except ValueError:
                return "%s %s cannot be read" % (parts[0], field)
            for group in groups:
                for alt in group:
                    if alt[0] in provides or (alt[0] == store.PACKAGE
                                              and version_matches(version, alt[2], alt[3])):
                        return "%s %s %s" % (parts[0], field, relation_text([alt]))
    return None


class DpkgStatus:
    """Percentages of the install from dpkg's --status-fd lines about the
    package. An upgrade goes: "processing: upgrade: airkeys-zero", the old
    version half-configured (its prerm), unpacked, half-installed (the new
    files go in), unpacked, "processing: configure: airkeys-zero",
    half-configured (the postinst: on a CardputerZero most of the time, with
    systemd's daemon-reload and the services' restarts), installed, then
    other packages' triggers. Never goes back."""

    UNPACK = {"half-configured": 10, "half-installed": 20}
    CONFIGURE = {"half-configured": 50, "installed": 95}

    def __init__(self, package=store.PACKAGE):
        self.package, self.pct = package, None
        self.unpacking = self.configuring = False

    def ours(self, name):
        return name.strip().split(":")[0] == self.package     # ("airkeys-zero:arm64")

    def feed(self, line):
        """The new percentage, or None (no news)."""
        kind, sep, rest = line.strip().partition(": ")
        pct = None
        if sep and kind == "processing":
            action, _, name = rest.partition(": ")
            if action == "trigproc":
                pct = 97
            elif self.ours(name) and action in ("install", "upgrade"):
                pct = 5
            elif self.ours(name) and action == "configure":
                self.configuring, pct = True, 45
        elif sep and kind == "status":
            name, _, state = rest.partition(": ")      # ("<file> : error : ..." is not ours)
            state = state.strip()
            if not self.ours(name) or " " in name.strip():
                return None
            if self.configuring:
                pct = self.CONFIGURE.get(state)
            elif state == "unpacked":
                pct = 40 if self.unpacking else 15
            else:
                self.unpacking = self.unpacking or state == "half-installed"
                pct = self.UNPACK.get(state)
        if pct is None or (self.pct is not None and pct <= self.pct):
            return None
        self.pct = pct
        return pct


def run_shielded(argv, out, popen=subprocess.Popen, signals=signal.signal, env=None,
                 on_line=None, grace=DRAIN_GRACE, status_pipe=None, on_status=None):
    """Run argv (the install) so that nothing outside can stop it half-way:
    the signals in SHIELDED are ignored from now on (by argv too, except
    those it handles or resets itself: see the module docstring), argv gets
    its own session and /dev/null as stdin, and its output is always
    drained. Lines go to on_line (which writes them to out, a Lines).

    status_pipe: (read fd, write fd) of a pipe argv writes status lines to
    (dpkg --status-fd <write fd>: never its stdout, which the maintainer
    scripts share and which dpkg then breaks for them). Only argv gets the
    write end; its lines go to on_status, drained the same way.

    Waits for argv to exit, not for the end of its output: a process it
    leaves behind (a maintainer script's daemon with the pipe still open)
    would otherwise keep us, and the lock, waiting for good. Once argv has
    exited its output gets grace seconds to end; after that the rest is
    still read, so the leftover never blocks on a full pipe, but no longer
    forwarded. Returns (exit status, last lines)."""
    for sig in SHIELDED:
        signals(sig, signal.SIG_IGN)
    extra = {}
    if status_pipe is not None:
        extra["pass_fds"] = (status_pipe[1],)
    try:
        proc = popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                     stderr=subprocess.STDOUT, env=env or INSTALL_ENV, start_new_session=True,
                     close_fds=True, **extra)
    except BaseException:
        if status_pipe is not None:
            os.close(status_pipe[0])
        raise
    finally:
        if status_pipe is not None:
            os.close(status_pipe[1])    # argv's copy is the only writer left
    tail = collections.deque(maxlen=60)
    lock = threading.Lock()
    forwarding = [True]

    def drain(stream, handler, keep):
        try:
            for raw in iter(stream.readline, b""):
                with lock:
                    if not forwarding[0]:
                        continue
                    line = raw.decode("utf-8", "replace").rstrip("\r\n")
                    if keep:
                        tail.append(line)
                    if handler:
                        handler(line)
        finally:
            stream.close()          # at the end of the output, whoever held it

    readers = [threading.Thread(target=drain, args=(proc.stdout, on_line, True), daemon=True)]
    if status_pipe is not None:
        readers.append(threading.Thread(
            target=drain, args=(os.fdopen(status_pipe[0], "rb"), on_status, False), daemon=True))
    for reader in readers:
        reader.start()
    rc = proc.wait()
    end = time.monotonic() + grace
    for reader in readers:
        reader.join(max(0.0, end - time.monotonic()))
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
                 signals=signal.signal, installed=None, clock=time.monotonic,
                 sleep=time.sleep, pipe=os.pipe, frontend=frontend_lock, release=os.close):
        self.out = out or Lines(1)
        self.err = err or Lines(2)
        self.geteuid, self.run, self.popen = geteuid, run, popen
        self.fetch, self.download, self.zone = fetch, download, zone
        self.workspace = workspace or RunDir()
        self.lock, self.exists, self.signals = lock, exists, signals
        self.installed = installed or (lambda: store.dpkg_installed(self.run))
        self.clock, self.sleep, self.pipe = clock, sleep, pipe
        self.frontend, self.release = frontend, release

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

        # From here until the installer's first status line: "preparing"
        # (apt-get reading its package lists, a busy package system...).
        self.out.write("PHASE\tpreparing")
        installed = self.newer_than_installed(version)      # again, right before
        installing = [False]

        def progress(pct):
            if not installing[0]:
                installing[0] = True
                self.out.write("PHASE\tinstall")
            self.out.write("PROGRESS\t%d" % pct)

        apt = self.exists(APT_GET)
        deadline = self.clock() + LOCK_WAIT
        held = self.hold_frontend(deadline)
        try:
            # (Decided while holding the lock: nothing changes under us.)
            why = self.dpkg_alone(path, version) if apt else None
            if why is None:
                self.say("installing with dpkg: %s" % ("every dependency is already installed"
                                                       if apt else "apt-get is missing"))
                self.out.write("INSTALLER\tdpkg")
                recheck = (lambda: self.dpkg_alone(path, version)) if apt else None
                rc, tail, why = self.install_dpkg(path, progress, deadline, held is not None,
                                                  recheck)
        finally:
            if held is not None:
                self.release(held)      # (apt-get takes it itself)
        if why is not None:
            self.say("installing with apt-get: %s" % why)
            self.out.write("INSTALLER\tapt")
            argv = [APT_GET, "install", "-y", "-q", "--no-install-recommends", "--no-remove",
                    "-o", "DPkg::Lock::Timeout=%d" % LOCK_WAIT,
                    "-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold",
                    "-o", "APT::Status-Fd=1", path]

            def on_line(line):
                pct = apt_progress(line)
                if pct is None:
                    self.out.write("APT\t" + line)
                else:
                    progress(pct * APT_SHARE // 100)

            rc, tail = run_shielded(argv, self.out, self.popen, self.signals, on_line=on_line)
        now = self.installed()
        if now == version:
            progress(100)
            return OK
        text = "\n".join(tail)
        for line in tail[-6:]:
            self.say("install: " + line)
        if is_lock_error(text):
            raise Failure(BUSY, "the package system is busy (exit %s)" % rc)
        raise Failure(INSTALL, "installing %s over %s failed (exit %s; now %s)"
                      % (version, installed, rc, now))

    def hold_frontend(self, deadline):
        """Take dpkg's frontend lock, waiting for another package manager
        until deadline (then BUSY). Its fd, or None if it cannot be tried
        at all (dpkg then takes it itself, as before)."""
        waited = False
        while True:
            try:
                fd = self.frontend()
            except OSError as e:
                self.say("dpkg's frontend lock: %s (dpkg takes it itself)" % e)
                return None
            if fd is not None:
                return fd
            if self.clock() >= deadline:
                raise Failure(BUSY, "the package system is busy: another package manager held "
                              "its lock for %d s" % LOCK_WAIT)
            if not waited:
                self.say("the package system is locked: waiting up to %d s" % LOCK_WAIT)
                waited = True
            self.sleep(LOCK_POLL)

    def install_dpkg(self, path, progress, deadline, locked=False, recheck=None):
        """dpkg --install the package, its progress from --status-fd (on a
        pipe of its own). locked: we hold the frontend lock (dpkg is told
        so). A package system dpkg still finds locked (its database: a tool
        that skips the frontend lock) is waited for like apt-get's
        DPkg::Lock::Timeout: dpkg is run again every LOCK_RETRY s until
        deadline, as long as it stopped at the lock without doing anything
        (no status line). Before each new try, recheck() (dpkg_alone) says
        whether dpkg alone still can: the other package manager may have
        changed what is installed. Returns (exit status, last lines, None),
        or (..., the reason) when apt-get must install it after all."""
        env = dict(INSTALL_ENV, DPKG_FRONTEND_LOCKED="1") if locked else INSTALL_ENV
        waited = False
        while True:
            status = DpkgStatus()
            seen = []

            def on_status(line):
                seen.append(line)
                pct = status.feed(line)
                if pct is not None:
                    progress(pct)

            r, w = self.pipe()
            argv = [DPKG, "--install", "--force-confdef", "--force-confold",
                    "--status-fd", str(w), path]
            rc, tail = run_shielded(argv, self.out, self.popen, self.signals, env=env,
                                    on_line=lambda line: self.out.write("APT\t" + line),
                                    status_pipe=(r, w), on_status=on_status)
            if rc == 0 or seen or not is_lock_error("\n".join(tail)) or self.clock() >= deadline:
                return rc, tail, None
            if not waited:
                self.say("the package system is locked: waiting up to %d s" % LOCK_WAIT)
                waited = True
            self.sleep(LOCK_RETRY)
            why = recheck() if recheck is not None else None
            if why is not None:
                self.say("what is installed changed while waiting")
                return rc, tail, why

    def dpkg_alone(self, path, version):
        """None if dpkg --install alone can install the package at path
        (this version): every Pre-Depends and Depends is met by an
        installed package (see satisfied()), nothing installed matches its
        Conflicts or Breaks, and no installed package's own Breaks or
        Conflicts matches it (see blocked_by()). dpkg would refuse those,
        or unpack it and leave it unconfigured; apt-get would try to make
        room, which --no-remove turns into a clean refusal. Otherwise why
        not: apt-get installs it then, as before 0.2.2. Anything that
        cannot be read or asked is such a reason, never a failure."""
        try:
            r = self.run([DPKG_DEB, "-f", path] + list(RELATION_FIELDS),
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, env=ENV, timeout=60)
        except (OSError, subprocess.SubprocessError) as e:
            return "dpkg-deb: %s" % e
        if r.returncode != 0:
            return "dpkg-deb -f exit %s" % r.returncode
        fields, key = {}, None
        for line in r.stdout.decode("utf-8", "replace").splitlines():
            if line[:1] in (" ", "\t") and key:
                fields[key] += " " + line.strip()       # a folded field
            else:
                key, sep, value = line.partition(":")
                key = key.strip() if sep else None
                if key:
                    fields[key] = value.strip()
        try:
            relations = {k: parse_relations(fields.get(k, "")) for k in RELATION_FIELDS}
        except ValueError as e:
            return str(e)
        names = sorted({alt[0] for field in RELATION_FIELDS if field != "Provides"
                        for group in relations[field] for alt in group})
        try:
            r = self.run([DPKG, "--print-architecture"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=ENV, timeout=30)
            native = r.stdout.decode("utf-8", "replace").strip() if r.returncode == 0 else ""
            r = None
            if names:
                r = self.run([DPKG_QUERY, "-W", "-f=${Package}\t${Architecture}\t"
                              "${db:Status-Status}\t${Version}\t${Multi-Arch}\n"] + names,
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, env=ENV, timeout=60)
            every = self.run([DPKG_QUERY, "-W", REVERSE_FORMAT], stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=ENV,
                             timeout=60)
        except (OSError, subprocess.SubprocessError) as e:
            return "dpkg: %s" % e
        if not DPKG_ARCH_RE.fullmatch(native):
            return "dpkg --print-architecture gave no architecture"
        if r is not None and r.returncode not in (0, 1):    # 1: some are not known to dpkg at all
            return "dpkg-query exit %s" % r.returncode
        if every.returncode != 0:
            return "dpkg-query -W exit %s" % every.returncode
        packages = {}
        for line in (r.stdout.decode("utf-8", "replace").splitlines() if r is not None else ()):
            parts = line.split("\t")
            if len(parts) == 5:
                packages.setdefault(parts[0], []).append(tuple(parts[1:]))
        for field in ("Pre-Depends", "Depends"):
            for group in relations[field]:
                if not any(satisfied(alt, packages, native) for alt in group):
                    return "%s %s is not met" % (field, relation_text(group))
        for field in ("Conflicts", "Breaks"):
            for group in relations[field]:
                if len(group) != 1:
                    return "%s with alternatives" % field
                if group[0][0] != store.PACKAGE and present(group[0], packages):
                    return "%s %s is installed" % (field, relation_text(group))
        provides = {alt[0] for group in relations["Provides"] for alt in group}
        return blocked_by(every.stdout.decode("utf-8", "replace"), version, provides)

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
