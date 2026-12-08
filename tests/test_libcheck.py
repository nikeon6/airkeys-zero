"""The check every speech library passes before it is loaded (libcheck): an
absolute path to a regular file that only root or the user can change. In a
user namespace without root (Gh0st OS's sandbox), where every other owner shows
as the overflow uid, only the package's own folder counts, and nothing on the
way to it may be anybody else's. The files there are pretend ones (it runs on
Windows too); the last class runs the check in a real bubblewrap, if there is
one."""

import ast
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys import libcheck  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
USER, NOBODY = 1000, 65534
LIB = "/usr/lib/airkeys-zero/moonshine/libmoonshine.so"
SANDBOX = "      1000       1000          1\n"            # bubblewrap's, as Gh0st OS starts it
NO_NAMESPACE = "         0          0 4294967295\n"
ROOTLESS = "         0       1000          1\n         1     100000      65536\n"


class Error(Exception):
    pass


class CheckTest(unittest.TestCase):
    """files: {path: (uid, mode)} as this process sees them; a folder that is
    not there is root's 0755. writable: what access() says yes to. links:
    {path: what it leads to}."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.files = {LIB: (NOBODY, 0o644)}
        self.writable, self.links = (), {}
        self.system(SANDBOX)

    def system(self, uid_map, overflow="65534\n", euid=USER):
        """What /proc says (None: it cannot be read), and who we are."""
        self.euid = euid
        self.proc = []
        for name, text in (("uid_map", uid_map), ("overflowuid", overflow)):
            path = os.path.join(self.dir, name)
            if text is None:
                if os.path.exists(path):
                    os.remove(path)
            else:
                with open(path, "w") as f:
                    f.write(text)
            self.proc.append(path)

    def stat(self, path):
        if path in self.files:
            uid, mode = self.files[path]
            mode |= 0 if stat.S_IFMT(mode) else stat.S_IFREG
        else:
            uid, mode = NOBODY, stat.S_IFDIR | 0o755
        return os.stat_result((mode, 0, 0, 1, uid, uid, 0, 0, 0, 0))

    def check(self, path=LIB):
        """None, or why it is refused."""
        with mock.patch.multiple(libcheck, UID_MAP=self.proc[0], OVERFLOW_UID=self.proc[1]), \
                mock.patch.multiple(libcheck.os, stat=self.stat, lstat=self.stat,
                                    access=lambda p, mode: p in self.writable), \
                mock.patch.object(libcheck.os, "geteuid", lambda: self.euid, create=True), \
                mock.patch.object(libcheck.os.path, "realpath", lambda p: self.links.get(p, p)):
            try:
                libcheck.check_library(path, "the library", Error)
            except Error as e:
                return str(e)

    def test_the_packages_library_in_the_sandbox(self):
        self.assertIsNone(self.check())
        self.files["/usr/lib/airkeys-zero/libvosk.so"] = (NOBODY, 0o644)
        self.assertIsNone(self.check("/usr/lib/airkeys-zero/libvosk.so"))

    def test_another_users_library_in_the_sandbox(self):
        # It shows as the same uid as root's: only the folder tells.
        for path in ("/home/otro/libmoonshine.so", "/usr/local/lib/libmoonshine.so",
                     "/usr/lib/airkeys-zero-2/libmoonshine.so"):
            self.files[path] = (NOBODY, 0o644)
            self.assertEqual(self.check(path), "the library is not in /usr/lib/airkeys-zero, and its "
                                               "owner cannot be read in this sandbox")

    def test_a_link_out_of_the_packages_folder(self):
        self.links[LIB] = "/home/otro/libmoonshine.so"
        self.assertIn("is not in /usr/lib/airkeys-zero", self.check())
        # The same through "..", which realpath() takes out.
        away = "/usr/lib/airkeys-zero/../../../home/otro/libmoonshine.so"
        self.links[away] = "/home/otro/libmoonshine.so"
        self.files[away] = (NOBODY, 0o644)
        self.assertIn("is not in /usr/lib/airkeys-zero", self.check(away))

    def test_a_folder_on_the_way_this_user_can_write(self):
        for path in (LIB, "/usr/lib/airkeys-zero/moonshine", "/usr/lib/airkeys-zero", "/usr/lib",
                     "/usr", "/"):
            self.writable = (path,)
            self.assertEqual(self.check(), "the library can be changed by others than root: see " + path)

    def test_a_folder_on_the_way_others_can_write(self):
        # (access() says no: e.g. a read-only mount of it.)
        for path in ("/usr/lib/airkeys-zero/moonshine", "/usr/lib/airkeys-zero", "/usr/lib", "/usr", "/"):
            for mode in (0o1777, 0o777, 0o775, 0o2775):
                self.files = {LIB: (NOBODY, 0o644), path: (NOBODY, stat.S_IFDIR | mode)}
                self.assertIn("see " + path, self.check() or "", "%o" % mode)

    def test_a_folder_on_the_way_is_this_users(self):
        # Not writable now, but its owner can change that.
        self.files["/usr/lib/airkeys-zero"] = (USER, stat.S_IFDIR | 0o555)
        self.assertIn("see /usr/lib/airkeys-zero", self.check() or "")

    def test_shared_files_are_refused_everywhere(self):
        for uid_map in (SANDBOX, NO_NAMESPACE, None):
            self.system(uid_map)
            for uid in (0, USER, NOBODY):
                for mode in (0o664, 0o646, 0o666):
                    self.files[LIB] = (uid, mode)
                    self.assertEqual(self.check(), "the library is writable by other users")

    def test_the_users_own_library(self):
        for uid_map in (SANDBOX, NO_NAMESPACE, None):
            self.system(uid_map)
            self.files["/home/user/lib.so"] = (USER, 0o644)
            self.writable = ("/home/user/lib.so", "/home/user")
            self.assertIsNone(self.check("/home/user/lib.so"))

    def test_where_root_shows_as_root_nothing_else_is_trusted(self):
        # (None, "x" and "": not known, so as without a namespace.)
        for uid_map in (NO_NAMESPACE, ROOTLESS, None, "x\n", "\n"):
            self.system(uid_map)
            for uid, want in ((0, None), (USER, None), (1001, "the library belongs to another user"),
                              (NOBODY, "the library belongs to another user")):
                self.files[LIB] = (uid, 0o644)
                self.assertEqual(self.check(), want, (uid_map, uid))

    def test_the_kernels_own_overflow_uid(self):
        self.system(SANDBOX, overflow="65533\n")
        self.assertEqual(self.check(), "the library belongs to another user")      # 65534 is somebody
        for overflow in (None, "x"):
            self.system(SANDBOX, overflow=overflow)
            self.assertIsNone(self.check())                                        # 65534

    def test_a_user_the_namespace_does_not_have(self):
        # Every file seems our own then: that proves nothing.
        self.files["/home/otro/lib.so"] = (NOBODY, 0o644)
        for uid_map in ("", SANDBOX):
            self.system(uid_map, euid=NOBODY)
            self.assertIn("is not in /usr/lib/airkeys-zero", self.check("/home/otro/lib.so") or "")
            self.assertIsNone(self.check())

    def test_not_absolute_missing_or_not_a_file(self):
        self.assertEqual(self.check("libvosk.so"), "the library: the path must be absolute")
        self.assertEqual(self.check("/usr/lib/airkeys-zero"), "the library is not a regular file")
        with self.assertRaises(Error) as cm:
            libcheck.check_library(os.path.join(self.dir, "nothing.so"), "the library", Error)
        self.assertTrue(str(cm.exception).startswith("cannot use the library: "))


class ModuleTest(unittest.TestCase):
    def test_standard_library_only(self):
        with open(libcheck.__file__, encoding="utf-8") as f:
            imports = [n for n in ast.walk(ast.parse(f.read())) if isinstance(n, (ast.Import, ast.ImportFrom))]
        self.assertEqual([a.name for n in imports for a in n.names], ["os", "stat"])

    def test_the_folder_the_package_installs_them_in(self):
        from airkeys import voice_worker
        for lib in voice_worker.LIBS.values():
            self.assertTrue(lib.startswith(libcheck.HOME + "/"), lib)


# The options Gh0st OS 0.6.0 gives bubblewrap that the check can notice.
BWRAP = ["bwrap", "--unshare-user", "--unshare-pid", "--unshare-ipc", "--disable-userns",
         "--dev-bind", "/", "/", "--proc", "/proc", "--"]


def bwrap_works():
    if not sys.platform.startswith("linux") or not shutil.which("bwrap"):
        return False
    try:
        return subprocess.run(BWRAP + ["true"], capture_output=True, timeout=30,
                              **as_user()).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def as_user():
    """For subprocess: an ordinary user (root itself would be in the namespace)."""
    return {"user": USER, "group": USER, "extra_groups": []} if os.geteuid() == 0 else {}


@unittest.skipUnless(bwrap_works(), "needs bubblewrap and user namespaces")
class BubblewrapTest(unittest.TestCase):
    """The real thing, on files that are really root's: the interpreter's."""

    CODE = """
import sys
from airkeys import libcheck
libcheck.HOME = sys.argv[1]
print(open("/proc/self/uid_map").read().split()[0])
try:
    libcheck.check_library(sys.argv[2], "it", ValueError)
    print("ok")
except ValueError as e:
    print(e)
"""

    def setUp(self):
        self.python = os.path.realpath("/usr/bin/python3")
        if os.stat(self.python).st_uid != 0:
            self.skipTest("no root-owned interpreter")
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        os.chmod(self.dir, 0o755)
        # A copy: the user may not be allowed into the tree.
        os.mkdir(self.dir + "/airkeys")
        for name in ("__init__.py", "libcheck.py"):
            shutil.copy(os.path.join(ROOT, "airkeys", name), self.dir + "/airkeys")

    def check(self, home, path, box):
        r = subprocess.run((BWRAP if box else []) + [self.python, "-B", "-c", self.CODE, home, path],
                           cwd=self.dir, capture_output=True, text=True, timeout=60, **as_user())
        self.assertEqual(r.returncode, 0, r.stderr)
        first_id, answer = r.stdout.splitlines()
        self.assertEqual(first_id, str(os.geteuid() or USER) if box else "0")
        return answer

    def test_roots_file(self):
        for box in (False, True):
            self.assertEqual(self.check(os.path.dirname(self.python), self.python, box), "ok")
        self.assertIn("is not in /usr/lib/airkeys-zero",
                      self.check("/usr/lib/airkeys-zero", self.python, True))

    @unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() == 0, "makes other users' files")
    def test_other_peoples_files(self):
        # In /tmp: its folder is as root's as /usr/bin, but anybody may write above it.
        lib = os.path.join(self.dir, "lib.so")
        for owner, outside in ((0, "ok"), (USER + 1, "it belongs to another user"),
                               (NOBODY, "it belongs to another user")):
            open(lib, "w").close()
            os.chown(lib, owner, owner)
            os.chmod(lib, 0o644)
            self.assertEqual(self.check(self.dir, lib, False), outside)
            self.assertIn("it can be changed by others than root: see ", self.check(self.dir, lib, True))
            self.assertIn("is not in /usr/lib/airkeys-zero", self.check("/usr/lib/airkeys-zero", lib, True))
        os.chown(lib, USER, USER)
        for box in (False, True):
            self.assertEqual(self.check("/usr/lib/airkeys-zero", lib, box), "ok")       # its own


if __name__ == "__main__":
    unittest.main()
