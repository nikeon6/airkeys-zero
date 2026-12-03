"""WiFi/Bluetooth coexistence (btcoex): the netlink bytes, the allowlist, how
the built-in chip is found in sysfs, the service's passes and timing, and the
root actions. Everything runs against fakes: a FakeChip behind Dcmd's
interface, a FakeNetlink socket that answers like the kernel, a sysfs tree in
a temporary directory (with real symlinks where the system allows them) and
fake clocks. Nothing here opens a netlink socket or touches a real chip, and
it all runs on Windows too."""

import ast
import errno
import importlib.util
import json
import os
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys import btcoex  # noqa: E402

SOURCE = os.path.join(os.path.dirname(__file__), "..", "airkeys", "btcoex.py")
BOOT = "12345678-9abc-def0-1234-56789abcdef0"
OTHER_BOOT = "00000000-0000-0000-0000-000000000000"
STOCK = (0, 15000, 45000)       # the CardputerZero's NVRAM values
TARGET = (1, 30000, 20000)
INVOCATION = "0123456789abcdef0123456789abcdef"

# The DCMD buffers the hardware-tested tool (btc.py, through "iw dev wlan0
# vendor recvbin 0x001018 0x1 -") sends for its six operations, copied from
# its output: struct.pack("<IiIII", cmd, len(data), 20, set, 0) + data, a
# GET's data padded to 16 bytes.
GOLDEN = {
    ("btc_mode", None, None): "06010000100000001400000000000000000000006274635f6d6f64650000000000000000",
    ("btc_params", 1, None): "06010000100000001400000000000000000000006274635f706172616d73000100000000",
    ("btc_params", 8, None): "06010000100000001400000000000000000000006274635f706172616d73000800000000",
    ("btc_params", 1, 30000): "07010000130000001400000001000000000000006274635f706172616d73000100000030750000",
    ("btc_params", 8, 20000): "07010000130000001400000001000000000000006274635f706172616d730008000000204e0000",
    ("btc_mode", None, 1): "070100000d0000001400000001000000000000006274635f6d6f64650001000000",
}

# The CardputerZero's own wlan0, as measured on the device (spec section 1).
DEVPATH = "devices/platform/soc/3f300000.mmcnr/mmc_host/mmc1/mmc1:0001/mmc1:0001:1"
DEVPATH2 = "devices/platform/soc/3f300000.mmcnr/mmc_host/mmc2/mmc2:0001/mmc2:0001:1"
USBPATH = "devices/platform/scb/fd500000.pcie/pci0000:00/0000:00:00.0/0000:01:00.0/usb1/1-1/1-1:1.0"
PCIPATH = "devices/platform/scb/fd500000.pcie/pci0000:00/0000:00:00.0/0000:01:00.0"


class Clock:
    """A boot clock the tests move by hand."""

    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Quiet(unittest.TestCase):
    """Collects btcoex's log lines instead of printing them."""

    def setUp(self):
        self.lines = []
        for patcher in (mock.patch.object(btcoex, "log", lambda text, problem=False:
                                          self.lines.append(("!" if problem else "") + text)),
                        mock.patch.object(btcoex, "_said", set())):
            patcher.start()
            self.addCleanup(patcher.stop)

    def logged(self, part):
        return [line for line in self.lines if part in line]


# ------------------------------------------------------------------- fakes
class FakeChip:
    """The chip behind Dcmd's interface (get/set/close). Every call is
    checked against btcoex's own allowlist first, so a Keeper that asked for
    anything else would fail here. Knobs: refuse_get/refuse_set (EBADE),
    stuck (SET answers ok but nothing changes), error (raised by any call),
    hooks run before each get/set."""

    def __init__(self, values=STOCK):
        self.values = dict(zip(btcoex.VALUES, values))
        self.ops, self.opened, self.closed = [], [], 0
        self.refuse_get, self.refuse_set, self.stuck = set(), set(), set()
        self.error = self.open_error = None
        self.before_get = self.before_set = None

    def factory(self, ifindex):
        self.opened.append(ifindex)
        if self.open_error:
            raise self.open_error
        return self

    def now(self):
        return tuple(self.values[k] for k in btcoex.VALUES)

    def get(self, name, index=None):
        btcoex.vendor_data(name, index)
        if self.before_get:
            self.before_get()
        self.ops.append(("get", name, index))
        if self.error:
            raise self.error
        if (name, index) in self.refuse_get:
            raise btcoex.Refused(btcoex.EBADE, "refused")
        return self.values[(name, index)]

    def set(self, name, value, index=None):
        btcoex.vendor_data(name, index, value)
        if self.before_set:
            self.before_set()
        self.ops.append(("set", name, index, value))
        if self.error:
            raise self.error
        if (name, index) in self.refuse_set:
            raise btcoex.Refused(btcoex.EBADE, "refused")
        if (name, index) not in self.stuck:
            self.values[(name, index)] = value

    def close(self):
        self.closed += 1

    def sets(self):
        return [op[1:] for op in self.ops if op[0] == "set"]


def nlmsg(kind, seq, payload, flags=0, port=4242):
    return struct.pack("<IHHII", 16 + len(payload), kind, flags, seq, port) + payload


def ack(seq, request=b"", code=0):
    return nlmsg(btcoex.NLMSG_ERROR, seq, struct.pack("<i", -code) + request[:16], flags=0x100)


class FakeNetlink:
    """A NETLINK_GENERIC socket answering like the kernel: nl80211's family
    id, and brcmfmac's DCMD replies read from a FakeChip. errors maps an
    operation (("family",), ("get", name, index), ("set", name, index)) to
    the errno its reply carries. before: raw (data, sender) to deliver
    ahead of the real answers."""

    FAMILY = 0x1C

    def __init__(self, chip=None):
        self.chip = chip or FakeChip()
        self.sent, self.inbox, self.timeouts = [], [], []
        self.errors, self.before = {}, []
        self.closed = False
        self.answer = True

    def settimeout(self, seconds):
        self.timeouts.append(seconds)

    def recvfrom(self, size):
        if not self.inbox:
            raise socket.timeout("timed out")
        return self.inbox.pop(0)

    def close(self):
        self.closed = True

    def vendor_sends(self):
        return [m for m in self.sent if struct.unpack_from("<H", m, 4)[0] == self.FAMILY]

    def send(self, data):
        self.sent.append(bytes(data))
        size, kind, flags, seq, port = struct.unpack_from("<IHHII", data)
        assert size == len(data) and flags == 5, (size, len(data), flags)
        self.inbox.extend(self.before)
        self.before = []
        if not self.answer:
            return
        attrs = btcoex.parse_attrs(data[20:])
        if kind == btcoex.GENL_ID_CTRL:
            assert data[16] == btcoex.CTRL_CMD_GETFAMILY and attrs[2] == b"nl80211\0"
            self._reply(seq, data, ("family",), lambda: struct.pack("<BBH", 1, 2, 0)
                        + btcoex.nla(1, struct.pack("<H", self.FAMILY)) + btcoex.nla(2, b"nl80211\0"))
            return
        assert kind == self.FAMILY and data[16] == btcoex.NL80211_CMD_VENDOR
        vdata = attrs[btcoex.NL80211_ATTR_VENDOR_DATA]
        cmd, length, offset, setting, _magic = btcoex.DCMD_HDR.unpack_from(vdata)
        buf = vdata[offset:]
        name = buf.split(b"\0")[0].decode()
        rest = buf[len(name) + 1:]
        index = struct.unpack_from("<I", rest)[0] if name == "btc_params" else None
        if setting:
            value = struct.unpack_from("<I", rest, 4 if index is not None else 0)[0]
            self._reply(seq, data, ("set", name, index),
                        lambda: self.chip.set(name, value, index) or b"")
        else:
            def body():
                fw = struct.pack("<I", self.chip.get(name, index)) + buf[4:]
                inner = btcoex.nla(2, fw) + btcoex.nla(1, struct.pack("<H", len(fw)))
                return (struct.pack("<BBH", 103, 1, 0) + btcoex.nla(1, struct.pack("<I", 0))
                        + btcoex.nla(197, inner))
            self._reply(seq, data, ("get", name, index), body)

    def _reply(self, seq, request, op, body):
        code = self.errors.get(op)
        if code:
            self.inbox.append((ack(seq, request, code), (0, 0)))
            return
        payload = body()
        if payload:
            self.inbox.append((nlmsg(self.FAMILY if op[0] != "family" else 0x10, seq, payload), (0, 0)))
        self.inbox.append((ack(seq, request), (0, 0)))


def can_symlink(where):
    probe = os.path.join(where, ".probe")
    try:
        os.symlink("target", probe)
    except (OSError, NotImplementedError, AttributeError):
        return False
    os.remove(probe)
    return True


class TreeSysfs(btcoex.Sysfs):
    """btcoex.Sysfs on a SysTree. Where the system cannot make symlinks
    (Windows without developer mode) a link is a plain file holding the
    link's text, read here the way os.readlink would return it."""

    def readlink(self, *parts):
        path = self._path(parts)
        if os.path.isfile(path) and not os.path.islink(path):
            with open(path) as f:
                return f.read().strip()
        return super().readlink(*parts)


class SysTree:
    """A /sys shaped like the kernel's, in a temporary directory: network
    interfaces under class/net, each with its device's driver and bus links,
    vendor/device ids, phy80211, ifindex, type and operstate."""

    def __init__(self):
        self.root = tempfile.mkdtemp()
        self.links = can_symlink(self.root)
        self.nets = {}
        os.makedirs(os.path.join(self.root, "class", "net"))
        self.sysfs = TreeSysfs(self.root)

    def cleanup(self):
        shutil.rmtree(self.root, True)

    def _write(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text + "\n")

    def _link(self, path, target):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if os.path.lexists(path):
            return
        if self.links:
            os.symlink(target, path)
        else:
            self._write(path, target)

    def add(self, name="wlan0", ifindex=2, phy=0, ids=("0x04b4", "0xbd3d"), driver="brcmfmac",
            bus="sdio", devpath=DEVPATH, operstate="up", kind="1", wireless=True):
        if self.links:
            dev = os.path.join(self.root, *devpath.split("/"))
            up = "/".join([".."] * (devpath.count("/") + 1))
            self._link(os.path.join(dev, "driver"), "%s/bus/%s/drivers/%s" % (up, bus, driver))
            self._link(os.path.join(dev, "subsystem"), "%s/bus/%s" % (up, bus))
            os.makedirs(os.path.join(self.root, "bus", bus, "drivers", driver), exist_ok=True)
            net = os.path.join(dev, "net", name)
            self._link(os.path.join(net, "device"), "../../../" + devpath.rsplit("/", 1)[-1])
            if wireless:
                self._write(os.path.join(dev, "ieee80211", "phy%d" % phy, "index"), str(phy))
                self._link(os.path.join(net, "phy80211"), "../../ieee80211/phy%d" % phy)
            self._link(os.path.join(self.root, "class", "net", name), "../../%s/net/%s" % (devpath, name))
        else:
            net = os.path.join(self.root, "class", "net", name)
            dev = os.path.join(net, "device")
            up = "/".join([".."] * (devpath.count("/") + 1))
            self._write(os.path.join(dev, "driver"), "%s/bus/%s/drivers/%s" % (up, bus, driver))
            self._write(os.path.join(dev, "subsystem"), "%s/bus/%s" % (up, bus))
            if wireless:
                self._write(os.path.join(net, "phy80211", "index"), str(phy))
        if ids:
            self._write(os.path.join(dev, "vendor"), ids[0])
            self._write(os.path.join(dev, "device"), ids[1])
        for attr, value in (("ifindex", str(ifindex)), ("type", kind), ("operstate", operstate)):
            self._write(os.path.join(net, attr), value)
        self.nets[name] = net
        return self

    def set(self, name, attr, value):
        self._write(os.path.join(self.nets[name], attr), value)

    def remove(self, name):
        link = os.path.join(self.root, "class", "net", name)
        if os.path.islink(link):
            os.remove(link)
        shutil.rmtree(self.nets.pop(name), True)


class TreeTest(Quiet):
    def setUp(self):
        super().setUp()
        self.tree = SysTree()
        self.addCleanup(self.tree.cleanup)

    def find(self):
        return btcoex.find_internal(self.tree.sysfs)


def make_paths(base):
    os.makedirs(os.path.join(base, "run"), exist_ok=True)
    os.makedirs(os.path.join(base, "etc"), exist_ok=True)
    with open(os.path.join(base, "boot_id"), "w") as f:
        f.write(BOOT + "\n")
    return btcoex.Paths(os.path.join(base, "etc", "coex-off"), os.path.join(base, "run", "session.json"),
                        os.path.join(base, "run", "status.json"), os.path.join(base, "run", "limit.json"),
                        os.path.join(base, "boot_id"))


class KeeperBase(TreeTest):
    """The CardputerZero's wlan0 (connected) and its chip with the stock values."""

    def setUp(self):
        super().setUp()
        self.tree.add()
        self.paths = make_paths(os.path.join(self.tree.root, "state"))
        self.chip = FakeChip()
        self.clock = Clock()

    def keeper(self, **kw):
        return btcoex.Keeper(self.chip.factory, self.tree.sysfs, self.clock, self.paths,
                             wall=lambda: 1767470640, invocation=INVOCATION, **kw)

    def status(self):
        with open(self.paths.status) as f:
            return json.load(f)

    def session(self):
        with open(self.paths.session) as f:
            return json.load(f)

    def turn_off(self):
        with open(self.paths.off_mark, "w") as f:
            f.write("# off\n")


# ----------------------------------------------------------- netlink bytes
class WireTest(unittest.TestCase):
    def test_golden_vendor_data(self):
        for (name, index, value), golden in GOLDEN.items():
            self.assertEqual(btcoex.vendor_data(name, index, value).hex(), golden, (name, index, value))

    def test_vendor_request_layout(self):
        data = btcoex.vendor_data("btc_params", 8)
        msg = btcoex.vendor_request(0x1C, 7, 2, data)
        size, kind, flags, seq, port = struct.unpack_from("<IHHII", msg)
        self.assertEqual((size, kind, flags, seq, port), (len(msg), 0x1C, 0x5, 7, 0))
        self.assertEqual(struct.unpack_from("<BBH", msg, 16), (103, 0, 0))
        attrs, types, i = {}, [], 20
        while i < len(msg):
            length, atype = struct.unpack_from("<HH", msg, i)
            self.assertFalse(atype & 0x8000, "no NLA_F_NESTED")
            types.append(atype)
            attrs[atype] = msg[i + 4:i + length]
            i += (length + 3) & ~3
        self.assertEqual(i, len(msg))
        self.assertEqual(types, [3, 195, 196, 197])
        self.assertEqual(attrs[3], struct.pack("<I", 2))
        self.assertEqual(attrs[195], struct.pack("<I", 0x001018))
        self.assertEqual(attrs[196], struct.pack("<I", 1))
        self.assertEqual(attrs[197], data)
        self.assertEqual(len(msg) % 4, 0)

    def test_padding(self):
        self.assertEqual(btcoex.nla(197, b"\x01\x02\x03"), b"\x07\x00\xc5\x00\x01\x02\x03\x00")
        self.assertEqual(len(btcoex.vendor_request(1, 1, 2, btcoex.vendor_data("btc_mode", None, 1))) % 4, 0)

    def test_getfamily(self):
        msg = btcoex.genl_msg(btcoex.GENL_ID_CTRL, btcoex.CTRL_CMD_GETFAMILY, 1,
                              btcoex.nla(2, b"nl80211\0"), version=1)
        self.assertEqual(struct.unpack_from("<IHHII", msg)[1:3], (0x10, 5))
        self.assertEqual(struct.unpack_from("<BBH", msg, 16), (3, 1, 0))
        self.assertEqual(btcoex.parse_attrs(msg[20:]), {2: b"nl80211\0"})

    def test_parse_attrs_masks_flags_and_stops_at_garbage(self):
        nested = struct.pack("<HH", 8, 197 | 0x8000) + b"abcd"
        self.assertEqual(btcoex.parse_attrs(nested), {197: b"abcd"})
        self.assertEqual(btcoex.parse_attrs(b"\x02\x00\x01\x00rest"), {})      # length < 4
        self.assertEqual(btcoex.parse_attrs(b"\xff\x00\x01\x00ab"), {})        # past the end
        self.assertEqual(list(btcoex.split_msgs(b"\x05\x00\x00\x00" + bytes(12))), [])

    def test_wire_errors(self):
        self.assertIsInstance(btcoex.wire_error(1), PermissionError)
        self.assertIsInstance(btcoex.wire_error(1), btcoex.NoCapability)
        refused = btcoex.wire_error(52)
        self.assertIsInstance(refused, btcoex.Refused)
        self.assertEqual(refused.errno, 52)
        for code in (2, 19, 100):
            self.assertIsInstance(btcoex.wire_error(code), btcoex.NoDevice, code)
        for code in (5, 95, 110, 22):
            e = btcoex.wire_error(code)
            self.assertIsInstance(e, OSError)
            self.assertNotIsInstance(e, (btcoex.Refused, btcoex.NoDevice, PermissionError))

    def test_ebade_needs_no_errno_ebade(self):
        with without(errno, "EBADE", "ENETDOWN"):
            self.assertIsInstance(btcoex.wire_error(52), btcoex.Refused)
            self.assertIsInstance(btcoex.wire_error(100), btcoex.NoDevice)


class AllowlistTest(unittest.TestCase):
    def test_refused_before_anything_is_built(self):
        for name, index, value in (("btc_mode", 1, None), ("btc_params", 2, None), ("btc_params", None, None),
                                   ("btc_params", 0, None), ("mpc", None, None), ("btc_mode\0x", None, None),
                                   ("btc_flags", None, 1), ("btc_mode", None, 2), ("btc_mode", None, -1),
                                   ("btc_params", 1, 500), ("btc_params", 8, 70000), ("btc_params", 1, 999),
                                   ("btc_params", 8, 65536), ("btc_mode", None, True), ("btc_mode", None, 1.0),
                                   ("btc_params", True, None), ("btc_params", 1, "30000"),
                                   (b"btc_mode", None, None), (["btc_mode"], None, None)):
            with self.assertRaises(ValueError, msg=(name, index, value)):
                btcoex.vendor_data(name, index, value)

    def test_edges_allowed(self):
        for name, index, value in (("btc_mode", None, 0), ("btc_mode", None, 1), ("btc_params", 1, 1000),
                                   ("btc_params", 8, 65535)):
            btcoex.vendor_data(name, index, value)

    def test_dcmd_sends_nothing_for_a_refused_request(self):
        sock = FakeNetlink()
        d = btcoex.Dcmd(2, sock=sock)
        sent = len(sock.sent)
        for call in (lambda: d.get("btc_params", 2), lambda: d.get("wsec"), lambda: d.set("btc_mode", 2),
                     lambda: d.set("btc_params", 500, 1), lambda: d.set("btc_params", 70000, 8),
                     lambda: d.set("btc_params", 30000, 3)):
            with self.assertRaises(ValueError):
                call()
        self.assertEqual(len(sock.sent), sent)
        self.assertEqual(sock.chip.sets(), [])

    def test_bad_ifindex(self):
        for bad in (0, -1, "2", None, True, 2.0):
            with self.assertRaises(ValueError):
                btcoex.Dcmd(bad, sock=FakeNetlink())

    def test_the_class_has_only_get_set_close(self):
        public = {n for n in vars(btcoex.Dcmd) if not n.startswith("_")}
        self.assertEqual(public, {"get", "set", "close"})


class DcmdTest(unittest.TestCase):
    def setUp(self):
        self.sock = FakeNetlink(FakeChip(STOCK))

    def dcmd(self):
        return btcoex.Dcmd(2, sock=self.sock)

    def test_get_and_set(self):
        d = self.dcmd()
        self.assertEqual(d.family, FakeNetlink.FAMILY)
        self.assertEqual(btcoex.read_values(d), STOCK)
        d.set("btc_params", 30000, 1)
        d.set("btc_params", 20000, 8)
        d.set("btc_mode", 1)
        self.assertEqual(btcoex.read_values(d), TARGET)
        # What went out is exactly btc.py's bytes, wrapped for nl80211.
        vendor = [btcoex.parse_attrs(m[20:])[197].hex() for m in self.sock.vendor_sends()]
        self.assertEqual(vendor[3:6], [GOLDEN[("btc_params", 1, 30000)], GOLDEN[("btc_params", 8, 20000)],
                                       GOLDEN[("btc_mode", None, 1)]])
        self.assertEqual(vendor[:3], [GOLDEN[("btc_mode", None, None)], GOLDEN[("btc_params", 1, None)],
                                      GOLDEN[("btc_params", 8, None)]])
        seqs = [struct.unpack_from("<I", m, 8)[0] for m in self.sock.sent]
        self.assertEqual(len(set(seqs)), len(seqs))
        self.assertTrue(all(0 < t <= btcoex.DCMD_TIMEOUT for t in self.sock.timeouts))
        d.close()
        self.assertTrue(self.sock.closed)

    def test_other_port_and_other_seq_ignored(self):
        d = self.dcmd()
        seq = d.seq + 1
        reply = struct.pack("<BBH", 103, 1, 0) + btcoex.nla(197, btcoex.nla(2, struct.pack("<I", 7)))
        self.sock.before = [
            (nlmsg(0x1C, seq, reply) + ack(seq), (31337, 0)),        # not from the kernel
            (nlmsg(0x1C, seq + 50, reply) + ack(seq + 50), (0, 0)),  # another request
            (b"\x00garbage" * 3, (0, 0)),
        ]
        self.assertEqual(d.get("btc_params", 8), 45000)

    def test_two_messages_in_one_read(self):
        d = self.dcmd()
        self.sock.answer = False
        seq = d.seq + 1
        reply = struct.pack("<BBH", 103, 1, 0) + btcoex.nla(197, btcoex.nla(2, struct.pack("<I", 9)) +
                                                           btcoex.nla(1, b"\x04\x00"))
        self.sock.before = [(nlmsg(0x1C, seq, reply) + ack(seq), (0, 0))]
        self.assertEqual(d.get("btc_mode"), 9)

    def test_no_value_in_the_reply(self):
        d = self.dcmd()
        self.sock.answer = False
        seq = d.seq + 1
        short = struct.pack("<BBH", 103, 1, 0) + btcoex.nla(197, btcoex.nla(2, b"\x01\x00"))
        self.sock.before = [(nlmsg(0x1C, seq, short), (0, 0)), (ack(seq), (0, 0))]
        with self.assertRaises(OSError) as cm:
            d.get("btc_mode")
        self.assertEqual(cm.exception.errno, errno.EIO)

    def test_truncated_error_reply(self):
        d = self.dcmd()
        self.sock.answer = False
        seq = d.seq + 1
        self.sock.before = [(nlmsg(btcoex.NLMSG_ERROR, seq, b"\x01\x00"), (0, 0))]
        with self.assertRaises(OSError):
            d.get("btc_mode")

    def test_errors(self):
        d = self.dcmd()
        for code, kind in ((1, btcoex.NoCapability), (52, btcoex.Refused), (19, btcoex.NoDevice),
                           (100, btcoex.NoDevice), (95, OSError), (5, OSError)):
            self.sock.errors = {("get", "btc_params", 1): code, ("set", "btc_mode", None): code}
            with self.assertRaises(kind):
                d.get("btc_params", 1)
            with self.assertRaises(kind):
                d.set("btc_mode", 1)
        self.assertEqual(self.sock.chip.now(), STOCK)

    def test_timeout(self):
        d = self.dcmd()
        self.sock.answer = False
        with self.assertRaises(socket.timeout):
            d.get("btc_mode")

    def test_deadline_with_only_noise(self):
        clock = Clock()
        sock = FakeNetlink()
        d = btcoex.Dcmd(2, sock=sock, clock=clock)
        sock.answer = False

        def noise(size):
            clock.sleep(0.5)
            return nlmsg(0x1C, 999, b"\0" * 4), (0, 0)

        sock.recvfrom = noise
        with self.assertRaises(socket.timeout):
            d.get("btc_mode")
        self.assertLessEqual(clock.now - 1000, btcoex.DCMD_TIMEOUT + 0.5)

    def test_no_nl80211(self):
        sock = FakeNetlink()
        sock.errors[("family",)] = 2
        with self.assertRaises(btcoex.NoDevice):
            btcoex.Dcmd(2, sock=sock)
        self.assertTrue(sock.closed)


# ------------------------------------------------------------------- sysfs
class FindInternalTest(TreeTest):
    def test_the_cardputer_zero(self):
        self.tree.add()
        self.assertEqual(self.find(), btcoex.Wifi("wlan0", 2, 0, True))
        self.assertEqual(self.lines, [])

    def test_broadcom_ids_too(self):
        self.tree.add(ids=("0x02d0", "0xa9af"), operstate="dormant")
        self.assertEqual(self.find(), btcoex.Wifi("wlan0", 2, 0, False))

    def test_up_only_when_operstate_up(self):
        self.tree.add(operstate="down")
        for state, up in (("dormant", False), ("down", False), ("unknown", False), ("up", True)):
            self.tree.set("wlan0", "operstate", state)
            self.assertEqual(self.find().up, up, state)

    def test_not_the_built_in_chip(self):
        cases = {
            "usb": dict(driver="rtw88_8822bu", bus="usb", devpath=USBPATH, ids=None),
            "pcie": dict(driver="brcmfmac", bus="pci", devpath=PCIPATH, ids=("0x14e4", "0x43a0")),
            "zero2w": dict(ids=("0x02d0", "0xa9a6")),       # a 43436s (Pi Zero 2 W)
            "43455": dict(ids=("0x02d0", "0xa9bf")),
            "bcmdhd": dict(driver="bcmdhd"),
            "nophy": dict(wireless=False),
            "notether": dict(kind="801"),
            "badids": dict(ids=("brcm", "0xbd3d")),
        }
        for label, kw in cases.items():
            tree = SysTree()
            try:
                tree.add(**kw)
                self.assertIsNone(btcoex.find_internal(tree.sysfs), label)
            finally:
                tree.cleanup()

    def test_unknown_id_logged_once(self):
        self.tree.add(ids=("0x04b4", "0xbd3e"))
        self.assertIsNone(self.find())
        self.assertIsNone(self.find())
        self.assertEqual(self.lines, ["brcmfmac on SDIO found but unknown id 0x04b4/0xbd3e (wlan0)"])

    def test_bad_names_skipped(self):
        for name in ("a b", "x" * 16, ".hidden"):
            tree = SysTree()
            try:
                tree.add(name=name)
                self.assertIsNone(btcoex.find_internal(tree.sysfs), name)
            finally:
                tree.cleanup()

    def test_bad_numbers(self):
        for attr, value in (("ifindex", "two"), ("ifindex", "-2"), ("ifindex", "0"), ("ifindex", "")):
            self.tree.add()
            self.tree.set("wlan0", attr, value)
            self.assertIsNone(self.find(), (attr, value))

    def test_two_interfaces_on_one_phy(self):
        self.tree.add(name="wlan0", ifindex=5)
        self.tree.add(name="uap0", ifindex=4)
        self.tree.add(name="eth0", ifindex=1, wireless=False, driver="smsc95xx", bus="usb",
                      devpath=USBPATH, ids=None)
        self.assertEqual(self.find(), btcoex.Wifi("uap0", 4, 0, True))

    def test_two_phys(self):
        self.tree.add(name="wlan0", ifindex=2)
        self.tree.add(name="wlan1", ifindex=3, phy=1, devpath=DEVPATH2)
        self.assertIsNone(self.find())

    def test_no_net_class(self):
        self.assertIsNone(btcoex.find_internal(os.path.join(self.tree.root, "nowhere")))
        self.assertIsNone(self.find())

    def test_path_string(self):
        self.tree.add()
        if self.tree.links:
            self.assertEqual(btcoex.find_internal(self.tree.root), btcoex.Wifi("wlan0", 2, 0, True))

    def test_new_ifindex_after_a_firmware_reload(self):
        self.tree.add()
        self.tree.remove("wlan0")
        self.assertIsNone(self.find())
        self.tree.add(ifindex=3)
        self.assertEqual(self.find().ifindex, 3)


# ------------------------------------------------------------------- files
class FilesTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def path(self, name):
        return os.path.join(self.dir, name)

    def put(self, name, data):
        with open(self.path(name), "wb") as f:
            f.write(data)
        return self.path(name)

    def test_write_then_read(self):
        p = self.path("status.json")
        btcoex.write_json(p, {"a": 1})
        btcoex.write_json(p, {"a": 2, "b": [None, 3]})
        self.assertEqual(btcoex.read_json(p), {"a": 2, "b": [None, 3]})
        self.assertEqual(os.listdir(self.dir), ["status.json"])     # no .new left behind

    @unittest.skipUnless(os.name == "posix", "POSIX modes")
    def test_mode_0644(self):
        old = os.umask(0o077)
        try:
            p = self.path("status.json")
            btcoex.write_json(p, {"a": 1})
        finally:
            os.umask(old)
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o644)

    def test_tolerant_read(self):
        self.assertIsNone(btcoex.read_json(self.path("missing")))
        self.assertIsNone(btcoex.read_json(self.put("list", b"[1, 2]")))
        self.assertIsNone(btcoex.read_json(self.put("garbage", b"{not json")))
        self.assertIsNone(btcoex.read_json(self.put("binary", b"\xff\xfe{}")))
        self.assertIsNone(btcoex.read_json(self.put("big", b'{"a": "' + b"x" * 5000 + b'"}')))
        self.assertIsNone(btcoex.read_json(self.dir))
        self.assertEqual(btcoex.read_json(self.put("ok", b'{"a": "' + b"x" * 4000 + b'"}'))["a"], "x" * 4000)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs FIFOs")
    def test_fifo_does_not_block(self):
        p = self.path("session.json")
        os.mkfifo(p)
        started = time.monotonic()
        self.assertIsNone(btcoex.read_json(p))
        self.assertLess(time.monotonic() - started, 2)

    @unittest.skipUnless(os.name == "posix", "needs symlinks")
    def test_symlink_not_followed(self):
        target = self.put("real", b'{"v": 1}')
        os.symlink(target, self.path("link"))
        self.assertIsNone(btcoex.read_json(self.path("link")))

    @unittest.skipUnless(os.name == "posix", "needs symlinks")
    def test_write_refuses_a_planted_link(self):
        target = self.put("elsewhere", b"keep")
        os.symlink(target, self.path("status.json.new"))
        with self.assertRaises(OSError):
            btcoex.write_json(self.path("status.json"), {"a": 1})
        with open(target, "rb") as f:
            self.assertEqual(f.read(), b"keep")

    def test_boot_id(self):
        self.assertEqual(btcoex.boot_id(self.put("b", (BOOT + "\n").encode())), BOOT)
        self.assertEqual(btcoex.boot_id(self.put("c", b"../../etc\n")), "unknown")
        self.assertEqual(btcoex.boot_id(self.path("missing")), "unknown")

    def test_session(self):
        p = self.path("session.json")
        key = (BOOT, 0, 2)
        btcoex.save_session(p, key, STOCK)
        self.assertEqual(btcoex.read_json(p), {"v": 1, "key": [BOOT, 0, 2], "orig": [0, 15000, 45000]})
        self.assertEqual(btcoex.load_session(p, key), STOCK)
        self.assertIsNone(btcoex.load_session(p, (BOOT, 0, 3)))
        self.assertIsNone(btcoex.load_session(p, (OTHER_BOOT, 0, 2)))
        btcoex.save_session(p, key, (0, None, 500))         # unknown / not settable back
        self.assertEqual(btcoex.load_session(p, key), (0, None, None))

    def test_session_tampered(self):
        p = self.path("session.json")
        key = [BOOT, 0, 2]
        for orig in ([5, 15000, 45000], [0, 15000], [0, 70000, 45000], [0, "1", 2000], [True, 15000, 45000],
                     "x", None, [0, 999, 45000]):
            with open(p, "w") as f:
                json.dump({"v": 1, "key": key, "orig": orig}, f)
            self.assertIsNone(btcoex.load_session(p, key), orig)
        with open(p, "w") as f:
            json.dump({"v": 2, "key": key, "orig": [0, 15000, 45000]}, f)
        self.assertIsNone(btcoex.load_session(p, key))

    def test_read_status_shape(self):
        p = self.path("status.json")
        good = {"v": 1, "state": "on", "boot_id": BOOT, "checked": 5.0, "next_check": 35}
        btcoex.write_json(p, good)
        self.assertEqual(btcoex.read_status(p), good)
        for bad in ({"state": "bogus"}, {"v": 2}, {"checked": "5"}, {"next_check": None},
                    {"boot_id": 1}, {"checked": True}):
            btcoex.write_json(p, dict(good, **bad))
            self.assertIsNone(btcoex.read_status(p), bad)

    def test_stale_rule(self):
        s = {"checked": 100.0, "next_check": 130.0}
        self.assertFalse(btcoex.stale(s, 190))
        self.assertTrue(btcoex.stale(s, 190.5))
        s = {"checked": 100.0, "next_check": 700.0}         # a promised check far ahead (a pause)
        self.assertFalse(btcoex.stale(s, 729))
        self.assertTrue(btcoex.stale(s, 731))


# ------------------------------------------------------------------ Keeper
class KeeperTest(KeeperBase):
    def test_fresh_writes_params_then_mode(self):
        order = []
        self.chip.before_set = lambda: order.append(btcoex.read_json(self.paths.session))
        k = self.keeper()
        self.assertEqual(k.ensure("start"), btcoex.ON)
        self.assertEqual(self.chip.sets(), [("btc_params", 1, 30000), ("btc_params", 8, 20000),
                                            ("btc_mode", None, 1)])
        # The chip's own values were saved before the first write.
        self.assertEqual(order[0], {"v": 1, "key": [BOOT, 0, 2], "orig": [0, 15000, 45000]})
        self.assertEqual(self.chip.now(), TARGET)
        self.assertEqual([op[0] for op in self.chip.ops], ["get"] * 3 + ["set"] * 3 + ["get"] * 3)
        self.assertEqual(self.chip.opened, [2])
        self.assertEqual(self.chip.closed, 1)
        self.assertIn("coexistence set: 1/30000/20000 (it was 0/15000/45000; reason: start)", self.lines)
        s = self.status()
        self.assertEqual((s["state"], s["values"], s["target"], s["ifname"], s["ifindex"], s["boot_id"]),
                         ("on", [1, 30000, 20000], [1, 30000, 20000], "wlan0", 2, BOOT))
        self.assertEqual((s["checked"], s["passed"], s["next_check"], s["paused_until"]),
                         (1000.0, 1000.0, 1000.0 + btcoex.RECHECK, None))
        self.assertEqual((s["invocation"], s["since"], s["since_wall"], s["reapplied_hour"]),
                         (INVOCATION, 1000.0, 1767470640, 1))

    def test_already_on_writes_nothing(self):
        k = self.keeper()
        k.ensure("start")
        self.chip.ops.clear()
        self.clock.now += 30
        self.assertEqual(k.ensure("periodic check"), btcoex.ON)
        self.assertEqual(self.chip.sets(), [])
        self.assertEqual(len(self.chip.ops), 3)
        self.assertEqual(len(self.logged("coexistence set")), 1)
        # A restarted service (same session) carries on without writing.
        self.assertEqual(self.keeper().ensure("start"), btcoex.ON)
        self.assertEqual(self.chip.sets(), [])

    def test_system_rule(self):
        for values in ((1, 15000, 45000), TARGET, (2, 15000, 45000)):
            self.chip = FakeChip(values)
            for f in (self.paths.session, self.paths.status):
                if os.path.exists(f):
                    os.remove(f)
            k = self.keeper()
            self.assertEqual(k.ensure("start"), btcoex.SYSTEM, values)
            self.assertEqual(k.ensure("periodic check"), btcoex.SYSTEM)
            self.assertEqual(self.chip.sets(), [])
            self.assertFalse(os.path.exists(self.paths.session))
            self.assertEqual(self.status()["state"], "system")
        self.assertEqual(len(self.logged("already on in the chip (1/15000/45000)")), 1)

    def test_down_sets_mode_only_then_params_after_link_up(self):
        self.tree.set("wlan0", "operstate", "dormant")
        k = self.keeper()
        self.assertEqual(k.ensure("start"), btcoex.PARTIAL)
        self.assertEqual(self.chip.sets(), [("btc_mode", None, 1)])
        self.assertEqual(self.status()["why"], "the rest is set when the WiFi connects")
        self.assertEqual(k.next_check, self.clock.now + btcoex.RECHECK)
        self.chip.ops.clear()
        self.clock.now += 10
        self.assertEqual(k.ensure("periodic check"), btcoex.PARTIAL)       # still down: nothing
        self.assertEqual(self.chip.sets(), [])
        self.tree.set("wlan0", "operstate", "up")
        self.clock.now += 2
        self.assertEqual(k.ensure("link change"), btcoex.ON)
        self.assertEqual(self.chip.sets(), [("btc_params", 1, 30000), ("btc_params", 8, 20000)])

    def test_set_while_down_is_not_proof(self):
        # The chip reads TARGET while disconnected (values set while down
        # read back at once but may not last): "waiting" until it is seen
        # while connected; after that, a disconnect keeps "on".
        self.chip = FakeChip(TARGET)
        btcoex.save_session(self.paths.session, (BOOT, 0, 2), STOCK)
        self.tree.set("wlan0", "operstate", "dormant")
        k = self.keeper()
        self.assertEqual(k.ensure("start"), btcoex.WAITING)
        self.tree.set("wlan0", "operstate", "up")
        self.assertEqual(k.ensure("link change"), btcoex.ON)
        self.tree.set("wlan0", "operstate", "dormant")
        self.assertEqual(k.ensure("link change"), btcoex.ON)
        self.assertEqual(self.chip.sets(), [])

    def test_params_lost_after_a_reconnect(self):
        k = self.keeper()
        k.ensure("start")
        self.chip.values[("btc_params", 1)] = 15000
        self.chip.values[("btc_params", 8)] = 45000
        self.chip.ops.clear()
        self.clock.now += 5
        self.assertEqual(k.ensure("link change"), btcoex.ON)
        self.assertEqual(self.chip.sets(), [("btc_params", 1, 30000), ("btc_params", 8, 20000)])

    def test_params_refused_mode_still_set(self):
        self.chip.refuse_set = {("btc_params", 1), ("btc_params", 8)}
        k = self.keeper()
        self.assertEqual(k.ensure("start"), btcoex.PARTIAL)
        self.assertEqual(self.chip.sets(), [("btc_params", 1, 30000), ("btc_params", 8, 20000),
                                            ("btc_mode", None, 1)])
        self.assertEqual(self.chip.now(), (1, 15000, 45000))
        self.assertEqual(k.next_check, self.clock.now + btcoex.RETRY[0])
        self.assertEqual(self.status()["why"], "the WiFi chip refused the rest")
        self.assertIs(self.status()["wifi_up"], True)
        # Connected, yet not all taken: the menu says it is not in effect
        # yet (the service keeps trying), not "applies when WiFi connects".
        self.assertEqual(btcoex.view(self.tree.sysfs, self.paths, self.clock,
                                     lambda: "active"), "pending")
        self.chip.refuse_set.clear()
        self.clock.now = k.next_check
        self.assertEqual(k.ensure("periodic check"), btcoex.ON)

    def test_params_unreadable_while_down(self):
        self.tree.set("wlan0", "operstate", "dormant")
        self.chip.refuse_get = {("btc_params", 1), ("btc_params", 8)}
        k = self.keeper()
        self.assertEqual(k.ensure("start"), btcoex.PARTIAL)
        self.assertEqual(self.chip.sets(), [("btc_mode", None, 1)])
        self.assertEqual(self.session()["orig"], [0, None, None])
        self.assertEqual(self.status()["values"], [1, None, None])
        self.assertIs(self.status()["wifi_up"], False)
        self.assertEqual(btcoex.view(self.tree.sysfs, self.paths, self.clock,
                                     lambda: "active"), "waiting")

    def test_all_refused_is_radio_down(self):
        self.chip.refuse_get = set(btcoex.VALUES)
        k = self.keeper()
        self.assertEqual(k.ensure("start"), btcoex.RADIO_DOWN)
        self.assertEqual(self.chip.sets(), [])
        self.assertFalse(os.path.exists(self.paths.session))
        self.assertEqual(k.next_check, self.clock.now + btcoex.RECHECK)

    def test_mode_refused_only_is_radio_down(self):
        self.chip.refuse_get = {("btc_mode", None)}
        self.assertEqual(self.keeper().ensure("start"), btcoex.RADIO_DOWN)
        self.assertEqual(self.chip.sets(), [])

    def test_device_gone_mid_pass(self):
        self.chip.error = btcoex.NoDevice(btcoex.ENODEV, "gone")
        self.assertEqual(self.keeper().ensure("start"), btcoex.RADIO_DOWN)
        self.assertEqual(self.chip.closed, 1)

    def test_mismatch_backs_off(self):
        self.chip.stuck = {("btc_mode", None)}
        k = self.keeper()
        waits = []
        for _ in range(6):
            self.assertEqual(k.ensure("periodic check"), btcoex.ERROR)
            waits.append(k.next_check - self.clock.now)
            self.clock.now = k.next_check
        self.assertEqual(waits, [5, 30, 120, 600, 600, 600])
        self.assertEqual(self.status()["why"], "the WiFi chip did not take the setting")
        self.chip.stuck.clear()
        self.assertEqual(k.ensure("periodic check"), btcoex.ON)
        self.assertEqual(k.next_check, self.clock.now + btcoex.RECHECK)

    def test_mode_refused_while_down_is_an_error(self):
        self.tree.set("wlan0", "operstate", "dormant")
        self.chip.refuse_set = {("btc_mode", None)}
        k = self.keeper()
        self.assertEqual(k.ensure("start"), btcoex.ERROR)
        self.assertEqual(k.next_check, self.clock.now + btcoex.RETRY[0])

    def test_eperm_no_busy_loop(self):
        self.chip.open_error = btcoex.NoCapability(btcoex.EPERM, "no")
        k = self.keeper()
        waits = []
        for _ in range(5):
            self.assertEqual(k.ensure("periodic check"), btcoex.ERROR)
            waits.append(k.next_check - self.clock.now)
            self.clock.now = k.next_check
        self.assertEqual(waits, [5, 30, 120, 600, 600])
        self.assertEqual(self.status()["why"], "no CAP_NET_ADMIN")
        self.assertEqual(len(self.logged("no CAP_NET_ADMIN (check the unit)")), 1)

    def test_eperm_on_get(self):
        self.chip.error = btcoex.NoCapability(btcoex.EPERM, "no")
        self.assertEqual(self.keeper().ensure("start"), btcoex.ERROR)
        self.assertEqual(self.chip.closed, 1)

    def test_a_file_it_cannot_write_is_not_a_missing_capability(self):
        # EACCES on a state file (e.g. a root-owned session.json.new left in
        # /run/airkeys-zero-coex) is a PermissionError too: the report names
        # the file, not CAP_NET_ADMIN.
        real = btcoex.write_json

        def write_json(path, obj):
            if path == self.paths.session:
                raise PermissionError(errno.EACCES, "Permission denied", path + ".new")
            return real(path, obj)

        with mock.patch.object(btcoex, "write_json", write_json):
            self.assertEqual(self.keeper().ensure("start"), btcoex.ERROR)
        why = self.status()["why"]
        self.assertIn("session.json.new", why)
        self.assertNotIn("CAP_NET_ADMIN", why)
        self.assertEqual(self.logged("no CAP_NET_ADMIN"), [])
        self.assertEqual(self.chip.sets(), [])

    def test_timeout(self):
        self.chip.error = socket.timeout("slow")
        k = self.keeper()
        self.assertEqual(k.ensure("start"), btcoex.ERROR)
        self.assertEqual(self.status()["why"], "the WiFi chip did not answer in time")

    def test_no_wifi(self):
        self.tree.remove("wlan0")
        k = self.keeper()
        self.assertEqual(k.ensure("start"), btcoex.NO_WIFI)
        self.assertEqual(self.chip.opened, [])
        self.assertEqual(k.next_check, self.clock.now + btcoex.RECHECK_NOCHIP)
        s = self.status()
        self.assertEqual((s["state"], s["ifname"], s["ifindex"], s["values"]), ("no_wifi", None, None, None))

    def test_new_key_new_session(self):
        k = self.keeper()
        k.ensure("start")
        # A firmware reload: a new interface index, and the NVRAM values back.
        self.tree.remove("wlan0")
        self.tree.add(ifindex=3)
        self.chip.values = dict(zip(btcoex.VALUES, STOCK))
        self.chip.ops.clear()
        self.assertEqual(k.ensure("link change"), btcoex.ON)
        self.assertEqual(self.session()["key"], [BOOT, 0, 3])
        self.assertEqual(len(self.chip.sets()), 3)
        self.assertEqual(self.chip.opened, [2, 3])

    def test_new_key_with_values_already_set_is_system(self):
        # Another interface index with a session for the old one: whatever is
        # on the chip now is not known to be ours.
        btcoex.save_session(self.paths.session, (BOOT, 0, 7), STOCK)
        self.chip = FakeChip(TARGET)
        self.assertEqual(self.keeper().ensure("start"), btcoex.SYSTEM)
        self.assertEqual(self.chip.sets(), [])

    def test_session_cannot_be_saved_nothing_written(self):
        self.paths = self.paths._replace(session=os.path.join(self.tree.root, "nodir", "session.json"))
        self.assertEqual(self.keeper().ensure("start"), btcoex.ERROR)
        self.assertEqual(self.chip.sets(), [])

    def test_off_mark_at_start(self):
        self.turn_off()
        k = self.keeper()
        self.assertEqual(k.ensure("start"), btcoex.OFF)
        self.assertEqual((self.chip.opened, self.chip.ops), ([], []))
        self.assertFalse(os.path.exists(self.paths.status))

    def test_off_mark_between_read_and_write(self):
        reads = []

        def maybe_turn_off():
            reads.append(1)
            if len(reads) == 3:
                self.turn_off()

        self.chip.before_get = maybe_turn_off
        k = self.keeper()
        self.assertEqual(k.ensure("start"), btcoex.OFF)
        self.assertEqual(self.chip.sets(), [])
        self.assertEqual(self.chip.closed, 1)
        self.assertEqual(self.chip.now(), STOCK)

    def test_thrash_limit_persists_across_restarts(self):
        k = self.keeper()
        for n in range(btcoex.THRASH):
            self.assertEqual(k.ensure("link change"), btcoex.ON, n)
            self.chip.values = dict(zip(btcoex.VALUES, STOCK))      # something sets it back
            self.clock.now += 60
        writes = len(self.chip.sets())
        self.assertEqual(writes, 3 * btcoex.THRASH)
        self.assertEqual(k.ensure("link change"), btcoex.ERROR)
        self.assertEqual(len(self.chip.sets()), writes)
        s = self.status()
        self.assertEqual(s["why"], "keeps being changed back: paused")
        self.assertEqual(s["reapplied_hour"], btcoex.THRASH)
        paused = s["paused_until"]
        self.assertGreaterEqual(paused, self.clock.now + btcoex.THRASH_PAUSE)
        self.assertEqual(k.next_check, paused)
        # A restarted service remembers it.
        self.clock.now += 30
        k2 = self.keeper()
        self.assertEqual(k2.ensure("start"), btcoex.ERROR)
        self.assertEqual(len(self.chip.sets()), writes)
        self.assertEqual(self.status()["paused_until"], paused)
        # Once the hour has room again, it writes.
        self.clock.now = paused
        self.assertEqual(k2.ensure("periodic check"), btcoex.ON)
        self.assertEqual(len(self.chip.sets()), writes + 3)

    def test_limit_from_another_boot_ignored(self):
        btcoex.write_json(self.paths.limit, {"v": 1, "boot_id": OTHER_BOOT, "times": [999.0] * 30,
                                             "paused_until": 5000.0})
        self.assertEqual(self.keeper().ensure("start"), btcoex.ON)

    def test_limit_file_garbage(self):
        for junk in (b"[]", b"{", b'{"v":1,"boot_id":"%s","times":"x","paused_until":"y"}' % BOOT.encode()):
            with open(self.paths.limit, "wb") as f:
                f.write(junk)
            self.assertEqual(self.keeper().ensure("start"), btcoex.ON)

    def test_poll_backs_off_when_calm(self):
        k = self.keeper()
        k.ensure("start")
        self.assertEqual(k.next_check - self.clock.now, btcoex.RECHECK)
        self.clock.now += btcoex.CALM
        k.ensure("periodic check")
        self.assertEqual(k.next_check - self.clock.now, btcoex.RECHECK_STABLE)
        k.note_change(self.clock.now)
        k.ensure("link change")
        self.assertEqual(k.next_check - self.clock.now, btcoex.RECHECK)

    def test_heartbeat(self):
        k = self.keeper()
        k.ensure("start")
        before = self.status()
        self.chip.ops.clear()
        self.assertEqual(k.beat_due(), 1000 + btcoex.RECHECK)
        self.clock.now += btcoex.RECHECK
        k.beat(self.clock.now)
        after = self.status()
        self.assertEqual(after["checked"], 1000 + btcoex.RECHECK)
        self.assertEqual(after["passed"], before["passed"])
        self.assertEqual(after["next_check"], before["next_check"])
        self.assertEqual(self.chip.ops, [])                 # the chip is not woken for it

    def test_status_write_failure_is_not_fatal(self):
        self.paths = self.paths._replace(status=os.path.join(self.tree.root, "nodir", "status.json"))
        k = self.keeper()
        self.assertEqual(k.ensure("start"), btcoex.ON)
        k.ensure("periodic check")
        self.assertEqual(len(self.logged("cannot write")), 1)

    def test_state_changes_logged_once(self):
        k = self.keeper()
        for _ in range(3):
            k.ensure("periodic check")
        self.assertEqual(len([l for l in self.lines if l.startswith("on ")]), 1)


# ---------------------------------------------------------- serve's timing
def link_msg(kind, index, flags=btcoex.IFF_UP | btcoex.IFF_LOWER_UP, oper=6, wireless=False):
    attrs = btcoex.nla(3, b"wlan0\0")
    if oper is not None:
        attrs += btcoex.nla(btcoex.IFLA_OPERSTATE, bytes([oper]))
    if wireless:
        attrs += btcoex.nla(btcoex.IFLA_WIRELESS, b"\0" * 8)
    return nlmsg(kind, 0, struct.pack("<BxHiII", 0, 1, index, flags, 0) + attrs, port=0)


class FakeKeeper:
    """Keeper's side of Watch: records passes and beats."""

    def __init__(self, clock):
        self.clock = clock
        self.wifi = btcoex.Wifi("wlan0", 2, 0, True)
        self.next_check = 0
        self.passes, self.beats, self.changes = [], [], []
        self.last_beat = None
        self.raise_next = None

    def ensure(self, reason):
        self.passes.append((self.clock.now, reason))
        if self.raise_next:
            e, self.raise_next = self.raise_next, None
            raise e
        self.next_check = self.clock.now + btcoex.RECHECK
        self.last_beat = self.clock.now
        return btcoex.ON

    def crashed(self, e):
        self.passes.append((self.clock.now, "crashed: %s" % e))
        self.next_check = self.clock.now + btcoex.RETRY[0]
        self.last_beat = self.clock.now
        return btcoex.ERROR

    def note_change(self, now):
        self.changes.append(now)

    def beat_due(self):
        return self.last_beat + btcoex.RECHECK

    def beat(self, now):
        self.beats.append(now)
        self.last_beat = now


class WatchTest(Quiet):
    def setUp(self):
        super().setUp()
        self.clock = Clock()
        self.keeper = FakeKeeper(self.clock)
        self.watch = btcoex.Watch(self.keeper)

    def until(self, t):
        """Run the watch as serve() would until time t."""
        while True:
            self.watch.step(self.clock.now)
            nxt = self.watch.wakeup()
            if nxt > t:
                self.clock.now = t
                return
            self.clock.now = max(self.clock.now, nxt)

    def test_link_messages(self):
        data = (link_msg(btcoex.RTM_NEWLINK, 2) + link_msg(btcoex.RTM_DELLINK, 3, oper=None)
                + link_msg(btcoex.RTM_NEWLINK, 2, wireless=True) + nlmsg(24, 0, b"\0" * 12)
                + nlmsg(btcoex.RTM_NEWLINK, 0, b"\0" * 4))
        self.assertEqual(list(btcoex.link_messages(data)), [
            (btcoex.RTM_NEWLINK, 2, btcoex.IFF_UP | btcoex.IFF_LOWER_UP, 6, False),
            (btcoex.RTM_DELLINK, 3, btcoex.IFF_UP | btcoex.IFF_LOWER_UP, None, False),
            (btcoex.RTM_NEWLINK, 2, btcoex.IFF_UP | btcoex.IFF_LOWER_UP, 6, True)])

    def test_start_then_periodic(self):
        self.until(1095)
        self.assertEqual(self.keeper.passes, [(1000, "start"), (1030, "periodic check"),
                                              (1060, "periodic check"), (1090, "periodic check")])

    def test_events_are_debounced(self):
        self.until(1010)
        self.watch.heard(link_msg(btcoex.RTM_NEWLINK, 2, flags=btcoex.IFF_UP, oper=5), 1010)
        self.watch.heard(link_msg(btcoex.RTM_NEWLINK, 2, oper=6), 1010.5)
        self.until(1020)
        self.assertEqual(self.keeper.passes, [(1000, "start"), (1012, "link change")])
        self.assertEqual(self.keeper.changes, [1010, 1010.5])

    def test_at_most_one_event_pass_per_gap(self):
        self.until(1010)
        self.watch.heard(link_msg(btcoex.RTM_NEWLINK, 2, oper=5), 1010)
        self.until(1012.5)
        self.watch.heard(link_msg(btcoex.RTM_NEWLINK, 2, oper=6), 1012.5)
        self.until(1020)
        self.assertEqual([p[0] for p in self.keeper.passes], [1000, 1012, 1017])

    def test_filters(self):
        self.until(1001)
        w = self.watch
        w.heard(link_msg(btcoex.RTM_NEWLINK, 7, oper=2), 1001)                    # another interface
        w.heard(link_msg(btcoex.RTM_NEWLINK, 2, oper=2, wireless=True), 1001)     # wext: scans
        self.assertIsNone(w.event_due)
        w.heard(link_msg(btcoex.RTM_NEWLINK, 2), 1001)          # first sight of it
        self.assertEqual(w.event_due, 1005)                     # 5 s after the start pass
        w.event_due = None
        w.heard(link_msg(btcoex.RTM_NEWLINK, 2), 1006)          # nothing changed
        self.assertIsNone(w.event_due)
        w.heard(link_msg(btcoex.RTM_NEWLINK, 2, oper=5), 1006)  # operstate
        self.assertEqual(w.event_due, 1008)
        w.event_due = None
        w.heard(link_msg(btcoex.RTM_NEWLINK, 2, flags=btcoex.IFF_UP, oper=5), 1006)   # lower-up
        self.assertEqual(w.event_due, 1008)
        w.event_due = None
        w.heard(link_msg(btcoex.RTM_NEWLINK, 2, flags=btcoex.IFF_UP | 0x40, oper=5), 1006)  # other flags
        self.assertIsNone(w.event_due)
        w.heard(link_msg(btcoex.RTM_DELLINK, 2), 1006)
        self.assertEqual(w.event_due, 1008)

    def test_any_interface_while_there_is_none(self):
        self.until(1001)
        self.keeper.wifi = None
        self.watch.heard(link_msg(btcoex.RTM_NEWLINK, 9), 1001)
        self.assertEqual(self.watch.event_due, 1005)

    def test_exceptions_survive(self):
        self.keeper.raise_next = RuntimeError("bug")
        self.until(1040)
        self.assertEqual(self.keeper.passes[:2], [(1000, "start"), (1000, "crashed: bug")])
        self.assertEqual(self.keeper.passes[2], (1005, "periodic check"))

    def test_heartbeat_between_passes(self):
        self.keeper.next_check = 0
        self.watch.step(1000)
        self.keeper.next_check = 1600           # e.g. paused
        self.until(1100)
        self.assertEqual(self.keeper.beats, [1030, 1060, 1090])
        self.assertEqual(len(self.keeper.passes), 1)

    def test_with_the_real_keeper(self):
        tree = SysTree().add()
        self.addCleanup(tree.cleanup)
        chip = FakeChip()
        paths = make_paths(os.path.join(tree.root, "state"))
        keeper = btcoex.Keeper(chip.factory, tree.sysfs, self.clock, paths)
        watch = btcoex.Watch(keeper)
        self.assertEqual(watch.step(1000), btcoex.ON)
        self.assertEqual(watch.wakeup(), 1030)
        self.clock.now = 1030
        self.assertEqual(watch.step(1030), btcoex.ON)
        self.assertIsNone(watch.step(1031))
        keeper.ensure = mock.Mock(side_effect=ValueError("bug"))
        self.clock.now = 1060
        self.assertEqual(watch.step(1060), btcoex.ERROR)
        self.assertEqual(btcoex.read_status(paths.status)["why"], "internal error: ValueError")


class FakeRoute:
    def __init__(self, script):
        self.script = list(script)      # bytes, or an exception to raise
        self.closed = False

    def recv(self, size):
        if not self.script:
            raise BlockingIOError()
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    def close(self):
        self.closed = True


class ServeTest(KeeperBase):
    def setUp(self):
        super().setUp()
        self.proc = os.path.join(self.tree.root, "proc_status")
        self.caps("0000000000001000")
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))

    def caps(self, eff):
        with open(self.proc, "w") as f:
            f.write("Name:\tpython3\nCapInh:\t0000000000000000\nCapPrm:\t%s\nCapEff:\t%s\n" % (eff, eff))

    def serve(self, keeper=None, route=None, select_fn=None, sleep=None, euid=1000):
        keeper = keeper or self.keeper()

        def open_route():
            if isinstance(route, BaseException):
                raise route
            return route

        with mock.patch.object(btcoex.os, "geteuid", create=True, return_value=euid):
            return btcoex.serve(self.paths, self.proc, keeper, open_route, self.clock,
                                select_fn or (lambda *a: ([], [], [])), sleep or self.clock.sleep)

    def sigterm(self):
        signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)

    def test_refuses_root(self):
        self.assertEqual(self.serve(euid=0), btcoex.FAILED)
        self.assertEqual(self.chip.opened, [])
        self.assertTrue(self.logged("refusing to run as root"))

    def test_needs_cap_net_admin(self):
        for eff in ("0000000000000000", "0000000000002000", "garbage"):
            self.caps(eff)
            self.assertEqual(self.serve(), btcoex.FAILED, eff)
            self.assertEqual(self.chip.opened, [])
            s = self.status()
            self.assertEqual((s["state"], s["why"]), ("error", "no CAP_NET_ADMIN: cannot reach the WiFi chip"))
        os.remove(self.proc)
        self.assertEqual(self.serve(), btcoex.FAILED)

    def test_has_net_admin(self):
        self.assertTrue(btcoex.has_net_admin(self.proc))
        self.caps("000001ffffffffff")
        self.assertTrue(btcoex.has_net_admin(self.proc))

    def test_sigterm_exits_without_touching_the_chip(self):
        passes = []

        def sleep(seconds):
            passes.append(seconds)
            if len(passes) == 2:
                self.sigterm()
            self.clock.sleep(seconds)

        self.assertEqual(self.serve(route=OSError("no netlink here"), sleep=sleep), btcoex.OK)
        sets = self.chip.sets()
        self.assertEqual(len(sets), 3)              # the start pass only
        status = self.status()
        self.assertEqual(self.chip.now(), TARGET)   # left on
        self.assertTrue(self.logged("stopping (the chip keeps its values)"))
        self.assertTrue(self.logged("no link events"))
        self.assertEqual(status["state"], "on")

    def test_sigterm_mid_pass(self):
        self.chip.before_set = self.sigterm
        self.assertEqual(self.serve(), btcoex.OK)
        self.assertEqual(self.chip.sets(), [])
        self.assertFalse(os.path.exists(self.paths.status))

    def test_turned_off_exits_0(self):
        calls = []

        def select_fn(r, w, x, timeout):
            calls.append(timeout)
            self.clock.sleep(timeout)
            self.turn_off()
            return [], [], []

        route = FakeRoute([])
        self.assertEqual(self.serve(route=route, select_fn=select_fn), btcoex.OK)
        self.assertEqual(calls, [btcoex.RECHECK])
        self.assertTrue(route.closed)
        self.assertTrue(self.logged("turned off: stopping"))

    def test_link_event_triggers_a_pass(self):
        events = [[link_msg(btcoex.RTM_NEWLINK, 2, oper=5)], [], []]
        seen = []

        def select_fn(r, w, x, timeout):
            seen.append((self.clock.now, timeout))
            if len(seen) == 4:
                self.sigterm()
            script = events.pop(0) if events else []
            route.script.extend(script)
            if script:
                self.clock.now += 1
                return r, [], []
            self.clock.sleep(timeout)
            return [], [], []

        route = FakeRoute([])
        self.assertEqual(self.serve(route=route, select_fn=select_fn), btcoex.OK)
        # start at 1000; the event at 1001; its pass 5 s after the start pass.
        self.assertEqual(seen[:3], [(1000, 30), (1001, 4), (1005, 30)])

    def test_route_trouble(self):
        state = {"n": 0}

        def select_fn(r, w, x, timeout):
            state["n"] += 1
            if state["n"] > 1:
                self.sigterm()
            return r, [], []

        route = FakeRoute([OSError(errno.ENOBUFS, "lost"), OSError(errno.EBADF, "broken")])
        slept = []
        self.assertEqual(self.serve(route=route, select_fn=select_fn,
                                    sleep=lambda s: (slept.append(s), self.sigterm())), btcoex.OK)
        self.assertTrue(route.closed)
        self.assertTrue(self.logged("link events stopped"))
        self.assertEqual(len(slept), 1)             # then it polls


# ------------------------------------------------------------ root actions
class RestoreTest(KeeperBase):
    def restore(self):
        return btcoex.restore(self.tree.sysfs, self.paths, self.chip.factory)

    def report(self, state, boot=BOOT, ifindex=2):
        """What the service reported this boot (status.json)."""
        btcoex.write_json(self.paths.status, {"v": 1, "state": state, "boot_id": boot,
                                              "ifindex": ifindex, "checked": 100.0,
                                              "next_check": 130.0})

    def test_ours_back_mode_first(self):
        self.keeper().ensure("start")
        self.chip.ops.clear()
        self.assertEqual(self.restore(), btcoex.OK)
        self.assertEqual(self.chip.sets(), [("btc_mode", None, 0), ("btc_params", 1, 15000),
                                            ("btc_params", 8, 45000)])
        self.assertEqual(self.chip.now(), STOCK)
        self.assertEqual(self.chip.closed, 2)

    def test_partly_ours(self):
        btcoex.save_session(self.paths.session, (BOOT, 0, 2), (0, None, 45000))
        self.chip = FakeChip(TARGET)
        self.assertEqual(self.restore(), btcoex.OK)
        self.assertEqual(self.chip.sets(), [("btc_mode", None, 0), ("btc_params", 8, 45000)])

    def test_continues_after_a_params_error(self):
        self.keeper().ensure("start")
        self.chip.ops.clear()
        self.chip.refuse_set = {("btc_params", 1)}
        self.assertEqual(self.restore(), btcoex.FAILED)
        self.assertEqual(self.chip.sets(), [("btc_mode", None, 0), ("btc_params", 1, 15000),
                                            ("btc_params", 8, 45000)])
        self.assertEqual(self.chip.now(), (0, 30000, 45000))

    def test_mode_refused(self):
        self.keeper().ensure("start")
        self.chip.refuse_set = {("btc_mode", None)}
        self.assertEqual(self.restore(), btcoex.FAILED)
        self.assertEqual(self.chip.now()[0], 1)

    def test_params_unreadable_after(self):
        self.keeper().ensure("start")
        self.chip.refuse_get = {("btc_params", 1), ("btc_params", 8)}
        self.assertEqual(self.restore(), btcoex.OK)         # mode back; params not readable
        self.assertEqual(self.chip.now()[0], 0)

    def test_not_ours_left_alone(self):
        self.chip = FakeChip((1, 15000, 45000))
        self.assertEqual(self.restore(), btcoex.OK)
        self.assertEqual(self.chip.sets(), [])
        self.assertTrue(self.logged("not AirKeys'"))

    def test_nothing_to_do(self):
        btcoex.save_session(self.paths.session, (BOOT, 0, 2), STOCK)
        self.assertEqual(self.restore(), btcoex.OK)
        self.assertEqual(self.chip.sets(), [])

    def test_orig_unknown_mode_0_only(self):
        # No session, but this boot's report says the service wrote here.
        for state in ("on", "partial", "waiting"):
            self.report(state)
            self.chip = FakeChip(TARGET)
            self.assertEqual(self.restore(), btcoex.OK, state)
            self.assertEqual(self.chip.sets(), [("btc_mode", None, 0)], state)

    def test_orig_unknown_not_proven_ours_left_alone(self):
        # TARGET is also what a fixed NVRAM has by itself: without a session
        # and a report that the service wrote to this interface this boot,
        # the values are not AirKeys'.
        for args in ((), ("system",), ("error",), ("radio_down",), ("no_wifi",),
                     ("on", OTHER_BOOT), ("on", BOOT, 9)):
            if args:
                self.report(*args)
            self.chip = FakeChip(TARGET)
            self.assertEqual(self.restore(), btcoex.OK, args)
            self.assertEqual(self.chip.sets(), [], args)
            self.assertEqual(self.chip.now(), TARGET, args)

    def test_system_at_target_is_left_alone(self):
        # The chip boots with TARGET (an NVRAM fixed upstream): the service
        # says "system" and writes nothing, and coex-off or an uninstall must
        # not turn the system's own coexistence off.
        self.chip = FakeChip(TARGET)
        self.assertEqual(self.keeper().ensure("start"), btcoex.SYSTEM)
        self.assertEqual(self.restore(), btcoex.OK)
        self.assertEqual(self.chip.sets(), [])
        self.assertEqual(self.chip.now(), TARGET)
        self.assertTrue(self.logged("not AirKeys'"))

    def test_wifi_not_connected_mode_only(self):
        # The params only stay when set while connected: then only the mode
        # (which is what turns coexistence off), and the session is kept.
        self.keeper().ensure("start")
        self.chip.ops.clear()
        self.tree.set("wlan0", "operstate", "dormant")
        self.assertEqual(self.restore(), btcoex.SAVED)
        self.assertEqual(self.chip.sets(), [("btc_mode", None, 0)])
        self.assertEqual(self.chip.now(), (0, 30000, 20000))
        self.assertTrue(self.logged("come back when the CardputerZero restarts"))
        # Connected again later: all of them.
        self.tree.set("wlan0", "operstate", "up")
        self.chip.ops.clear()
        self.assertEqual(self.restore(), btcoex.OK)
        self.assertEqual(self.chip.sets(), [("btc_params", 1, 15000), ("btc_params", 8, 45000)])
        self.assertEqual(self.chip.now(), STOCK)

    def test_wifi_not_connected_mode_refused(self):
        self.keeper().ensure("start")
        self.tree.set("wlan0", "operstate", "dormant")
        self.chip.refuse_set = {("btc_mode", None)}
        self.assertEqual(self.restore(), btcoex.FAILED)

    def test_wifi_not_connected_nothing_but_params(self):
        btcoex.save_session(self.paths.session, (BOOT, 0, 2), STOCK)
        self.chip = FakeChip((0, 30000, 20000))
        self.tree.set("wlan0", "operstate", "dormant")
        self.assertEqual(self.restore(), btcoex.SAVED)
        self.assertEqual(self.chip.sets(), [])

    def test_tampered_or_oversized_mode_0_only(self):
        for content in (json.dumps({"v": 1, "key": [BOOT, 0, 2], "orig": [0, 100000, 45000]}),
                        json.dumps({"v": 1, "key": [BOOT, 0, 2], "orig": [0, 1, 1], "pad": "x" * 5000}),
                        "{"):
            with open(self.paths.session, "w") as f:
                f.write(content)
            self.report("on")
            self.chip = FakeChip(TARGET)
            self.assertEqual(self.restore(), btcoex.OK)
            self.assertEqual(self.chip.sets(), [("btc_mode", None, 0)])
            self.chip = FakeChip((1, 30000, 45000))
            self.assertEqual(self.restore(), btcoex.OK)         # not exactly TARGET: left alone
            self.assertEqual(self.chip.sets(), [])

    def test_session_for_another_interface(self):
        btcoex.save_session(self.paths.session, (BOOT, 0, 9), STOCK)
        self.chip = FakeChip((1, 15000, 45000))
        self.assertEqual(self.restore(), btcoex.OK)
        self.assertEqual(self.chip.sets(), [])

    def test_no_chip(self):
        self.tree.remove("wlan0")
        self.assertEqual(self.restore(), btcoex.OK)
        self.assertEqual(self.chip.opened, [])

    def test_cannot_reach_the_chip(self):
        self.chip.open_error = btcoex.NoCapability(btcoex.EPERM, "no")
        self.assertEqual(self.restore(), btcoex.FAILED)
        self.chip.open_error = None
        self.chip.error = btcoex.NoDevice(btcoex.ENODEV, "gone")
        self.assertEqual(self.restore(), btcoex.FAILED)
        self.assertEqual(self.chip.closed, 1)


class FakeSystemctl:
    def __init__(self, invocation=INVOCATION, active="active"):
        self.invocation, self.active, self.calls = invocation, active, []

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        assert argv[0] == btcoex.SYSTEMCTL and kw["env"] == {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
                                                              "LC_ALL": "C"}
        if argv[1:] == ["show", "-p", "InvocationID", "--value", btcoex.UNIT]:
            out = self.invocation
        elif argv[1:] == ["is-active", btcoex.UNIT]:
            out = self.active
        else:
            raise AssertionError(argv)
        if isinstance(out, BaseException):
            raise out
        return subprocess.CompletedProcess(argv, 0, (out + "\n").encode(), b"")


class WaitTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.paths = make_paths(self.dir)
        self.clock = Clock(0)

    def report(self, state, invocation=INVOCATION, passed=2000.0, wifi_up=False):
        btcoex.write_json(self.paths.status, {"v": 1, "state": state, "boot_id": BOOT, "checked": passed,
                                              "passed": passed, "next_check": passed + 30,
                                              "invocation": invocation, "wifi_up": wifi_up})

    def wait(self, systemctl):
        return btcoex.wait(self.paths, 20, systemctl, self.clock, self.clock.sleep, lambda: 1500.0)

    def test_mapping(self):
        for state, code in (("on", 0), ("system", 0), ("waiting", 4), ("partial", 4), ("no_wifi", 4),
                            ("radio_down", 4), ("error", 1)):
            self.report(state)
            self.clock.now = 0
            self.assertEqual(self.wait(FakeSystemctl()), code, state)
            self.assertEqual(self.clock.now, 0)
        # Mode on, but the chip refused the rest while the WiFi was
        # connected: not "saved" (nothing to wait for); the service retries.
        self.report("partial", wifi_up=True)
        self.clock.now = 0
        self.assertEqual(self.wait(FakeSystemctl()), btcoex.FAILED)
        for state in ("waiting", "radio_down"):
            self.report(state, wifi_up=True)
            self.assertEqual(self.wait(FakeSystemctl()), btcoex.SAVED, state)

    def test_report_arrives_later(self):
        systemctl = FakeSystemctl()
        self.report("on", invocation="f" * 32)
        sleep = self.clock.sleep

        def later(seconds):
            sleep(seconds)
            if self.clock.now >= 3:
                self.report("on")

        self.assertEqual(btcoex.wait(self.paths, 20, systemctl, self.clock, later, lambda: 1500.0), 0)
        self.assertGreaterEqual(self.clock.now, 3)
        self.assertLess(self.clock.now, 4)

    def test_timeout(self):
        self.report("on", invocation="f" * 32)          # the previous run's report
        self.assertEqual(self.wait(FakeSystemctl(active="active")), btcoex.SAVED)
        self.assertGreaterEqual(self.clock.now, 20)
        self.clock.now = 0
        for state in ("failed", "inactive", "activating", "garbage!"):
            self.clock.now = 0
            self.assertEqual(self.wait(FakeSystemctl(active=state)), btcoex.FAILED, state)
        self.clock.now = 0
        self.assertEqual(self.wait(FakeSystemctl(active=OSError("no systemctl"))), btcoex.FAILED)

    def test_no_invocation_id(self):
        for inv in ("", "not-an-id", OSError("x"), subprocess.TimeoutExpired("systemctl", 10)):
            self.report("on", invocation=None, passed=1600.0)       # after wait started
            self.clock.now = 0
            self.assertEqual(self.wait(FakeSystemctl(invocation=inv)), 0, inv)
        self.report("on", invocation=None, passed=1400.0)           # before: an old report
        self.clock.now = 0
        self.assertEqual(self.wait(FakeSystemctl(invocation="")), btcoex.SAVED)

    def test_unit_state(self):
        self.assertEqual(btcoex.unit_state(FakeSystemctl(active="failed")), "failed")
        self.assertEqual(btcoex.unit_state(FakeSystemctl(active="rm -rf")), "unknown")


# ------------------------------------------------------- the app and logs
class ViewTest(KeeperBase):
    def view(self, unit="inactive"):
        units = []

        def ask():
            units.append(1)
            return unit

        self.units = units
        return btcoex.view(self.tree.sysfs, self.paths, self.clock, ask)

    def report(self, state, checked=None, next_check=None, boot=BOOT, wifi_up=False):
        checked = self.clock.now if checked is None else checked
        btcoex.write_json(self.paths.status, {
            "v": 1, "state": state, "why": "", "values": [1, 30000, 20000], "boot_id": boot,
            "checked": checked, "next_check": checked + 30 if next_check is None else next_check,
            "wifi_up": wifi_up})

    def test_states(self):
        for state, view in (("on", "on"), ("system", "system"), ("partial", "waiting"),
                            ("waiting", "waiting"), ("no_wifi", "waiting"), ("radio_down", "waiting"),
                            ("error", "pending")):
            self.report(state)
            self.assertEqual(self.view(), view, state)
            self.assertEqual(self.units, [])        # systemctl only when there is no report
        # Connected, and the chip still refuses the params: not in effect.
        self.report("partial", wifi_up=True)
        self.assertEqual(self.view(), "pending")
        for state, view in (("on", "on"), ("waiting", "waiting"), ("radio_down", "waiting")):
            self.report(state, wifi_up=True)
            self.assertEqual(self.view(), view, state)

    def test_off(self):
        self.report("on")
        self.turn_off()
        self.assertEqual(self.view(), "off")
        self.tree.remove("wlan0")
        self.assertEqual(self.view(), "absent")

    def test_stale(self):
        self.report("on", checked=self.clock.now - 91)
        self.assertEqual(self.view(), "pending")
        self.report("on", checked=self.clock.now - 89)
        self.assertEqual(self.view(), "on")
        self.report("error", checked=self.clock.now - 100, next_check=self.clock.now + 400)  # paused
        self.assertEqual(self.view(), "pending")
        self.report("waiting", checked=self.clock.now - 100, next_check=self.clock.now - 10)
        self.assertEqual(self.view(), "waiting")

    def test_missing_report(self):
        self.assertEqual(self.view("inactive"), "pending")
        self.assertEqual(self.view("failed"), "pending")
        self.assertEqual(self.view("active"), "waiting")
        self.assertEqual(self.view("activating"), "waiting")
        self.clock.now = 30                         # just booted
        self.assertEqual(self.view("inactive"), "waiting")

    def test_other_boot_is_missing(self):
        self.report("on", boot=OTHER_BOOT)
        self.assertEqual(self.view("inactive"), "pending")
        self.assertEqual(self.view("active"), "waiting")

    def test_malformed(self):
        with open(self.paths.status, "w") as f:
            f.write('{"v": 1, "state": "on"')
        self.assertEqual(self.view("failed"), "pending")

    def test_no_chip(self):
        self.tree.remove("wlan0")
        self.assertEqual(self.view(), "absent")
        self.report("no_wifi")
        self.assertEqual(self.view(), "absent")
        self.report("on")                           # it was there a moment ago
        self.assertEqual(self.view(), "waiting")
        self.report("on", checked=self.clock.now - 200)
        self.assertEqual(self.view(), "absent")

    def test_views_are_known(self):
        self.assertEqual(set(btcoex.VIEWS), {"absent", "off", "on", "waiting", "system", "pending"})


class DescribeTest(KeeperBase):
    def describe(self):
        return btcoex.describe(self.tree.sysfs, self.paths, self.clock)

    def test_lines(self):
        self.assertEqual(self.describe(), "pending (no report yet)")
        k = self.keeper()
        k.ensure("start")
        hhmm = time.strftime("%H:%M", time.localtime(1767470640))
        self.assertEqual(self.describe(), "on since %s (1/30000/20000)" % hhmm)
        self.chip.values = dict(zip(btcoex.VALUES, STOCK))
        self.clock.now += 60
        k.ensure("link change")
        self.assertEqual(self.describe(), "on since %s (1/30000/20000), set 2x in the last hour" % hhmm)
        self.clock.now += 200
        self.assertEqual(self.describe(), "pending (no report for 200 s)")
        self.turn_off()
        self.assertEqual(self.describe(), "off")

    def test_other_states(self):
        self.tree.set("wlan0", "operstate", "dormant")
        self.keeper().ensure("start")
        self.assertEqual(self.describe(), "mode on, rest pending: the rest is set when the WiFi connects "
                                          "(1/15000/45000)")
        os.remove(self.paths.session)
        self.chip = FakeChip((1, 15000, 45000))
        self.keeper().ensure("start")
        self.assertEqual(self.describe(), "on by the chip's own settings (1/15000/45000)")
        self.chip = FakeChip()
        self.chip.error = OSError(errno.EIO, "I/O")
        self.keeper().ensure("start")
        self.assertTrue(self.describe().startswith("error: "))
        self.tree.remove("wlan0")
        self.keeper().ensure("start")
        self.assertEqual(self.describe(), "waiting: no built-in WiFi interface")

    def test_no_chip_no_report(self):
        self.tree.remove("wlan0")
        self.assertEqual(self.describe(), "n/a")

    def test_never_raises(self):
        with mock.patch.object(btcoex, "read_status", side_effect=RuntimeError("boom")):
            self.assertEqual(self.describe(), "n/a")
        with mock.patch.object(btcoex.os.path, "lexists", side_effect=TypeError("boom")):
            self.assertEqual(self.describe(), "n/a")
        btcoex.write_json(self.paths.status, {"v": 1, "state": "on", "boot_id": BOOT, "checked": 1000,
                                              "next_check": 1030, "since_wall": "x", "values": 5})
        self.assertEqual(self.describe(), "n/a")

    def test_defaults_are_safe_anywhere(self):
        self.assertIsInstance(btcoex.describe(), str)


# -------------------------------------------------------------------- main
class MainTest(Quiet):
    def test_exact_argv_only(self):
        for argv in ([], ["serve", "x"], ["restore", "--sysfs=/tmp"], ["SERVE"], ["check "], ["set"],
                     ["get"], "serve", ["wait", "wait"]):
            with mock.patch("sys.stderr"):
                self.assertEqual(btcoex.main(argv), btcoex.USAGE, argv)

    def test_dispatch(self):
        for word in ("check", "status"):
            with mock.patch.dict(btcoex.ACTIONS, {word: mock.Mock(return_value=7)}), \
                    mock.patch.object(btcoex.os, "geteuid", create=True, return_value=1000):
                self.assertEqual(btcoex.main([word]), 7)
                btcoex.ACTIONS[word].assert_called_once_with()      # nothing passed in
        with mock.patch.object(btcoex, "serve", return_value=0) as serve:
            self.assertEqual(btcoex.main(["serve"]), 0)
        serve.assert_called_once_with()

    def test_root_only(self):
        for word in ("wait", "restore"):
            fn = mock.Mock(return_value=0)
            with mock.patch.dict(btcoex.ACTIONS, {word: fn}), \
                    mock.patch.object(btcoex.os, "geteuid", create=True, return_value=1000):
                self.assertEqual(btcoex.main([word]), btcoex.FAILED)
            fn.assert_not_called()
            with mock.patch.dict(btcoex.ACTIONS, {word: fn}), \
                    mock.patch.object(btcoex.os, "geteuid", create=True, return_value=0):
                self.assertEqual(btcoex.main([word]), 0)
            fn.assert_called_once_with()

    def test_restore_uses_the_real_paths(self):
        import inspect
        params = inspect.signature(btcoex.restore).parameters
        self.assertEqual(params["sysfs"].default, "/sys")
        self.assertEqual(params["paths"].default, btcoex.PATHS)
        self.assertEqual(btcoex.PATHS, ("/etc/airkeys-zero/coex-off", "/run/airkeys-zero-coex/session.json",
                                        "/run/airkeys-zero-coex/status.json", "/run/airkeys-zero-coex/limit.json",
                                        "/proc/sys/kernel/random/boot_id"))
        self.assertEqual(list(inspect.signature(btcoex.main).parameters), ["argv"])

    def test_check(self):
        tree = SysTree()
        self.addCleanup(tree.cleanup)
        self.assertEqual(btcoex.check(tree.sysfs), btcoex.NOT_INTERNAL)
        tree.add()
        self.assertEqual(btcoex.check(tree.sysfs), btcoex.OK)

    def test_status_prints_one_line(self):
        with mock.patch.object(btcoex, "describe", return_value="off"), \
                mock.patch("sys.stdout") as out:
            self.assertEqual(btcoex.status(), btcoex.OK)
        self.assertEqual("".join(c.args[0] for c in out.write.call_args_list),
                         "WiFi/BT coexistence: off\n")

    def test_alarm_wrapper_without_sigalrm(self):
        with without(signal, "alarm", "SIGALRM"):
            self.assertEqual(btcoex._with_alarm(30, lambda: 4), 4)

    @unittest.skipUnless(hasattr(signal, "SIGALRM"), "POSIX alarm")
    def test_alarm_gives_up(self):
        started = time.monotonic()
        self.assertEqual(btcoex._with_alarm(1, lambda: time.sleep(10)), btcoex.FAILED)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(signal.alarm(0), 0)
        self.assertTrue(self.logged("gave up after 1 s"))


# ------------------------------------------------------------------ import
class without:
    """Remove attributes from modules for a while, as on Windows."""

    def __init__(self, module, *names):
        self.module, self.names, self.saved = module, names, {}

    def __enter__(self):
        for n in self.names:
            if hasattr(self.module, n):
                self.saved[n] = getattr(self.module, n)
                delattr(self.module, n)
        return self

    def __exit__(self, *exc):
        for n, v in self.saved.items():
            setattr(self.module, n, v)


LINUX_ONLY = {"AF_NETLINK", "O_NOFOLLOW", "O_NONBLOCK", "CLOCK_BOOTTIME", "geteuid", "EBADE", "SIGALRM",
              "alarm", "mkfifo", "clock_gettime"}


class ImportTest(Quiet):
    def test_imports_without_linux_names(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)     # after the names are back (rmtree uses them)
        with without(socket, "AF_NETLINK"), without(os, "O_NOFOLLOW", "O_NONBLOCK", "geteuid", "fchmod"), \
                without(time, "CLOCK_BOOTTIME", "clock_gettime"), without(errno, "EBADE"), \
                without(signal, "SIGALRM", "alarm"):
            spec = importlib.util.spec_from_file_location("btcoex_as_on_windows", SOURCE)
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
            self.assertGreater(m.now_bt(), 0)
            self.assertIsInstance(m.describe(), str)
            self.assertIsInstance(m.wire_error(52), m.Refused)
            with mock.patch.object(m, "log"):
                self.assertEqual(m.main(["restore"]), m.FAILED)     # not root
            p = os.path.join(d, "x.json")
            m.write_json(p, {"a": 1})
            self.assertEqual(m.read_json(p), {"a": 1})

    def test_linux_names_only_through_getattr(self):
        with open(SOURCE, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        bad = [(n.lineno, n.attr) for n in ast.walk(tree)
               if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)
               and n.value.id in ("socket", "os", "time", "errno", "signal") and n.attr in LINUX_ONLY
               and not (n.attr == "clock_gettime")]
        self.assertEqual(bad, [])

    def test_nothing_runs_at_import(self):
        with open(SOURCE, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for node in tree.body:
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                self.fail("a call at module level, line %d" % node.lineno)

    def test_no_shell_or_paths_from_outside(self):
        with open(SOURCE, encoding="utf-8") as f:
            text = f.read()
        self.assertNotIn("shell=True", text)
        self.assertNotIn("os.environ.get(\"AIRKEYS", text)
        self.assertNotIn("/usr/sbin/iw", text)


if __name__ == "__main__":
    unittest.main()
