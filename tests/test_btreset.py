"""The Bluetooth chip probe and restart: hidp's Read Local Version packets,
and btreset, the root side of "airkeys-zero-bluetooth reset-controller" and
"check-controller". btreset runs against an in-memory sysfs that behaves like
the kernel's (unbind removes the adapter, bind brings it back) and a fake
clock, so nothing here sleeps or touches a real controller. The helper script
itself is run only where that is harmless (see HelperScriptTest)."""

import errno
import inspect
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys import btreset, hidp  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
HELPER = os.path.join(ROOT, "packaging", "bin", "airkeys-zero-bluetooth")

# Read Local Version Information as the Core spec lays it out (Vol 4 Part E
# 7.4.1, 7.7.14, 7.7.15): the command, a Broadcom controller's answer (HCI
# 4.1, manufacturer 0x000f) and a refusal (Command Status, Unknown Command).
COMMAND = bytes.fromhex("01 01 10 00")
COMPLETE = bytes.fromhex("04 0e 0c 01 01 10 00 07 0e 01 07 0f 00 0e 22")
REFUSED = bytes.fromhex("04 0f 04 01 01 01 10")
VERSION = {"status": 0, "hci_version": 7, "hci_revision": 0x010E, "lmp_version": 7,
           "manufacturer": 0x000F, "lmp_subversion": 0x220E}

UART_DEVICE_LINK = "../../../serial0-0"
UART_DRIVER_LINK = "../../../../../../bus/serial/drivers/hci_uart_bcm"


class ProbePacketsTest(unittest.TestCase):
    def test_command(self):
        self.assertEqual(hidp.OP_READ_LOCAL_VERSION, 0x1001)
        self.assertEqual(hidp.read_local_version_command(), COMMAND)

    def test_complete(self):
        self.assertEqual(hidp.local_version_reply(COMPLETE), VERSION)

    def test_any_answer_means_alive(self):
        # An error status, in a Command Complete or a Command Status, is an
        # answer all the same: only silence means stuck.
        self.assertEqual(hidp.local_version_reply(bytes.fromhex("04 0e 04 01 01 10 0c")), {"status": 0x0C})
        self.assertEqual(hidp.local_version_reply(REFUSED), {"status": 0x01})
        self.assertEqual(hidp.local_version_reply(COMPLETE + b"\x00"), VERSION)   # trailing byte

    def test_not_an_answer_to_it(self):
        for other in (bytes.fromhex("04 0e 04 01 07 08 00"),     # another command's Complete
                      bytes.fromhex("04 0f 04 00 01 07 08"),     # another command's Status
                      bytes.fromhex("04 0e 03 01 00 00"),        # a NOP (no opcode)
                      bytes.fromhex("04 0d 15") + bytes(21),     # another event
                      COMPLETE[:-1],                             # cut short
                      COMMAND, b"", b"\x04", b"\x04\x0e", b"\x04\x0e\x02\x01"):
            self.assertIsNone(hidp.local_version_reply(other), other.hex())

    def test_event_filter(self):
        f = hidp.hci_event_filter(hidp.PROBE_EVENTS, hidp.OP_READ_LOCAL_VERSION)
        self.assertEqual(struct.unpack("<IIIH2x", f),
                         (1 << hidp.HCI_EVENT_PKT, (1 << 0x0E) | (1 << 0x0F), 0, 0x1001))


class FakeKernel(btreset.Sysfs):
    """sysfs as the kernel shows it, in memory. Adapters have a device link
    and (when a driver is bound) a driver link; a driver's directory lists
    its devices; writing a device to a driver's unbind removes its adapter,
    to bind brings a new one (the lowest free hciN) unless `come_back` is
    off. `errors` makes the next writes to a path fail."""

    def __init__(self):
        super().__init__("/nowhere")
        self.adapters = {}          # "hci0" -> [device, device link, driver link or None]
        self.bound = {}             # driver -> {devices}
        self.writes = []            # ("unbind" / "bind", driver, value)
        self.errors = {}            # (driver, "bind"/"unbind") -> [errno, ...]
        self.come_back = True

    def add(self, hci, device, device_link, driver_link):
        self.adapters[hci] = [device, device_link, driver_link]
        if driver_link:
            self.bound.setdefault(driver_link.rsplit("/", 1)[-1], set()).add(device)

    def add_uart(self, hci="hci0", device="serial0-0", driver="hci_uart_bcm"):
        self.add(hci, device, "../../../" + device,
                 "../../../../../../bus/serial/drivers/" + driver)

    def listdir(self, *parts):
        if parts == ("class", "bluetooth"):
            if not self.adapters:
                raise FileNotFoundError(errno.ENOENT, "No such file or directory")
            return list(self.adapters) + ["hci0:1" if "hci0" in self.adapters else "bnep0"]
        raise AssertionError("unexpected listdir %r" % (parts,))

    def readlink(self, *parts):
        if parts[:2] != ("class", "bluetooth") or parts[2] not in self.adapters:
            raise FileNotFoundError(errno.ENOENT, "No such file or directory")
        entry = self.adapters[parts[2]]
        link = {("device",): entry[1], ("device", "driver"): entry[2]}.get(parts[3:])
        if link is None:
            raise FileNotFoundError(errno.ENOENT, "No such file or directory")
        return link

    def lexists(self, *parts):
        if len(parts) == 5 and parts[:3] == ("bus", "serial", "drivers"):
            return parts[4] in self.bound.get(parts[3], set())
        raise AssertionError("unexpected lexists %r" % (parts,))

    def write(self, value, *parts):
        self.assertion(len(parts) == 5 and parts[:3] == ("bus", "serial", "drivers"), parts)
        driver, attr = parts[3], parts[4]
        self.assertion(attr in ("bind", "unbind"), parts)
        self.writes.append((attr, driver, value))
        failures = self.errors.get((driver, attr))
        if failures:
            code = failures.pop(0)
            raise OSError(code, os.strerror(code))
        if attr == "unbind":
            self.bound.get(driver, set()).discard(value)
            for hci in [h for h, e in self.adapters.items() if e[0] == value]:
                del self.adapters[hci]
        elif self.come_back:
            n = 0
            while "hci%d" % n in self.adapters:
                n += 1
            self.add("hci%d" % n, value, "../../../" + value,
                     "../../../../../../bus/serial/drivers/" + driver)

    @staticmethod
    def assertion(ok, what):
        if not ok:
            raise AssertionError("unexpected write to %r" % (what,))


class Clock:
    """A clock that sleep() moves forward (no real waiting)."""

    def __init__(self):
        self.now, self.sleeps = 1000.0, []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class QuietTest(unittest.TestCase):
    def setUp(self):
        self.lines = []
        patcher = mock.patch.object(btreset, "log", lambda text, problem=False:
                                    self.lines.append(("!" if problem else "") + text))
        patcher.start()
        self.addCleanup(patcher.stop)


class ControllersTest(QuietTest):
    def test_the_cardputer_chip(self):
        k = FakeKernel()
        k.add_uart()
        self.assertEqual(btreset.controllers(k), [("hci0", 0, "hci_uart_bcm", "serial0-0")])
        self.assertEqual(btreset.controllers(k)[0].device, "serial0-0")

    def test_none(self):
        self.assertEqual(btreset.controllers(FakeKernel()), [])       # no /sys/class/bluetooth
        self.assertEqual(btreset.adapters(FakeKernel()), [])

    def test_only_uart_adapters_with_plain_names(self):
        k = FakeKernel()
        k.add_uart("hci10", "serial1-0", "hci_uart_h5")
        k.add_uart("hci2")
        k.add("hci1", "1-1:1.0", "../../../1-1:1.0", "../../../../../bus/usb/drivers/btusb")
        k.add("hci3", "serial2-0", "../../../serial2-0", None)                  # no driver bound
        k.add("hci4", "serial3-0", "../../../serial3-0",
              "../../../../../../bus/platform/drivers/hci_uart_bcm")           # not serdev
        k.add("hci5", "serial4-0", "../../../serial4-0",
              "../../../../../../bus/serial/drivers/hci_uart_BCM")             # not a driver name
        k.add("hci6", "serial5-0", "../../../serial5-0", "hci_uart_bcm")       # link too short
        for n, device in enumerate(("-x", "a b", "..", "x" * 65, ""), 20):
            k.add("hci%d" % n, device, "../../../" + device, UART_DRIVER_LINK)
        k.adapters["hci12"] = ["serial9-0", "../../../serial9-0", UART_DRIVER_LINK]   # not bound
        found = btreset.controllers(k)
        self.assertEqual(found, [("hci2", 2, "hci_uart_bcm", "serial0-0"),
                                 ("hci10", 10, "hci_uart_h5", "serial1-0")])
        self.assertEqual(btreset.adapters(k)[:3], ["hci1", "hci2", "hci3"])
        self.assertNotIn("bnep0", btreset.adapters(k))


class ResetTest(QuietTest):
    def setUp(self):
        super().setUp()
        self.k = FakeKernel()
        self.k.add_uart()
        self.clock = Clock()

    def reset(self, found=None):
        found = btreset.controllers(self.k) if found is None else found
        return btreset.reset(self.k, found, sleep=self.clock.sleep, clock=self.clock)

    def test_unbind_wait_bind(self):
        self.assertEqual(self.reset(), btreset.OK)
        self.assertEqual(self.k.writes, [("unbind", "hci_uart_bcm", "serial0-0"),
                                         ("bind", "hci_uart_bcm", "serial0-0")])
        self.assertEqual(self.clock.sleeps, [btreset.UNBOUND_SECONDS])
        self.assertEqual(btreset.controllers(self.k), [("hci0", 0, "hci_uart_bcm", "serial0-0")])
        self.assertTrue(any("is back" in line for line in self.lines))

    def test_adapter_slow_to_come_back(self):
        self.k.come_back = False
        sleep = self.clock.sleep

        def later(seconds):
            sleep(seconds)
            if len(self.clock.sleeps) == 5:     # after a few polls
                self.k.add_uart()

        self.assertEqual(btreset.reset(self.k, btreset.controllers(self.k), sleep=later,
                                       clock=self.clock), btreset.OK)
        self.assertEqual(self.clock.sleeps[1:], [btreset.POLL_SECONDS] * 4)

    def test_adapter_never_comes_back(self):
        self.k.come_back = False
        self.assertEqual(self.reset(), btreset.FAILED)
        waited = sum(self.clock.sleeps) - btreset.UNBOUND_SECONDS
        self.assertGreaterEqual(waited, btreset.WAIT_SECONDS)
        self.assertLess(waited, btreset.WAIT_SECONDS + 1)
        self.assertTrue(self.lines[-1].startswith("!no Bluetooth adapter came back"))

    def test_unbind_refused(self):
        self.k.errors[("hci_uart_bcm", "unbind")] = [errno.EACCES]
        self.assertEqual(self.reset(), btreset.FAILED)
        self.assertEqual([w[0] for w in self.k.writes], ["unbind"])     # nothing else touched
        self.assertEqual(self.clock.sleeps, [])

    def test_bind_tried_again(self):
        self.k.errors[("hci_uart_bcm", "bind")] = [errno.ENODEV, errno.EAGAIN]
        self.assertEqual(self.reset(), btreset.OK)
        self.assertEqual([w[0] for w in self.k.writes], ["unbind", "bind", "bind", "bind"])

    def test_bind_that_never_works(self):
        self.k.errors[("hci_uart_bcm", "bind")] = [errno.ENODEV] * btreset.BIND_TRIES
        self.assertEqual(self.reset(), btreset.FAILED)
        self.assertEqual(len(self.k.writes), 1 + btreset.BIND_TRIES)
        self.assertLess(sum(self.clock.sleeps), btreset.UNBOUND_SECONDS + btreset.BIND_TRIES)  # no wait
        self.assertTrue(any("restart the CardputerZero" in line for line in self.lines))

    def test_already_bound_again_is_fine(self):
        self.k.errors[("hci_uart_bcm", "bind")] = [errno.EBUSY]
        self.k.come_back = False
        sleep = self.clock.sleep

        def someone_binds(seconds):
            sleep(seconds)
            if not self.k.adapters:
                self.k.add_uart()

        self.assertEqual(btreset.reset(self.k, btreset.controllers(self.k), sleep=someone_binds,
                                       clock=self.clock), btreset.OK)


class CheckTest(QuietTest):
    def setUp(self):
        super().setUp()
        self.k = FakeKernel()
        self.k.add_uart()
        self.asked, self.resets = [], []

    def check(self, *answers):
        answers = list(answers)

        def ask(index):
            self.asked.append(index)
            return answers.pop(0)

        def reset(sysfs, found):
            self.resets.append(found)
            return btreset.OK

        return btreset.check(self.k, ask=ask, reset_fn=reset)

    def test_alive(self):
        self.assertEqual(self.check(("answered", VERSION)), btreset.OK)
        self.assertEqual((self.asked, self.resets), ([0], []))
        self.assertIn("hci0 answers (manufacturer 0x000f)", self.lines)

    def test_two_silences_restart_it(self):
        self.check(("silent", None), ("silent", None))
        self.assertEqual(self.asked, [0, 0])
        self.assertEqual(self.resets, [[("hci0", 0, "hci_uart_bcm", "serial0-0")]])

    def test_one_silence_is_not_enough(self):
        self.check(("silent", None), ("answered", {"status": 1}))
        self.assertEqual(self.resets, [])
        self.assertIn("hci0 answers", self.lines)

    def test_cannot_ask(self):
        # Down (rfkill, powered off) or gone: not a stuck chip.
        self.check(("unknown", "Network is down"))
        self.assertEqual((self.asked, self.resets), ([0], []))
        self.assertIn("hci0 not checked: Network is down", self.lines)

    def test_no_uart_chip(self):
        k = FakeKernel()
        k.add("hci0", "1-1:1.0", "../../../1-1:1.0", "../../../../../bus/usb/drivers/btusb")
        self.k = k
        self.assertEqual(self.check(), btreset.OK)
        self.assertEqual(self.asked, [])


class FakeHciSocket:
    def __init__(self, inbox=(), send_error=None):
        self.inbox, self.send_error = list(inbox), send_error
        self.calls, self.closed = [], False

    def setsockopt(self, *args):
        self.calls.append(("setsockopt",) + args)

    def send(self, data):
        if self.send_error:
            raise OSError(self.send_error, os.strerror(self.send_error))
        self.calls.append(("send", bytes(data)))

    def settimeout(self, seconds):
        self.calls.append(("settimeout", seconds))

    def recv(self, size):
        if not self.inbox:
            raise socket.timeout("timed out")
        return self.inbox.pop(0)

    def close(self):
        self.closed = True


class ProbeTest(unittest.TestCase):
    def probe(self, sock, clock=None):
        self.opened = []

        def open_socket(index):
            self.opened.append(index)
            if isinstance(sock, Exception):
                raise sock
            return sock

        return btreset.probe(3, timeout=3.0, open_socket=open_socket, clock=clock or Clock())

    def test_answered(self):
        sock = FakeHciSocket([REFUSED[:2], bytes.fromhex("04 0e 04 01 07 08 00"), COMPLETE])
        self.assertEqual(self.probe(sock), ("answered", VERSION))
        self.assertEqual(self.opened, [3])
        filt = hidp.hci_event_filter(hidp.PROBE_EVENTS, hidp.OP_READ_LOCAL_VERSION)
        self.assertEqual(sock.calls[:2], [("setsockopt", hidp.SOL_HCI, hidp.HCI_FILTER, filt),
                                          ("send", COMMAND)])         # the filter first
        self.assertTrue(sock.closed)

    def test_silent(self):
        sock = FakeHciSocket()
        self.assertEqual(self.probe(sock), ("silent", None))
        self.assertIn(("settimeout", 3.0), sock.calls)
        self.assertTrue(sock.closed)

    def test_other_traffic_until_the_deadline(self):
        clock = Clock()
        sock = FakeHciSocket([bytes.fromhex("04 0e 04 01 07 08 00")] * 50)
        sock.recv = lambda size: clock.sleep(0.5) or bytes.fromhex("04 0e 04 01 07 08 00")
        self.assertEqual(self.probe(sock, clock), ("silent", None))
        self.assertTrue(sock.closed)

    def test_cannot_ask(self):
        down = FakeHciSocket(send_error=errno.ENETDOWN)
        kind, why = self.probe(down)
        self.assertEqual(kind, "unknown")
        self.assertIn(os.strerror(errno.ENETDOWN), why)
        self.assertTrue(down.closed)
        self.assertEqual(self.probe(OSError(errno.ENODEV, "No such device"))[0], "unknown")
        self.assertEqual(self.probe(AttributeError("BTPROTO_HCI"))[0], "unknown")


class MainTest(QuietTest):
    def test_fixed_actions_only(self):
        for argv in ([], ["reset-controller"], ["reset", "serial0-0"], ["check", "--sysfs=/tmp"],
                     ["RESET"], ["reset", ""], ["status"]):
            with mock.patch("sys.stderr"):
                self.assertEqual(btreset.main(argv), btreset.USAGE, argv)
        # Nothing but the action reaches it: no sysfs root, no device.
        self.assertEqual(list(inspect.signature(btreset.main).parameters), ["argv"])

    def test_root_only(self):
        with mock.patch.object(btreset.os, "geteuid", create=True, return_value=1000), \
                mock.patch.object(btreset, "Sysfs") as sysfs:
            self.assertEqual(btreset.main(["reset"]), btreset.FAILED)
            self.assertEqual(btreset.main(["check"]), btreset.FAILED)
        sysfs.assert_not_called()

    def run_as_root(self, argv, kernel):
        roots = []

        def make(root):
            roots.append(root)
            return kernel

        with mock.patch.object(btreset.os, "geteuid", create=True, return_value=0), \
                mock.patch.object(btreset, "Sysfs", side_effect=make), \
                mock.patch.dict(os.environ, {"SYSFS": "/tmp/fake", "AIRKEYS_SYSFS": "/tmp/fake"}), \
                mock.patch.object(btreset, "reset", return_value=btreset.OK) as reset:
            status = btreset.main(argv)
        self.assertEqual(roots, ["/sys"])               # always the real one
        return status, reset

    def test_reset(self):
        k = FakeKernel()
        k.add_uart()
        status, reset = self.run_as_root(["reset"], k)
        self.assertEqual(status, btreset.OK)
        reset.assert_called_once_with(k, [("hci0", 0, "hci_uart_bcm", "serial0-0")])

    def test_nothing_to_reset(self):
        k = FakeKernel()
        k.add("hci0", "1-1:1.0", "../../../1-1:1.0", "../../../../../bus/usb/drivers/btusb")
        status, reset = self.run_as_root(["reset"], k)
        self.assertEqual(status, btreset.NOT_UART)
        reset.assert_not_called()
        self.assertIn("hci0 not on a UART", self.lines[-1])
        status, _ = self.run_as_root(["reset"], FakeKernel())
        self.assertEqual(status, btreset.NOT_UART)
        self.assertIn("no Bluetooth adapter found", self.lines[-1])

    def test_check_always_succeeds(self):
        k = FakeKernel()
        k.add_uart()
        with mock.patch.object(btreset, "check", return_value=btreset.FAILED) as check:
            status, _ = self.run_as_root(["check"], k)
        self.assertEqual(status, btreset.OK)
        check.assert_called_once_with(k)


@unittest.skipUnless(hasattr(os, "symlink") and os.name == "posix", "needs POSIX symlinks")
class RealTreeTest(QuietTest):
    """Sysfs itself, on a real directory tree shaped like /sys."""

    def setUp(self):
        super().setUp()
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        dev = os.path.join(self.root, "devices/platform/soc/fe201000.serial/serial0/serial0-0")
        drv = os.path.join(self.root, "bus/serial/drivers/hci_uart_bcm")
        os.makedirs(os.path.join(dev, "bluetooth/hci0"))
        os.makedirs(drv)
        os.makedirs(os.path.join(self.root, "class/bluetooth"))
        os.symlink("../../devices/platform/soc/fe201000.serial/serial0/serial0-0/bluetooth/hci0",
                   os.path.join(self.root, "class/bluetooth/hci0"))
        os.symlink(UART_DEVICE_LINK, os.path.join(dev, "bluetooth/hci0/device"))
        os.symlink(UART_DRIVER_LINK, os.path.join(dev, "driver"))
        os.symlink("../../../../devices/platform/soc/fe201000.serial/serial0/serial0-0",
                   os.path.join(drv, "serial0-0"))
        for name in ("bind", "unbind"):
            open(os.path.join(drv, name), "w").close()
        self.drv = drv

    def test_controllers(self):
        self.assertEqual(btreset.controllers(btreset.Sysfs(self.root)),
                         [("hci0", 0, "hci_uart_bcm", "serial0-0")])

    def test_write(self):
        btreset.Sysfs(self.root).write("serial0-0", "bus", "serial", "drivers", "hci_uart_bcm", "unbind")
        with open(os.path.join(self.drv, "unbind")) as f:
            self.assertEqual(f.read(), "serial0-0")         # no newline, as "echo -n"

    def test_write_never_follows_a_symlink(self):
        target = os.path.join(self.root, "elsewhere")
        open(target, "w").close()
        os.remove(os.path.join(self.drv, "bind"))
        os.symlink(target, os.path.join(self.drv, "bind"))
        with self.assertRaises(OSError):
            btreset.Sysfs(self.root).write("serial0-0", "bus", "serial", "drivers", "hci_uart_bcm", "bind")
        with open(target) as f:
            self.assertEqual(f.read(), "")


@unittest.skipUnless(os.name == "posix" and shutil.which("sh"), "needs a POSIX shell")
class HelperScriptTest(unittest.TestCase):
    """The shell helper's new actions, run only where they cannot change
    anything: as a normal user (refused before anything else), and as root
    only in a test container without systemd (AIRKEYS_ROOT_E2E=1), where
    both stop before touching sysfs."""

    def run_helper(self, *args):
        r = subprocess.run(["sh", HELPER] + list(args), capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout + r.stderr

    def test_usage(self):
        for args in ([], ["reset-controller", "serial0-0"], ["check-controller", "x"], ["reset"],
                     ["reset-controller "]):
            code, out = self.run_helper(*args)
            self.assertEqual(code, 2, (args, out))
            self.assertIn("reset-controller|check-controller", out)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "as a normal user")
    def test_not_root(self):
        for action in ("reset-controller", "check-controller"):
            code, out = self.run_helper(action)
            self.assertEqual(code, 1, action)
            self.assertIn("run it as root", out)

    @unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() == 0
                         and os.environ.get("AIRKEYS_ROOT_E2E") == "1"
                         and not os.path.isdir("/run/systemd/system"),
                         "root in a test container without systemd (AIRKEYS_ROOT_E2E=1)")
    def test_root_without_systemd(self):
        code, out = self.run_helper("reset-controller")
        self.assertEqual(code, 1)
        self.assertIn("systemd is not running", out)
        code, out = self.run_helper("check-controller")
        self.assertEqual(code, 0)
        self.assertIn("nothing to check", out)


if __name__ == "__main__":
    unittest.main()
