"""One-time Bluetooth setup, applied only when the user asks for it.

To act as a Bluetooth keyboard, airkeysd must own the HID L2CAP channels
(PSM 17/19). bluetoothd's own "input" plugin (the HID *host* side, which lets
keyboards and mice connect TO the CardputerZero) takes them unless bluetoothd
runs with --noplugin=input.

The package does not change the system's Bluetooth service by itself. The app
explains the change and asks first, then runs the root helper
(/usr/bin/airkeys-zero-bluetooth) through sudo, which can also undo it. Removing
the package undoes it as well.

The same helper, the same way, restarts a Bluetooth chip that stopped
answering (RESET, see btreset.py): first by itself, with "sudo -n" only (never
a password prompt), and when that cannot be done, when the user presses Enter
on "Enter: restart the chip".

It also turns WiFi/Bluetooth coexistence off (COEX_OFF) and on again
(COEX_ON) when the user asks in the menu (Menu > Devices). It is on by
default: a small service keeps it on (see btcoex.py); "off" is a marker file
that stops it. coex_view() tells the menu what to show, without any
privileges.
"""

import os
import re
import subprocess
import sys

from . import btcoex

HELPER = "/usr/bin/airkeys-zero-bluetooth"
HELPER_OVERRIDDEN = 3   # its exit status: another bluetooth.service drop-in wins
HELPER_NO_SERVICE = 4   # its exit status: set up, but AirKeys' own service does not run
HELPER_NOT_UART = 5     # its exit status: no Bluetooth chip on a UART to restart
HELPER_UNSUPPORTED = 6  # its exit status: not the CardputerZero's own WiFi chip
HELPER_OFF_LATER = 1    # coex-off's exit status when the chip kept AirKeys' values
RESET = "reset-controller"      # the helper's action that restarts the chip
COEX_ON, COEX_OFF = "coex-on", "coex-off"   # WiFi/BT coexistence back on / off
COEX_ACTIONS = (COEX_ON, COEX_OFF)
CONF = "/etc/systemd/system/bluetooth.service.d/airkeys-zero.conf"   # what it writes
SUDO = "/usr/bin/sudo"
# sudo's denial for a user whose sudoers entry is for other hosts only.
_OTHER_HOST = re.compile(r"^\S+ (is not allowed to|may not) run sudo on \S+")
# For the on-device smoke test: pretend this state and never run sudo.
TEST_STATE_ENV = "AIRKEYS_BT_STATE"
# The same for the "WiFi/BT coexistence" row (Menu > Devices): one of
# btcoex.VIEWS.
COEX_TEST_ENV = "AIRKEYS_COEX_STATE"
TIMEOUT = 60            # s: sudo + restarting bluetoothd
PROC_STATUS = "/proc/self/status"
MAX_PASSWORD = 128

# What each result of a finished helper run should leave behind.
EXPECTED = {"enable": ("ready", "stopped"), "disable": ("needed", "stopped")}
ACTIONS = tuple(EXPECTED) + (RESET,) + COEX_ACTIONS  # the only ones the app ever runs


# ------------------------------------------------------------ bluetoothd state
def _bluetoothd_candidates(proc):
    """(uid, pid, argv) of every live process that is a bluetoothd binary."""
    try:
        pids = sorted((p for p in os.listdir(proc) if p.isdigit()), key=int)
    except OSError:
        return []
    found = []
    for pid in pids:
        path = os.path.join(proc, pid)
        try:
            with open(os.path.join(path, "comm")) as f:
                if f.read().strip() != "bluetoothd":
                    continue
            with open(os.path.join(path, "cmdline"), "rb") as f:
                raw = f.read()
            uid = os.stat(path).st_uid
        except OSError:
            continue        # gone meanwhile, or not ours to read
        argv = [a.decode("utf-8", "replace") for a in raw.split(b"\0") if a]
        # A zombie or kernel thread has no command line; something merely
        # renamed "bluetoothd" (prctl) still runs another program.
        if argv and os.path.basename(argv[0]) == "bluetoothd":
            found.append((uid, int(pid), argv))
    return found


def bluetoothd_argv(proc="/proc"):
    """Command line of the running bluetoothd (the root one if there are
    several), or None if it is not running."""
    found = _bluetoothd_candidates(proc)
    if not found:
        return None
    found.sort(key=lambda c: (c[0] != 0, c[1]))
    return found[0][2]


# bluetoothd's options (BlueZ src/main.c, parsed by GLib's GOption): the short
# ones that need a value take the next argument, also inside a group such as
# "-nP input"; a value is never glued to a short option.
_SHORT_WITH_VALUE = {"p": "plugin", "P": "noplugin", "f": "configfile"}
_LONG_WITH_VALUE = {"--plugin": "plugin", "--noplugin": "noplugin", "--configfile": "configfile"}


def plugin_options(argv):
    """(--plugin patterns or None, --noplugin patterns or None) of a bluetoothd
    command line. As with GOption, the last one of each wins."""
    found = {"plugin": None, "noplugin": None}
    args = list(argv[1:])
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            break
        if a.startswith("--"):
            key, eq, rest = a.partition("=")
            name = _LONG_WITH_VALUE.get(key)
            if not name:
                continue
            if eq:
                value = rest
            elif i < len(args):
                value, i = args[i], i + 1
            else:
                continue
            if name in found:
                found[name] = _split(value)
        elif a.startswith("-") and len(a) > 1:
            for ch in a[1:]:
                name = _SHORT_WITH_VALUE.get(ch)
                if name and i < len(args):
                    value, i = args[i], i + 1
                    if name in found:
                        found[name] = _split(value)
    return found["plugin"], found["noplugin"]


def _split(value):
    # BlueZ: g_strsplit_set(value, ", ", -1), empty pieces skipped.
    return [p for p in re.split(r"[, ]", value) if p]


def _glob(pattern, name):
    # g_pattern_match_simple(): only * and ? are special.
    rx = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern)
    return re.fullmatch(rx, name, re.S) is not None


def input_plugin_loaded(argv):
    """Does a bluetoothd started with this command line load its input plugin?"""
    only, skip = plugin_options(argv)
    if skip and any(_glob(p, "input") for p in skip):
        return False
    if only is not None and not any(_glob(p, "input") for p in only):
        return False
    return True


def state(proc="/proc"):
    """"ready": bluetoothd runs without its input plugin (AirKeys works);
    "needed": it runs with it (PCs cannot connect to AirKeys);
    "stopped": bluetoothd is not running (nothing to tell)."""
    forced = os.environ.get(TEST_STATE_ENV)
    if forced in ("ready", "needed", "stopped"):
        return forced
    argv = bluetoothd_argv(proc)
    if argv is None:
        return "stopped"
    return "needed" if input_plugin_loaded(argv) else "ready"


# ------------------------------------------------------------- the root helper
def confined(path=PROC_STATUS):
    """Can sudo never work from this process? Once the kernel's "no new
    privileges" flag is set, as sandboxes set it (Gh0st OS runs each app in
    bubblewrap), the kernel ignores sudo's setuid bit, password or not, and
    nothing takes the flag off again. The app then shows the command to type
    in a terminal instead of trying. Under the stock launcher it is not set
    (sudo works there). Unreadable: not confined."""
    if os.environ.get(TEST_STATE_ENV):
        return False            # a smoke test shows the stock image's screens
    try:
        with open(path) as f:
            for line in f:
                key, _, value = line.partition(":")
                if key == "NoNewPrivs":
                    return value.strip() == "1"
    except OSError:
        pass
    return False


def run_helper(action, password=None, timeout=TIMEOUT, sudo=SUDO, helper=HELPER):
    """Run "airkeys-zero-bluetooth <action>" as root through sudo.

    Without a password sudo must not ask (-n): that works when the user may
    use sudo without one. With a password, it is given to sudo on stdin and
    sudo's cached credentials are neither used nor kept (-k). The password is
    never logged or stored.

    Returns "ok", "password" (sudo needs a password), "badpass", "expired"
    (the account or password must be renewed first), "denied" (this user may
    not run it with sudo), "overridden" (another bluetooth.service drop-in
    wins over the helper's), "service" ("enable" only: the setup is in place,
    but AirKeys' own service does not run), "not_uart" (RESET only: no chip it
    can restart), "unsupported" (COEX_ON only: not the CardputerZero's own WiFi chip, nothing
    was changed), "off_later" (COEX_OFF only: off from now on, but the chip
    keeps AirKeys' values until the CardputerZero restarts), "missing" (no
    sudo or no helper), "timeout" (the helper may still be finishing as root)
    or "error".
    """
    if action not in ACTIONS:
        raise ValueError(action)
    if os.environ.get(TEST_STATE_ENV) or os.environ.get(COEX_TEST_ENV):
        return "error"          # a test run must never change the system
    if not (os.path.exists(sudo) and os.path.exists(helper)):
        return "missing"
    if password is None:
        cmd = [sudo, "-n", helper, action]
        io = {"stdin": subprocess.DEVNULL}
    else:
        cmd = [sudo, "-S", "-k", "-p", "", helper, action]
        io = {"input": (password + "\n").encode("utf-8")}
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=timeout, env=env, **io)
    except subprocess.TimeoutExpired:
        return "timeout"
    except OSError:
        return "missing"
    if r.returncode == 0:
        return "ok"
    err = r.stderr.decode("utf-8", "replace")
    result = classify_sudo_error(err)
    if result == "error":
        result = _helper_status(action, r.returncode)
    if result == "password" and password is not None:
        result = "error"        # sudo still wants one: never loop on the prompt
    if result in ("error", "overridden", "service", "not_uart", "unsupported", "off_later"):
        # sudo never prints the password, and the helper only its own messages.
        print("airkeys-zero-bluetooth %s: %s" % (action, log_tail(err)),
              file=sys.stderr, flush=True)
    return result


def _helper_status(action, code):
    """What the helper's own exit status means for this action (each status
    only for the action that uses it)."""
    if code == HELPER_OVERRIDDEN and action in EXPECTED:
        return "overridden"
    if code == HELPER_NO_SERVICE and action == "enable":
        return "service"
    if code == HELPER_NOT_UART and action == RESET:
        return "not_uart"
    if code == HELPER_UNSUPPORTED and action == COEX_ON:
        return "unsupported"
    if code == HELPER_OFF_LATER and action == COEX_OFF:
        return "off_later"
    return "error"


def log_tail(text, lines=4, limit=600):
    """The last few non-blank lines, whole, on one line."""
    parts = [l.strip() for l in text.splitlines() if l.strip()][-lines:]
    while len(parts) > 1 and len(" | ".join(parts)) > limit:
        parts.pop(0)
    out = " | ".join(parts)
    return out if len(out) <= limit else out[:limit - 1] + "…"


def saved(conf=CONF):
    """Is the setup saved (applies whenever bluetoothd starts)? Readable by
    any user, so the app can offer to undo it while Bluetooth is stopped."""
    return os.path.exists(conf)


def classify_sudo_error(stderr):
    """What went wrong, judged only from sudo's own messages (the helper's
    and systemctl's lines are never taken for sudo's)."""
    lines = [l.strip().lower() for l in stderr.splitlines()]
    own = [l for l in lines if l.startswith(("sudo:", "sorry,")) or "sudoers file" in l
           or _OTHER_HOST.match(l)]
    text = "\n".join(own)
    if "not in the sudoers" in text or "not allowed to" in text or "may not run sudo" in text:
        return "denied"
    if "expired" in text or "account validation failure" in text:
        return "expired"
    if "incorrect password" in text or "sorry, try again" in text or "no password was provided" in text:
        return "badpass"
    if "password is required" in text:
        return "password"
    return "error"


# ------------------------------------------------- WiFi/BT coexistence
def coex_view(sysfs=btcoex.SYSFS, paths=btcoex.PATHS, clock=btcoex.now_bt,
              unit=btcoex.unit_state):
    """What the "WiFi/BT coexistence" row (Menu > Devices) shows: one of
    btcoex.VIEWS ("absent" hides it). Needs no privileges (see btcoex.view).
    The test knob forces it; a smoke test that only sets AIRKEYS_BT_STATE gets
    "absent", so it never meets the row or the one-time info screen."""
    forced = os.environ.get(COEX_TEST_ENV)
    if forced:
        return forced if forced in btcoex.VIEWS else "absent"
    if os.environ.get(TEST_STATE_ENV):
        return "absent"
    return btcoex.view(sysfs, paths, clock, unit)


# s the app lets systemctl is-active take: it asks on its UI thread, so a
# busy systemd (a daemon-reload during an install) must not freeze the menu
# for long. "unknown" then, as for any other failure.
COEX_UNIT_TIMEOUT = 3


def coex_unit(run_fn=subprocess.run):
    """systemctl is-active of the coexistence service ("active", "failed"...),
    which any user may ask; "unknown" under a test knob (no systemctl)."""
    if os.environ.get(COEX_TEST_ENV) or os.environ.get(TEST_STATE_ENV):
        return "unknown"
    return btcoex.unit_state(run_fn, COEX_UNIT_TIMEOUT)


def coex_marked(path=btcoex.OFF_MARK):
    """Is coexistence turned off (the helper's marker exists)? Then the
    service does not start again, even if the chip still has its values."""
    forced = os.environ.get(COEX_TEST_ENV)
    if forced:
        return forced == "off"
    return os.path.lexists(path)
