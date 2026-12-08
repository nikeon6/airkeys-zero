"""May the voice worker load this speech library? Loading one runs its code in
the worker, so nobody but root, or the user running the worker, may be able to
change it. The one check of both bindings (vosklib, moonshinelib); like them
it needs nothing but the standard library.

In an app sandbox the owner may not be there to read. Gh0st OS runs every app
in bubblewrap, in a user namespace that has the user's id and no other: the
rest, root's too, all show as one, the kernel's "overflow" uid (65534). Root's
library looks like anybody's there, and the other way round. What still tells
them apart is the place: in HOME, where the package installs the libraries,
and in the folders above it, only root makes files. So such a library is taken
only from HOME, through no link, and only if neither this user nor a group nor
everybody can change anything on the way. (A file of HOME that root gave to
somebody else passes: nothing in the sandbox can tell.) Where root shows as
root, none of this applies.

Nothing here runs at import, and the module imports on Windows (the tests
run there).
"""

import os
import stat

HOME = "/usr/lib/airkeys-zero"          # where the package installs the libraries
UID_MAP = "/proc/self/uid_map"          # this process's user namespace, a range per line:
                                        # first id inside, first id outside, how many
OVERFLOW_UID = "/proc/sys/kernel/overflowuid"
SHARED = stat.S_IWGRP | stat.S_IWOTH


def check_library(path, name, error):
    """Raise error, with a fixed text, unless path is an absolute path to a
    regular file that only its owner (root, or the user running the worker)
    can change. name: what the text calls it."""
    if not os.path.isabs(path):
        raise error("%s: the path must be absolute" % name)
    try:
        st = os.stat(path)
        if not stat.S_ISREG(st.st_mode):
            raise error("%s is not a regular file" % name)
        if st.st_mode & SHARED:
            raise error("%s is writable by other users" % name)
        if root_hidden() and st.st_uid == overflow_uid():
            why = not_roots(path)
            if why:
                raise error("%s %s" % (name, why))
        elif st.st_uid not in (0, getattr(os, "geteuid", lambda: 0)()):
            raise error("%s belongs to another user" % name)
    except OSError as e:
        raise error("cannot use %s: %s" % (name, e.strerror))


def root_hidden():
    """Is there no root in this process's user namespace? (False when that
    cannot be read: then an owner is who it seems to be.)"""
    try:
        with open(UID_MAP) as f:
            return all(int(line.split()[0]) > 0 for line in f)
    except (OSError, ValueError, IndexError):
        return False


def overflow_uid():
    """The uid that stands for every owner this namespace does not have."""
    try:
        with open(OVERFLOW_UID) as f:
            return int(f.read())
    except (OSError, ValueError):
        return 65534


def not_roots(path):
    """Why a library whose owner cannot be read may be somebody else's than
    root's (the end of check_library's text), or None."""
    if not path.startswith(HOME + "/") or os.path.realpath(path) != path:
        return "is not in %s, and its owner cannot be read in this sandbox" % HOME
    unknown = overflow_uid()
    while True:
        st = os.lstat(path)
        # (Its mode too, not only access(): a folder like /tmp on a read-only
        # mount cannot be written from here, but it can outside.)
        if st.st_uid != unknown or st.st_mode & SHARED or os.access(path, os.W_OK):
            return "can be changed by others than root: see %s" % path
        if path == "/":
            return None
        path = os.path.dirname(path)
