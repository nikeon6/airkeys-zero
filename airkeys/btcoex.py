"""WiFi/Bluetooth coexistence on the CardputerZero's radio chip.

The CardputerZero's WiFi and Bluetooth are one chip, a CYW43439, with one
radio and one antenna. Its NVRAM file (Raspberry Pi's, for the CM0 with this
chip) ships with coexistence off (btc_mode=0), unlike Raspberry Pi's other
4343x/43455 boards. With it off, Bluetooth frames get corrupted while the
WiFi is busy, and with PC audio playing through the Cardputer the chip froze
within minutes. With it on, measured: no corrupted frames, and WiFi answers
a little slower (about 10 ms).

This module keeps three of the chip's values at TARGET:

    btc_mode       1       WiFi and Bluetooth take turns on the radio
    btc_params 1   30000   (the values Raspberry Pi uses on its own boards,
    btc_params 8   20000    from Cypress)

It talks to brcmfmac's vendor command ("DCMD") over raw generic netlink, the
same bytes as "iw dev wlan0 vendor recvbin 0x001018 0x1", with no iw binary.
That command needs CAP_NET_ADMIN and the driver forwards anything to the
firmware, so Dcmd is an allowlist: only GET/SET of those three values, with
SET values in range. Nothing else is ever sent.

Who runs what:

    serve    airkeys-zero-coex.service: user airkeys-zero, CAP_NET_ADMIN only,
             netlink and unix sockets only. On by default; it does not run
             while OFF_MARK exists (the "turn off" of Menu > Connection writes
             it). It checks at start, shortly after the WiFi link changes, and
             periodically, and writes only what differs. It records the
             chip's own values (SESSION) before its first write and reports
             in STATUS.
    check    is this the CardputerZero's built-in WiFi chip?   (any user)
    wait     after a (re)start: did the service set it?        (root)
    restore  put the chip's own values back (as far as it can)  (root)
    status   one line for people and logs                       (any user)

The root actions are run by /usr/bin/airkeys-zero-bluetooth with a fixed
argument; nothing from the command line or the environment chooses a value,
a path or an interface. The app and airkeysd only read: find_internal(),
read_status(), view() and describe() need no privileges and never write.

Nothing here runs at import, and the module imports on Windows (the tests
run there): netlink, CLOCK_BOOTTIME, O_NOFOLLOW, geteuid and SIGALRM are only
looked up inside functions.
"""

import collections
import errno
import json
import os
import re
import select
import signal
import socket
import stat
import struct
import subprocess
import sys
import time

TARGET = (1, 30000, 20000)                  # btc_mode, btc_params 1, btc_params 8
VALUES = (("btc_mode", None), ("btc_params", 1), ("btc_params", 8))     # same order
# The only SETs Dcmd sends, and their ranges. Mode 0/1 is off/on. The params
# are 16-bit words in the firmware; below 1000 nobody uses them.
ALLOWED = {("btc_mode", None): (0, 1), ("btc_params", 1): (1000, 65535),
           ("btc_params", 8): (1000, 65535)}

SYSFS = "/sys"
OFF_MARK = "/etc/airkeys-zero/coex-off"     # written only by the root helper (coex-off)
RUNDIR = "/run/airkeys-zero-coex"           # the unit's RuntimeDirectory (kept across restarts)
SESSION = RUNDIR + "/session.json"          # the chip's own values, saved before our first write
STATUS = RUNDIR + "/status.json"            # what the service last saw, for the app and wait
LIMIT = RUNDIR + "/limit.json"              # recent re-applies, so a restart does not reset THRASH
BOOT_ID = "/proc/sys/kernel/random/boot_id"
PROC_STATUS = "/proc/self/status"
UNIT = "airkeys-zero-coex.service"
SYSTEMCTL = "/usr/bin/systemctl"

# The SDIO ids of a CYW43439: Broadcom's and Cypress's. The CardputerZero
# reports the Cypress pair.
CHIP_IDS = frozenset({(0x02D0, 0xA9AF), (0x04B4, 0xBD3D)})

RECHECK = 30            # s between checks for CALM s after start or any change
RECHECK_STABLE = 120    # s between checks after that: each check wakes the chip's bus
RECHECK_NOCHIP = 120    # s between checks while there is no built-in WiFi interface
CALM = 300
LINK_SETTLE = 2         # s after a link event before a pass
EVENT_MIN_GAP = 5       # s: at most one pass for link events this often
RETRY = (5, 30, 120, 600)   # s before the next try after 1, 2, 3, 4+ failed passes in a row
THRASH = 20             # re-applies in a rolling hour; then a pause
THRASH_PAUSE = 600      # s, at least
DCMD_TIMEOUT = 3.0      # s for one answer (the driver itself may wait 2.5 s for the chip)
WAIT = 20               # s that "wait" waits for the restarted service's first report
STALE = 3 * RECHECK     # s without a report before the app stops trusting it ...
STALE_GRACE = 30        # ... or this long after the check the report promised
BOOT_GRACE = 60         # s after boot: a missing report is "waiting", not "pending"
ALARM = 30              # s: every root action gives up after this
READ_MAX = 4096         # bytes: the most read_json reads

OK, FAILED, USAGE, SAVED, NOT_INTERNAL = 0, 1, 2, 4, 6     # exit statuses (the helper reads them)

# What the service reports (status.json "state").
ON = "on"                   # the three values are TARGET (seen while the WiFi was connected)
PARTIAL = "partial"         # mode on; the params are set once the WiFi is connected
                            # (or, with wifi_up, the chip refused them: it tries again)
WAITING = "waiting"         # nothing to fix, but only proven once the WiFi is connected
NO_WIFI = "no_wifi"         # no built-in WiFi interface right now
RADIO_DOWN = "radio_down"   # the interface is there but the chip does not answer
SYSTEM = "system"           # coexistence was already on before AirKeys: left alone
ERROR = "error"             # something failed; it tries again (RETRY), or paused (THRASH)
OFF = "off"                 # OFF_MARK exists: the service stops (never written to status.json)
STATES = (ON, PARTIAL, WAITING, NO_WIFI, RADIO_DOWN, SYSTEM, ERROR)
WAIT_RESULT = {ON: OK, SYSTEM: OK, PARTIAL: SAVED, WAITING: SAVED, NO_WIFI: SAVED,
               RADIO_DOWN: SAVED, ERROR: FAILED}
VIEWS = ("absent", "off", "on", "waiting", "system", "pending")

# Linux's errno numbers, as the kernel puts them in netlink error replies.
# The errno module has the same ones on Linux, but not on Windows, where the
# tests run too: there is no EBADE, and ENETDOWN is another number.
EPERM, ENOENT, ENODEV, EBADE, ENETDOWN = 1, 2, 19, 52, 100

# ------------------------------------------------------------------ netlink
NETLINK_ROUTE, NETLINK_GENERIC = 0, 16
AF_NETLINK = 16                 # socket.AF_NETLINK on Linux; absent on Windows
NLM_F_REQUEST, NLM_F_ACK = 0x01, 0x04
NLMSG_ERROR, NLMSG_DONE = 2, 3
NLMSG = struct.Struct("<IHHII")             # len, type, flags, seq, port
GENL_ID_CTRL, CTRL_CMD_GETFAMILY = 0x10, 3
CTRL_ATTR_FAMILY_ID, CTRL_ATTR_FAMILY_NAME = 1, 2
NL80211_CMD_VENDOR = 103
NL80211_ATTR_IFINDEX = 3
NL80211_ATTR_VENDOR_ID, NL80211_ATTR_VENDOR_SUBCMD, NL80211_ATTR_VENDOR_DATA = 195, 196, 197
NLA_TYPE_MASK = 0x3FFF          # without NLA_F_NESTED / NLA_F_NET_BYTEORDER
BROADCOM_OUI, BRCMF_VNDR_CMDS_DCMD = 0x001018, 1
BRCMF_NLATTR_DATA = 2
BRCMF_C_GET_VAR, BRCMF_C_SET_VAR = 262, 263
DCMD_HDR = struct.Struct("<IiIII")          # cmd, len, offset, set, magic (brcmfmac vendor.h)
GET_LEN = 16                    # a GET's buffer: the name (and index), zero-padded

# Route (link) events, for serve().
RTMGRP_LINK = 1
RTM_NEWLINK, RTM_DELLINK = 16, 17
IFINFO = struct.Struct("<BxHiII")           # family, type, index, flags, change
IFLA_WIRELESS, IFLA_OPERSTATE = 11, 16
IFF_UP, IFF_LOWER_UP = 0x1, 0x10000

CAP_NET_ADMIN = 12

_IFNAME = re.compile(r"[A-Za-z0-9_:-][A-Za-z0-9_.:-]{0,14}\Z")
_NUMBER = re.compile(r"\d{1,10}\Z")
_BOOT = re.compile(r"[0-9a-f-]{36}\Z")
_INVOCATION = re.compile(r"[0-9a-f]{32}\Z")
_UNIT_STATE = re.compile(r"[a-z-]{1,20}\Z")

Wifi = collections.namedtuple("Wifi", "ifname ifindex phy up")
Paths = collections.namedtuple("Paths", "off_mark session status limit boot_id")
PATHS = Paths(OFF_MARK, SESSION, STATUS, LIMIT, BOOT_ID)


class Refused(OSError):
    """The firmware said no. brcmfmac turns every firmware error into EBADE;
    params are refused while the radio is powered down, for example."""


class NoCapability(PermissionError):
    """The kernel said EPERM to the netlink request: the process lacks
    CAP_NET_ADMIN. Its own class: a file's EACCES is a PermissionError too,
    and must not be reported as a missing capability."""


class NoDevice(OSError):
    """The interface, or nl80211 itself, is not there (ENODEV, ENOENT, ENETDOWN)."""


class _Stop(BaseException):
    """SIGTERM: leave serve() at once (BaseException: never caught as a failed pass)."""


class _Expired(BaseException):
    """ALARM ran out in a root action."""


_said = set()


def log(text, problem=False):
    """One line for the journal (the service) or the helper's output."""
    print("airkeys-zero-coex: " + text, file=sys.stderr if problem else sys.stdout, flush=True)


def log_once(key, text, problem=False):
    """log(), once per process for each key: a pass every 30 s must not
    repeat the same line all day."""
    if key not in _said:
        _said.add(key)
        log(text, problem)


# ------------------------------------------------------------ netlink bytes
def nla(kind, payload):
    """One netlink attribute, padded to 4 bytes."""
    return struct.pack("<HH", 4 + len(payload), kind) + payload + b"\0" * (-len(payload) % 4)


def parse_attrs(buf):
    """{type: payload} of a run of netlink attributes; stops at a bad length."""
    out, i = {}, 0
    while i + 4 <= len(buf):
        size, kind = struct.unpack_from("<HH", buf, i)
        if size < 4 or i + size > len(buf):
            break
        out[kind & NLA_TYPE_MASK] = bytes(buf[i + 4:i + size])
        i += (size + 3) & ~3
    return out


def split_msgs(buf):
    """(type, flags, seq, payload) of each netlink message in one read."""
    i = 0
    while i + NLMSG.size <= len(buf):
        size, kind, flags, seq, _port = NLMSG.unpack_from(buf, i)
        if size < NLMSG.size or i + size > len(buf):
            break
        yield kind, flags, seq, bytes(buf[i + NLMSG.size:i + size])
        i += (size + 3) & ~3


def genl_msg(family, cmd, seq, attrs, version=0):
    """A generic netlink request that asks for an ACK."""
    body = struct.pack("<BBH", cmd, version, 0) + attrs
    return NLMSG.pack(NLMSG.size + len(body), family, NLM_F_REQUEST | NLM_F_ACK, seq, 0) + body


def vendor_data(name, index=None, value=None):
    """The DCMD buffer brcmfmac hands to the firmware: a GET of name[index]
    (value None) or a SET to value. This is the allowlist: anything but the
    three values, or a value out of its range, raises ValueError."""
    if (not isinstance(name, str) or not (index is None or type(index) is int)
            or (name, index) not in ALLOWED):
        raise ValueError("not an allowed chip value: %r %r" % (name, index))
    buf = name.encode("ascii") + b"\0" + (b"" if index is None else struct.pack("<I", index))
    if value is None:
        cmd, setting, buf = BRCMF_C_GET_VAR, 0, buf.ljust(GET_LEN, b"\0")
    else:
        low, high = ALLOWED[(name, index)]
        if type(value) is not int or not low <= value <= high:
            raise ValueError("%s %r: out of range" % (name, value))
        cmd, setting, buf = BRCMF_C_SET_VAR, 1, buf + struct.pack("<I", value)
    return DCMD_HDR.pack(cmd, len(buf), DCMD_HDR.size, setting, 0) + buf


def vendor_request(family, seq, ifindex, data):
    """NL80211_CMD_VENDOR to Broadcom's DCMD on interface ifindex. The data
    attribute is raw: with NLA_F_NESTED nl80211 would refuse it."""
    attrs = (nla(NL80211_ATTR_IFINDEX, struct.pack("<I", ifindex))
             + nla(NL80211_ATTR_VENDOR_ID, struct.pack("<I", BROADCOM_OUI))
             + nla(NL80211_ATTR_VENDOR_SUBCMD, struct.pack("<I", BRCMF_VNDR_CMDS_DCMD))
             + nla(NL80211_ATTR_VENDOR_DATA, data))
    return genl_msg(family, NL80211_CMD_VENDOR, seq, attrs)


def wire_error(code):
    """The exception for a netlink error reply carrying -code."""
    if code == EPERM:
        return NoCapability(EPERM, "not permitted (no CAP_NET_ADMIN)")
    if code == EBADE:
        return Refused(EBADE, "refused by the WiFi chip")
    if code in (ENODEV, ENOENT, ENETDOWN):
        return NoDevice(code, "no such WiFi device (error %d)" % code)
    return OSError(code, "nl80211 error %d" % code)


def genl_socket():
    s = socket.socket(getattr(socket, "AF_NETLINK", AF_NETLINK), socket.SOCK_RAW, NETLINK_GENERIC)
    try:
        s.bind((0, 0))
    except OSError:
        s.close()
        raise
    return s


class Dcmd:
    """The only way this package talks to the WiFi chip: get(), set() and
    close(), for the three ALLOWED values on one interface. Opening it looks
    up nl80211's family id (unprivileged); get and set need CAP_NET_ADMIN.
    `sock` and `clock` are for the tests."""

    def __init__(self, ifindex, sock=None, timeout=DCMD_TIMEOUT, clock=time.monotonic):
        if type(ifindex) is not int or ifindex <= 0:
            raise ValueError("bad interface index %r" % (ifindex,))
        self.ifindex, self.timeout, self.clock = ifindex, timeout, clock
        self.sock = genl_socket() if sock is None else sock
        self.seq = 0
        try:
            self.family = self._family()
        except BaseException:
            self.close()
            raise

    def _next(self):
        self.seq = self.seq % 0x7FFFFFFF + 1
        return self.seq

    def _collect(self, seq):
        """The kernel's replies to request seq, up to its ACK; raises for an
        error reply or when nothing comes within the timeout. Anything not
        from the kernel (port 0) or for another request is skipped."""
        deadline = self.clock() + self.timeout
        replies = []
        while True:
            left = deadline - self.clock()
            if left <= 0:
                raise socket.timeout("nl80211 did not answer within %g s" % self.timeout)
            self.sock.settimeout(left)
            data, sender = self.sock.recvfrom(65536)
            if sender[0] != 0:
                continue
            for kind, _flags, rseq, payload in split_msgs(data):
                if rseq != seq:
                    continue
                if kind == NLMSG_ERROR:
                    if len(payload) < 4:
                        raise OSError(errno.EIO, "short netlink error reply")
                    code = -struct.unpack_from("<i", payload)[0]
                    if code:
                        raise wire_error(code)
                    return replies
                if kind == NLMSG_DONE:
                    return replies
                replies.append(payload)

    def _family(self):
        seq = self._next()
        self.sock.send(genl_msg(GENL_ID_CTRL, CTRL_CMD_GETFAMILY, seq,
                                nla(CTRL_ATTR_FAMILY_NAME, b"nl80211\0"), version=1))
        for payload in self._collect(seq):
            found = parse_attrs(payload[4:]).get(CTRL_ATTR_FAMILY_ID)
            if found and len(found) >= 2:
                return struct.unpack_from("<H", found)[0]
        raise NoDevice(ENOENT, "no nl80211 family in this kernel")

    def _ask(self, data):
        seq = self._next()
        self.sock.send(vendor_request(self.family, seq, self.ifindex, data))
        return self._collect(seq)

    def get(self, name, index=None):
        """The chip's current name[index], an int."""
        data = vendor_data(name, index)         # ValueError before anything is sent
        for payload in self._ask(data):
            inner = parse_attrs(payload[4:]).get(NL80211_ATTR_VENDOR_DATA)
            value = parse_attrs(inner).get(BRCMF_NLATTR_DATA) if inner else None
            if value is not None and len(value) >= 4:
                return struct.unpack_from("<I", value)[0]
        raise OSError(errno.EIO, "no value in the answer for %s" % name)

    def set(self, name, value, index=None):
        """Set name[index] to value, which must be in ALLOWED's range."""
        self._ask(vendor_data(name, index, value))

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def read_values(chip):
    """(btc_mode, btc_params 1, btc_params 8); None for one the firmware
    refuses to give. NoDevice and the rest are raised."""
    out = []
    for name, index in VALUES:
        try:
            out.append(chip.get(name, index))
        except Refused:
            out.append(None)
    return tuple(out)


def show(values):
    """ "1/30000/20000", "?" for an unknown value."""
    if not values:
        return "?"
    return "/".join("?" if v is None else str(v) for v in values)


# -------------------------------------------------------------------- sysfs
class Sysfs:
    """The sysfs reads find_internal needs, under `root`: /sys, or a tree in
    the tests. Links are read, never written."""

    def __init__(self, root=SYSFS):
        self.root = root

    def _path(self, parts):
        return os.path.join(self.root, *parts)

    def listdir(self, *parts):
        return os.listdir(self._path(parts))

    def readlink(self, *parts):
        return os.readlink(self._path(parts))

    def exists(self, *parts):
        return os.path.exists(self._path(parts))

    def read(self, *parts):
        with open(self._path(parts), "rb") as f:
            return f.read(READ_MAX).decode("ascii", "replace").strip()


def _link_name(sysfs, *parts):
    return os.path.basename(sysfs.readlink(*parts).rstrip("/"))


def _number(text):
    if not _NUMBER.match(text):
        raise ValueError(text)
    return int(text)


def _internal(sysfs, name):
    """Wifi for interface `name` if it is the built-in CYW43439, else None."""
    net = ("class", "net", name)
    try:
        if (_link_name(sysfs, *net, "device", "driver") != "brcmfmac"
                or _link_name(sysfs, *net, "device", "subsystem") != "sdio"):
            return None
        ids = (int(sysfs.read(*net, "device", "vendor"), 16),
               int(sysfs.read(*net, "device", "device"), 16))
    except (OSError, ValueError):
        return None
    if ids not in CHIP_IDS:
        # Shown once, so a chip with other ids is seen in the journal
        # instead of looking like a device without the chip.
        log_once(("id",) + ids, "brcmfmac on SDIO found but unknown id 0x%04x/0x%04x (%s)"
                 % (ids[0], ids[1], name))
        return None
    try:
        if not sysfs.exists(*net, "phy80211") or sysfs.read(*net, "type") != "1":
            return None
        ifindex = _number(sysfs.read(*net, "ifindex"))
        phy = _number(sysfs.read(*net, "phy80211", "index"))
        operstate = sysfs.read(*net, "operstate")
    except (OSError, ValueError):
        return None
    return Wifi(name, ifindex, phy, operstate == "up") if ifindex > 0 else None


def find_internal(sysfs=SYSFS):
    """The CardputerZero's built-in WiFi interface, as Wifi(ifname, ifindex,
    phy, up), or None. It must be bound to brcmfmac on the SDIO bus, report a
    CYW43439's SDIO ids, be a wireless (phy80211) Ethernet-type interface.
    Several interfaces on that one phy: the lowest ifindex. Two such phys:
    None, as it is not clear which one is the built-in chip. Needs no
    privileges (the app uses it too). up: operstate "up", i.e. connected."""
    if isinstance(sysfs, str):
        sysfs = Sysfs(sysfs)
    try:
        names = sorted(sysfs.listdir("class", "net"))
    except OSError:
        return None
    found = [w for w in (_internal(sysfs, n) for n in names if _IFNAME.match(n)) if w]
    if not found or len({w.phy for w in found}) > 1:
        return None
    return min(found, key=lambda w: w.ifindex)


# --------------------------------------------------------------- the files
def now_bt():
    """Seconds since boot, suspend included (CLOCK_BOOTTIME), the clock all
    the times in status.json use. Elsewhere (Windows) a monotonic clock."""
    clock_id = getattr(time, "CLOCK_BOOTTIME", None)
    if clock_id is not None:
        try:
            return time.clock_gettime(clock_id)
        except OSError:
            pass
    return time.monotonic()


def boot_id(path=BOOT_ID):
    """This boot's id, or "unknown"."""
    try:
        with open(path, "rb") as f:
            text = f.read(64).decode("ascii", "replace").strip()
    except OSError:
        return "unknown"
    return text if _BOOT.match(text) else "unknown"


def _number_or_none(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def read_json(path):
    """The JSON object in a small regular file, or None (missing, not a
    plain file, bigger than READ_MAX, not JSON, not an object). Root reads
    these files from a directory a normal user writes to: a symlink is not
    followed (O_NOFOLLOW) and a FIFO cannot block the open (O_NONBLOCK)."""
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
             | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0))
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > READ_MAX:
            return None
        data = os.read(fd, READ_MAX + 1)
    except OSError:
        return None
    finally:
        os.close(fd)
    if len(data) > READ_MAX:
        return None
    try:
        obj = json.loads(data.decode("utf-8"))
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def write_json(path, obj):
    """Replace path with obj, mode 0644, in one step (through path.new), so
    a reader sees the old file or the new one, never half of one."""
    tmp = path + ".new"
    flags = (os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0))
    data = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    fd = os.open(tmp, flags, 0o644)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o644)            # whatever the umask
        os.write(fd, data)
    finally:
        os.close(fd)
    os.replace(tmp, path)


def _valid_orig(orig):
    if not (isinstance(orig, list) and len(orig) == 3 and type(orig[0]) is int
            and ALLOWED[VALUES[0]][0] <= orig[0] <= ALLOWED[VALUES[0]][1]):
        return False
    for value, key in zip(orig[1:], VALUES[1:]):
        low, high = ALLOWED[key]
        if value is not None and not (type(value) is int and low <= value <= high):
            return False
    return True


def load_session(path, key):
    """The chip's own values (mode, p1 or None, p8 or None) saved for this
    boot, phy and interface (key), or None: missing, for another key, or
    anything out of shape or range."""
    s = read_json(path)
    if not s or s.get("v") != 1 or s.get("key") != list(key) or not _valid_orig(s.get("orig")):
        return None
    return tuple(s["orig"])


def save_session(path, key, values):
    """Record the values read before our first write. One we could not read,
    or could not set back (out of ALLOWED's range), is saved as unknown."""
    orig = [values[0]]
    for value, k in zip(values[1:], VALUES[1:]):
        low, high = ALLOWED[k]
        orig.append(value if value is not None and low <= value <= high else None)
    write_json(path, {"v": 1, "key": list(key), "orig": orig})


def read_status(path=STATUS):
    """The service's last report (status.json) as a dict, or None when it is
    missing or out of shape. Fields: v, state (STATES), why, values ([mode,
    p1, p8], null where unknown), target, boot_id, ifname, ifindex, wifi_up
    (the WiFi was connected at that pass), checked
    (when it was written), passed (the last chip check), next_check,
    paused_until (or null), since and since_wall (when this state began:
    boot clock and epoch), reapplied_hour, invocation, pid. Times are
    CLOCK_BOOTTIME seconds (now_bt) unless named _wall."""
    s = read_json(path)
    if (not s or s.get("v") != 1 or s.get("state") not in STATES
            or not isinstance(s.get("boot_id"), str)
            or not _number_or_none(s.get("checked")) or not _number_or_none(s.get("next_check"))):
        return None
    return s


def stale(status, now):
    """Has the service stopped reporting? It rewrites status.json at least
    every RECHECK s, and promises its next check in next_check."""
    return now > max(status["checked"] + STALE, status["next_check"] + STALE_GRACE)


# ------------------------------------------------------- the service's pass
class Limit:
    """Re-applies in the last hour, kept in LIMIT so that restarting the
    service does not reset them. Past THRASH, writes pause until the hour
    has room again, and at least THRASH_PAUSE s: something keeps changing
    the values back, and fighting it every 30 s helps nobody."""

    def __init__(self, path, boot, now):
        self.path, self.boot = path, boot
        self.times, self.paused_until = [], None
        saved = read_json(path)
        if saved and saved.get("v") == 1 and saved.get("boot_id") == boot:
            times = saved.get("times")
            if isinstance(times, list) and len(times) <= 4 * THRASH:
                self.times = sorted(t for t in times if _number_or_none(t) and now - 3600 < t <= now)
            if _number_or_none(saved.get("paused_until")):
                self.paused_until = saved["paused_until"]

    def recent(self, now):
        self.times = [t for t in self.times if t > now - 3600]
        return len(self.times)

    def paused(self, now):
        return self.paused_until is not None and now < self.paused_until

    def allow(self, now):
        if self.paused(now):
            return False
        if self.recent(now) < THRASH:
            return True
        self.paused_until = max(now + THRASH_PAUSE, self.times[-THRASH] + 3600)
        self._save()
        return False

    def count(self, now):
        self.times.append(now)
        self._save()

    def _save(self):
        try:
            write_json(self.path, {"v": 1, "boot_id": self.boot, "times": self.times[-4 * THRASH:],
                                   "paused_until": self.paused_until})
        except OSError as e:
            log_once("limit", "cannot save %s: %s" % (self.path, e), True)


class Keeper:
    """Keeps the built-in chip at TARGET, one pass (ensure) at a time, and
    reports in status.json. The constructor's arguments are the test seam."""

    def __init__(self, dcmd_factory=Dcmd, sysfs=SYSFS, clock=now_bt, paths=PATHS,
                 wall=time.time, invocation=None):
        self.dcmd_factory, self.sysfs, self.clock, self.paths = dcmd_factory, sysfs, clock, paths
        self.wall, self.invocation = wall, invocation
        self.boot = boot_id(paths.boot_id)
        now = clock()
        self.limit = Limit(paths.limit, self.boot, now)
        self.calm_from = now + CALM
        self.wifi, self.values = None, None
        self.state, self.why = None, ""
        self.since, self.since_wall = now, wall()
        self.proven = None          # the key at which TARGET was seen while connected
        self.failures = 0
        self.next_check = now
        self.report = None          # the last status written

    def turned_off(self):
        return os.path.lexists(self.paths.off_mark)

    def note_change(self, now):
        """Something changed (a link event): check often again for a while."""
        self.calm_from = max(self.calm_from, now + CALM)

    def ensure(self, reason):
        """One pass: read the three values, write those that differ (if this
        is ours to do), read them back and report. reason ("start", "link
        change", "periodic check") goes into the log. Returns the state; OFF
        means OFF_MARK exists and nothing was written."""
        if self.turned_off():
            return OFF
        now = self.clock()
        wifi = self.wifi = find_internal(self.sysfs)
        self.values = None
        if wifi is None:
            return self._done(now, NO_WIFI, "no built-in WiFi interface")
        try:
            chip = self.dcmd_factory(wifi.ifindex)
        except OSError as e:
            return self._trouble(now, e)
        try:
            return self._pass(now, chip, wifi, reason)
        except OSError as e:
            return self._trouble(now, e)
        finally:
            chip.close()

    def _pass(self, now, chip, wifi, reason):
        key = (self.boot, wifi.phy, wifi.ifindex)
        before = self.values = read_values(chip)
        if before[0] is None:
            return self._done(now, RADIO_DOWN, "the WiFi chip does not answer now")
        if load_session(self.paths.session, key) is None:
            if before[0] != 0:
                log_once(("system",) + before, "coexistence was already on in the chip (%s): "
                         "AirKeys leaves it alone" % show(before))
                return self._done(now, SYSTEM, "the WiFi chip already has it on")
            # The chip's own values, saved before anything is written, so
            # that "coex-off" can put them back. Not saved: nothing written.
            save_session(self.paths.session, key, before)
        if before == TARGET:
            return self._judge(now, wifi, key, before, refused=False)
        # The params only stay when written while the WiFi is connected
        # (set while down, the next connection brings the old ones back).
        # The mode stays either way.
        plan = [(name, index, want) for (name, index), have, want in zip(VALUES, before, TARGET)
                if have != want and (name == "btc_mode" or wifi.up)]
        plan.sort(key=lambda p: p[0] == "btc_mode")     # params first, then the mode
        if not plan:
            return self._done(now, PARTIAL, "the rest is set when the WiFi connects")
        if not self.limit.allow(now):
            return self._done(now, ERROR, "keeps being changed back: paused")
        if self.turned_off():           # turned off while we were reading
            return OFF
        self.limit.count(now)
        self.note_change(now)           # something changed it: watch closely for a while
        refused = False
        for name, index, want in plan:
            try:
                chip.set(name, want, index)
            except Refused:
                refused = True          # each value on its own: the mode still goes
        after = self.values = read_values(chip)
        log("coexistence set: %s (it was %s; reason: %s)" % (show(after), show(before), reason))
        return self._judge(now, wifi, key, after, refused)

    def _judge(self, now, wifi, key, values, refused):
        if values == TARGET:
            if wifi.up:
                self.proven = key
            if self.proven == key:
                return self._done(now, ON, "")
            return self._done(now, WAITING, "checked again when the WiFi connects")
        if values[0] == TARGET[0]:
            if wifi.up:
                why = "the WiFi chip refused the rest" if refused else "the rest did not take"
                return self._done(now, PARTIAL, why, retry=True)
            return self._done(now, PARTIAL, "the rest is set when the WiFi connects")
        return self._done(now, ERROR, "the WiFi chip did not take the setting", retry=True)

    def _trouble(self, now, e):
        if isinstance(e, NoCapability):
            log_once("eperm", "the WiFi chip refuses: no CAP_NET_ADMIN (check the unit)", True)
            return self._done(now, ERROR, "no CAP_NET_ADMIN", retry=True)
        if isinstance(e, NoDevice):
            return self._done(now, RADIO_DOWN, "the WiFi interface is going away")
        if isinstance(e, socket.timeout):
            return self._done(now, ERROR, "the WiFi chip did not answer in time", retry=True)
        return self._done(now, ERROR, str(e) or type(e).__name__, retry=True)

    def crashed(self, e):
        """A pass raised something unexpected: report it, try again later."""
        log("check failed: %s: %s" % (type(e).__name__, e), True)
        return self._done(self.clock(), ERROR, "internal error: %s" % type(e).__name__, retry=True)

    def refuse(self, why):
        """serve() cannot start (no capability): say so in status.json."""
        log(why, True)
        return self._done(self.clock(), ERROR, why, retry=True)

    def _done(self, now, state, why, retry=False):
        self.failures = self.failures + 1 if retry else 0
        if state != self.state or why != self.why:
            if state != self.state:
                self.since, self.since_wall = now, self.wall()
                self.calm_from = max(self.calm_from, now + CALM)
            log("%s%s (%s)" % (state, ": " + why if why else "", show(self.values)))
            self.state, self.why = state, why
        self.next_check = self._schedule(now, state, retry)
        wifi = self.wifi
        self.report = {
            "v": 1, "state": state, "why": why,
            "values": list(self.values) if self.values else None, "target": list(TARGET),
            "boot_id": self.boot, "ifname": wifi.ifname if wifi else None,
            "ifindex": wifi.ifindex if wifi else None,
            "wifi_up": bool(wifi and wifi.up),
            "checked": round(now, 3), "passed": round(now, 3),
            "next_check": round(self.next_check, 3),
            "paused_until": round(self.limit.paused_until, 3) if self.limit.paused(now) else None,
            "since": round(self.since, 3), "since_wall": int(self.since_wall),
            "reapplied_hour": self.limit.recent(now),
            "invocation": self.invocation, "pid": os.getpid(),
        }
        self._publish()
        return state

    def _schedule(self, now, state, retry):
        if self.limit.paused(now):
            return self.limit.paused_until
        if retry:
            return now + RETRY[min(self.failures, len(RETRY)) - 1]
        if state == NO_WIFI:
            return now + RECHECK_NOCHIP
        return now + (RECHECK if now < self.calm_from else RECHECK_STABLE)

    def beat_due(self):
        """When status.json must be written again even without a pass."""
        return (self.report["checked"] if self.report else self.clock()) + RECHECK

    def beat(self, now):
        """The heartbeat: the same report, newly dated, so the app can tell
        a quiet service from a dead one."""
        if self.report:
            self.report["checked"] = round(now, 3)
            self.report["reapplied_hour"] = self.limit.recent(now)
            self._publish()

    def _publish(self):
        try:
            write_json(self.paths.status, self.report)
        except OSError as e:
            log_once("status", "cannot write %s: %s" % (self.paths.status, e), True)


# ----------------------------------------------------------- serve's timing
def link_messages(data):
    """(kind, ifindex, flags & (IFF_UP | IFF_LOWER_UP), operstate or None,
    wireless) for each RTM_NEWLINK/RTM_DELLINK in one read. wireless: it
    carries IFLA_WIRELESS (scan results and such from the WiFi driver)."""
    for kind, _flags, _seq, payload in split_msgs(data):
        if kind not in (RTM_NEWLINK, RTM_DELLINK) or len(payload) < IFINFO.size:
            continue
        _family, _type, index, flags, _change = IFINFO.unpack_from(payload)
        attrs = parse_attrs(payload[IFINFO.size:])
        oper = attrs.get(IFLA_OPERSTATE)
        yield (kind, index, flags & (IFF_UP | IFF_LOWER_UP), oper[0] if oper else None,
               IFLA_WIRELESS in attrs)


class Watch:
    """When serve() runs the next pass: at start; LINK_SETTLE s after the
    internal interface goes up, down or away (at most one such pass every
    EVENT_MIN_GAP s); and when the Keeper's next_check comes. In between,
    the Keeper's heartbeat."""

    def __init__(self, keeper):
        self.keeper = keeper
        self.started = False
        self.event_due = None
        self.last_pass = None
        self.links = {}             # ifindex -> (flags, operstate) last seen

    def poke(self, now):
        due = now + LINK_SETTLE
        if self.last_pass is not None:
            due = max(due, self.last_pass + EVENT_MIN_GAP)
        if self.event_due is None or due < self.event_due:
            self.event_due = due
        self.keeper.note_change(now)

    def heard(self, data, now):
        """Route messages from the kernel. Only the internal interface counts
        (any interface while there is none: it may come back with a new
        index), and only a change of up, lower-up or operstate, or its
        removal. Wireless events (scans every few minutes) do not."""
        wifi = self.keeper.wifi
        watched = wifi.ifindex if wifi else None
        for kind, index, flags, oper, wireless in link_messages(data):
            if watched is not None and index != watched:
                continue
            if kind == RTM_DELLINK:
                self.links.pop(index, None)
                self.poke(now)
            elif not wireless and self.links.get(index) != (flags, oper):
                self.links[index] = (flags, oper)
                self.poke(now)

    def due(self):
        if not self.started:
            return float("-inf")
        if self.event_due is None:
            return self.keeper.next_check
        return min(self.keeper.next_check, self.event_due)

    def wakeup(self):
        return min(self.due(), self.keeper.beat_due())

    def step(self, now):
        """Run what is due at `now`: a pass (returns its state) or the
        heartbeat (returns None)."""
        if now >= self.due():
            if not self.started:
                reason = "start"
            elif self.event_due is not None and now >= self.event_due:
                reason = "link change"
            else:
                reason = "periodic check"
            self.started, self.event_due, self.last_pass = True, None, now
            try:
                return self.keeper.ensure(reason)
            except Exception as e:      # a bug must not stop the service
                return self.keeper.crashed(e)
        if now >= self.keeper.beat_due():
            self.keeper.beat(now)
        return None


def route_socket():
    """Link events (RTMGRP_LINK), non-blocking. Needs no privileges."""
    s = socket.socket(getattr(socket, "AF_NETLINK", AF_NETLINK), socket.SOCK_RAW, NETLINK_ROUTE)
    try:
        s.bind((0, RTMGRP_LINK))
        s.setblocking(False)
    except OSError:
        s.close()
        raise
    return s


def run(watch, route, clock, select_fn=select.select, sleep=time.sleep):
    """serve()'s loop, until a pass finds OFF_MARK (returns OK)."""
    while True:
        if watch.step(clock()) == OFF:
            log("turned off: stopping (the chip's values were left as they are)")
            return OK
        timeout = max(0.0, watch.wakeup() - clock())
        if route is None:
            sleep(timeout)
            continue
        if not select_fn([route], [], [], timeout)[0]:
            continue
        while True:
            try:
                data = route.recv(65536)
            except BlockingIOError:
                break
            except OSError as e:
                if e.errno == errno.ENOBUFS:    # events were lost: look anyway
                    watch.poke(clock())
                    continue
                log("link events stopped (%s): checking every %d s" % (e, RECHECK), True)
                route.close()
                route = None
                break
            watch.heard(data, clock())


def has_net_admin(path=PROC_STATUS):
    """Is CAP_NET_ADMIN in this process's effective set?"""
    try:
        with open(path) as f:
            for line in f:
                if line.startswith("CapEff:"):
                    return bool(int(line.split()[1], 16) >> CAP_NET_ADMIN & 1)
    except (OSError, ValueError, IndexError):
        pass
    return False


def _euid():
    geteuid = getattr(os, "geteuid", None)
    return geteuid() if geteuid else -1


def serve(paths=PATHS, proc_status=PROC_STATUS, keeper=None, open_route=route_socket,
          clock=now_bt, select_fn=select.select, sleep=time.sleep):
    """airkeys-zero-coex.service. Refuses root (it needs only CAP_NET_ADMIN,
    which it must have). SIGTERM ends it at once without touching the chip,
    so a restart for an update never turns coexistence off in between."""
    if _euid() == 0:
        log("refusing to run as root: the unit runs it as airkeys-zero with CAP_NET_ADMIN", True)
        return FAILED
    if keeper is None:
        keeper = Keeper(paths=paths, clock=clock, invocation=os.environ.get("INVOCATION_ID"))
    if not has_net_admin(proc_status):
        keeper.refuse("no CAP_NET_ADMIN: cannot reach the WiFi chip")
        return FAILED
    try:
        route = open_route()
    except OSError as e:
        log("no link events (%s): checking every %d s" % (e, RECHECK), True)
        route = None

    def stop(signum, frame):
        raise _Stop()

    previous = signal.signal(signal.SIGTERM, stop)
    try:
        return run(Watch(keeper), route, clock, select_fn, sleep)
    except _Stop:
        log("stopping (the chip keeps its values)")
        return OK
    finally:
        signal.signal(signal.SIGTERM, previous)
        if route is not None:
            route.close()


# ------------------------------------------------------- the root actions
_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}


def _systemctl(args, run_fn, timeout=10):
    try:
        r = run_fn([SYSTEMCTL] + args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                   stdin=subprocess.DEVNULL, env=_ENV, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.decode("ascii", "replace").strip()


def unit_state(run_fn=subprocess.run, timeout=10):
    """"active", "activating", "inactive", "failed"... of the service, or
    "unknown". Any user may ask. timeout: s that systemctl may take (the
    app, which asks on its UI thread, gives it less)."""
    text = _systemctl(["is-active", UNIT], run_fn, timeout)
    return text if _UNIT_STATE.match(text) else "unknown"


def invocation_id(run_fn=subprocess.run):
    text = _systemctl(["show", "-p", "InvocationID", "--value", UNIT], run_fn)
    return text if _INVOCATION.match(text) else None


def check(sysfs=SYSFS):
    """OK if this has the CardputerZero's built-in WiFi chip, else NOT_INTERNAL."""
    if find_internal(sysfs) is None:
        log("no built-in CYW43439 WiFi interface: not the CardputerZero's chip", True)
        return NOT_INTERNAL
    return OK


def wait(paths=PATHS, timeout=WAIT, run_fn=subprocess.run, clock=time.monotonic,
         sleep=time.sleep, bt_clock=now_bt):
    """After the helper (re)started the service: its first report.
    OK: on (or already on by the chip's own settings). SAVED: it will apply
    when the WiFi is there and connected. FAILED: an error, the chip refused
    part of it while the WiFi was connected (the service tries again), or no
    report and the service is not running (it crashed at start)."""
    invocation = invocation_id(run_fn)
    started = bt_clock()
    deadline = clock() + timeout
    while True:
        s = read_status(paths.status)
        if s is not None:
            ours = (s.get("invocation") == invocation if invocation
                    else _number_or_none(s.get("passed")) and s["passed"] >= started)
            if ours and s["state"] == PARTIAL and s.get("wifi_up"):
                return FAILED       # connected, yet not all taken: nothing to wait for
            if ours and s["state"] in WAIT_RESULT:
                return WAIT_RESULT[s["state"]]
        if clock() >= deadline:
            break
        sleep(0.25)
    return SAVED if unit_state(run_fn) == "active" else FAILED


def _wrote_here(paths, boot, wifi):
    """Does this boot's report say the service wrote to this interface?
    ON, PARTIAL and WAITING only come once it saved a session (the chip's
    own values) and set what differed; SYSTEM means it left the chip alone,
    and the other states can be reported before any write."""
    s = read_status(paths.status)
    return (s is not None and s["boot_id"] == boot and s.get("ifindex") == wifi.ifindex
            and s["state"] in (ON, PARTIAL, WAITING))


def restore(sysfs=SYSFS, paths=PATHS, dcmd_factory=Dcmd):
    """Put the chip's own values back (coex-off, uninstall). With a session
    for this boot and interface: its values, the mode first, then each
    known param (going on after one fails). Without one (or a broken one):
    mode 0 alone, only if the chip has exactly TARGET and this boot's report
    says the service wrote to this interface (TARGET is also what a fixed
    NVRAM would have by itself). Otherwise the values are not ours, and are
    left alone.

    The params only stay when set while the WiFi is connected (set while it
    is not, the next connection brings back the last ones: AirKeys'), so
    then only the mode is set, which is what turns coexistence off (with
    mode 0 the params are not used).

    OK when they are back, or there was nothing to do; SAVED when the mode
    is back but params were left for the WiFi not being connected (keep the
    session: a later coex-on and coex-off still know the chip's own values;
    a restart brings them back anyway); FAILED when they are still AirKeys'
    or could not be read."""
    wifi = find_internal(sysfs)
    if wifi is None:
        log("no built-in WiFi interface: nothing to put back")
        return OK
    boot = boot_id(paths.boot_id)
    orig = load_session(paths.session, (boot, wifi.phy, wifi.ifindex))
    try:
        chip = dcmd_factory(wifi.ifindex)
    except OSError as e:
        log("cannot reach the WiFi chip: %s" % e, True)
        return FAILED
    try:
        now = read_values(chip)
        if orig is not None:
            want = orig
        elif now == TARGET and _wrote_here(paths, boot, wifi):
            want = (0, None, None)
        else:
            log("the chip's values are not AirKeys' (%s): left alone" % show(now))
            return OK
        plan = [(name, index, w) for (name, index), have, w in zip(VALUES, now, want)
                if w is not None and have != w]
        later = [p for p in plan if p[0] != "btc_mode" and not wifi.up]
        plan = [p for p in plan if p not in later]
        if not plan and not later:
            log("the chip already has its own values (%s)" % show(now))
            return OK
        for name, index, value in plan:         # VALUES order: the mode first
            try:
                chip.set(name, value, index)
            except OSError as e:
                log("could not set %s back: %s" % (name, e), True)
        after = read_values(chip) if plan else now
    except OSError as e:
        log("cannot reach the WiFi chip: %s" % e, True)
        return FAILED
    finally:
        chip.close()
    skipped = {(name, index) for name, index, _ in later}
    back = after[0] == want[0] and all(w is None or a is None or a == w or k in skipped
                                       for a, w, k in zip(after[1:], want[1:], VALUES[1:]))
    if back and later:
        log("coexistence off (%s); the chip's other own values come back when the "
            "CardputerZero restarts (the WiFi is not connected)" % show(after))
        return SAVED
    if back:
        log("the chip's own values are back (%s)" % show(after))
        return OK
    log("the chip still has %s" % show(after), True)
    return FAILED


# ---------------------------------------------------- for the app and logs
def view(sysfs=SYSFS, paths=PATHS, clock=now_bt, unit=unit_state):
    """What the app's menu row (Menu > Connection) shows: one of VIEWS.
    absent   no built-in chip (and nothing recent from the service about one)
    off      the user turned it off (OFF_MARK)
    on       the service reports on
    waiting  it applies when the WiFi connects (partial, waiting, no_wifi,
             radio_down), or the service is starting
    system   the chip already had it on: AirKeys leaves it alone
    pending  not in effect: an error, the chip refusing part of it while
             the WiFi is connected (partial with wifi_up), a stale report,
             or a service that is not running
    unit() (systemctl is-active) is only asked when there is no report."""
    chip = find_internal(sysfs)
    if os.path.lexists(paths.off_mark):
        return "off" if chip else "absent"
    s = read_status(paths.status)
    if s is not None and s["boot_id"] != boot_id(paths.boot_id):
        s = None                # from before a reboot (/run is new each boot, but still)
    now = clock()
    fresh = s is not None and not stale(s, now)
    if chip is None:
        return "waiting" if fresh and s["state"] != NO_WIFI else "absent"
    if s is None:
        if now < BOOT_GRACE or unit() in ("active", "activating", "reloading"):
            return "waiting"
        return "pending"
    if not fresh:
        return "pending"
    if s["state"] == PARTIAL and s.get("wifi_up"):
        return "pending"        # connected, and still not all taken: it keeps trying
    return {ON: "on", SYSTEM: "system", ERROR: "pending"}.get(s["state"], "waiting")


def _hhmm(epoch):
    return time.strftime("%H:%M", time.localtime(epoch))


def describe(sysfs=SYSFS, paths=PATHS, clock=now_bt):
    """One short line for logs and "coex-status", e.g. "on since 21:04
    (1/30000/20000)". Never raises."""
    try:
        if os.path.lexists(paths.off_mark):
            return "off"
        s = read_status(paths.status)
        now = clock()
        if s is None or s["boot_id"] != boot_id(paths.boot_id):
            return "pending (no report yet)" if find_internal(sysfs) else "n/a"
        if stale(s, now):
            return "pending (no report for %d s)" % max(0, now - s["checked"])
        state, why, values = s["state"], s.get("why") or "", show(s.get("values"))
        if state == ON:
            text = "on since %s (%s)" % (_hhmm(s.get("since_wall") or 0), values)
            n = s.get("reapplied_hour")
            if _number_or_none(n) and n > 1:
                text += ", set %dx in the last hour" % n
            return text
        if state == SYSTEM:
            return "on by the chip's own settings (%s)" % values
        if state == PARTIAL:
            return "mode on, rest pending: %s (%s)" % (why, values)
        if state == ERROR:
            return "error: %s (%s)" % (why, values)
        return "waiting: %s" % why
    except Exception:       # for log lines: never worth a crash
        return "n/a"


def status():
    """"coex-status": one line, for any user."""
    print("WiFi/BT coexistence: " + describe(), flush=True)
    return OK


# --------------------------------------------------------------------- main
def _with_alarm(seconds, fn):
    """fn() with a deadline: a root action must never hang the helper (and
    its lock) or dpkg, whatever the chip or the files do."""
    alarm, sigalrm = getattr(signal, "alarm", None), getattr(signal, "SIGALRM", None)
    if alarm is None or sigalrm is None:
        return fn()

    def expired(signum, frame):
        raise _Expired()

    previous = signal.signal(sigalrm, expired)
    alarm(seconds)
    try:
        return fn()
    except _Expired:
        log("gave up after %d s" % seconds, True)
        return FAILED
    finally:
        alarm(0)
        signal.signal(sigalrm, previous)


ACTIONS = {"check": check, "wait": wait, "restore": restore, "status": status}
ROOT_ONLY = ("wait", "restore")


def main(argv):
    """argv is exactly one word: serve (the service, never as root), check,
    wait, restore (root) or status. Nothing else is read from it."""
    argv = list(argv)
    if len(argv) != 1 or argv[0] not in ("serve",) + tuple(ACTIONS):
        print("usage: airkeys-zero-coex serve | btcoex check|wait|restore|status", file=sys.stderr)
        return USAGE
    action = argv[0]
    if action == "serve":
        return serve()
    if action in ROOT_ONLY and _euid() != 0:
        log("run it as root (sudo)", True)
        return FAILED
    return _with_alarm(ALARM, ACTIONS[action])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
