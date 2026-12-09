"""Connection/pairing logic of airkeysd, run against stand-ins for dbus and
GLib (no Bluetooth, no D-Bus, no main loop): sources are only recorded, and
the tests fire them by hand."""

import collections
import errno
import importlib
import json
import os
import random
import socket
import struct
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys import hidp  # noqa: E402
sys.path.insert(1, os.path.dirname(__file__))
from test_hidp import (calls, down, encrypted, io_request, io_response, key_missing,  # noqa: E402
                       no_key, paired, refused, up)

A = "AA:AA:AA:AA:AA:AA"
B = "BB:BB:BB:BB:BB:BB"
CTRL, INTR = hidp.PSM_CONTROL, hidp.PSM_INTERRUPT
KEY = bytes([0, 0, 4, 0, 0, 0, 0, 0])      # a keyboard report: A pressed


class FakeGLib:
    IO_IN, IO_PRI, IO_OUT, IO_ERR, IO_HUP, IO_NVAL = 1, 2, 4, 8, 16, 32
    PRIORITY_HIGH = -100

    class MainLoop:
        def run(self):
            pass

        def quit(self):
            pass

    def __init__(self):
        self.sources = {}
        self.next_id = 1

    def _add(self, kind, arg, cb, data):
        sid = self.next_id
        self.next_id += 1
        self.sources[sid] = (kind, arg, cb, data)
        return sid

    def io_add_watch(self, fd, cond, cb, *data):
        return self._add("io", (fd, cond), cb, data)

    def timeout_add(self, ms, cb, *data):
        return self._add("timer", ms, cb, data)

    def timeout_add_seconds(self, seconds, cb, *data):
        return self._add("timer", seconds * 1000, cb, data)

    def source_remove(self, sid):
        if sid not in self.sources:
            raise AssertionError("GLib-CRITICAL: Source ID %s was not found" % sid)
        del self.sources[sid]
        return True

    def unix_signal_add(self, *args):
        return 0

    # --- test helpers
    def find(self, name):
        return [sid for sid, (_, _, cb, _) in self.sources.items() if cb.__name__ == name]

    def one(self, name):
        sids = self.find(name)
        assert len(sids) == 1, (name, sids)
        return sids[0]

    def fire(self, sid, cond=None):
        kind, arg, cb, data = self.sources[sid]
        keep = cb(arg[0], cond, *data) if kind == "io" else cb(*data)
        if not keep:
            self.sources.pop(sid, None)    # GLib destroys it (already gone is fine)
        return keep


class FakeDBusException(Exception):
    """Like dbus.DBusException: an optional D-Bus error name."""
    _dbus_error_name = None

    def __init__(self, *args, name=None):
        super().__init__(*args)
        if name is not None:
            self._dbus_error_name = name

    def get_dbus_name(self):
        return self._dbus_error_name


def load_daemon():
    """Import airkeys.daemon with stand-in dbus/gi modules, then put
    sys.modules back so nothing else sees them."""
    dbus = types.ModuleType("dbus")
    dbus.DBusException = FakeDBusException
    dbus.Boolean, dbus.String, dbus.UInt32 = bool, str, int
    dbus.Interface = mock.MagicMock()
    dbus.SystemBus = mock.MagicMock
    service = types.ModuleType("dbus.service")
    service.Object = type("Object", (), {"__init__": lambda self, *a, **k: None})
    service.method = lambda *a, **k: (lambda f: f)
    mainloop = types.ModuleType("dbus.mainloop")
    glib = types.ModuleType("dbus.mainloop.glib")
    glib.DBusGMainLoop = lambda **k: None
    dbus.service, dbus.mainloop, mainloop.glib = service, mainloop, glib
    gi = types.ModuleType("gi")
    repository = types.ModuleType("gi.repository")
    repository.GLib = FakeGLib()
    gi.repository = repository
    stubs = {"dbus": dbus, "dbus.service": service, "dbus.mainloop": mainloop,
             "dbus.mainloop.glib": glib, "gi": gi, "gi.repository": repository}
    for posix_only in ("grp", "fcntl"):
        try:
            importlib.import_module(posix_only)
        except ImportError:             # Windows
            stubs[posix_only] = types.ModuleType(posix_only)
    previous = {name: sys.modules.get(name) for name in list(stubs) + ["airkeys.daemon"]}
    sys.modules.update(stubs)
    sys.modules.pop("airkeys.daemon", None)
    try:
        return importlib.import_module("airkeys.daemon")
    finally:
        for name, module in previous.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


daemon = load_daemon()
daemon.log = lambda *args: None


class FakeSocket:
    next_fd = 100
    closed_order = []

    def __init__(self, name="sock"):
        FakeSocket.next_fd += 1
        self.fd = FakeSocket.next_fd
        self.name = name
        self.sent = []
        self.inbox = []
        self.closed = False
        self.blocking = True
        self.room = None          # None: unlimited; n: n more messages fit
        self.error = None         # errno raised by send()
        self.connect_result = errno.EINPROGRESS
        self.so_error = 0
        self.bind_error = None

    def fileno(self):
        return self.fd

    def setblocking(self, flag):
        self.blocking = flag

    def send(self, data):
        if self.closed:
            raise OSError(errno.EBADF, "closed")
        if self.error:
            raise OSError(self.error, os.strerror(self.error))
        if self.room is not None:
            if self.room <= 0:
                raise BlockingIOError(errno.EAGAIN, "full")
            self.room -= 1
        self.sent.append(bytes(data))
        return len(data)

    def recv(self, size):
        if self.inbox:
            return self.inbox.pop(0)
        raise BlockingIOError(errno.EAGAIN, "empty")

    def close(self):
        if not self.closed:
            FakeSocket.closed_order.append(self.name)
        self.closed = True

    def connect_ex(self, addr):
        self.connected_to = addr
        return self.connect_result

    def getsockopt(self, *args):
        return self.so_error

    def setsockopt(self, *args):
        self.options = getattr(self, "options", []) + [args]

    def bind(self, addr):
        if self.bind_error:
            raise OSError(self.bind_error, os.strerror(self.bind_error))
        self.bound = addr

    def listen(self, backlog):
        self.listening = True


class FakeServer:
    def __init__(self):
        self.queue = []

    def accept(self):
        return self.queue.pop(0)


class DaemonHarness(unittest.TestCase):
    """A daemon with stand-ins for BlueZ, the clock and GLib (no tests here)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        daemon.STATE_FILE = os.path.join(self.tmp.name, "state.json")
        self.glib = daemon.GLib = FakeGLib()
        self.props = {}                     # (addr, name) -> value
        self.adapter = {"Alias": "cardputer", "DiscoverableTimeout": 180}
        self.adapter_sets = []
        self.agent = []
        self.removed = []
        self.sockets = []
        self.accepted = []                  # incoming channels (some refused: closed)
        self.now = 100.0                    # the daemon's clock
        self.logs = []
        patcher = mock.patch.object(daemon, "log", lambda *a: self.logs.append(" ".join(map(str, a))))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.d = self.make_daemon({})

    def make_daemon(self, environ):
        """A daemon as if running, Bluetooth ready, with stand-ins for BlueZ.
        environ: its environment (the developer knobs)."""
        d = daemon.Daemon(environ)
        d.adapter_path = "/org/bluez/hci0"
        d.ready = d.adapter_ready = d.profile_registered = True
        d.set_adapter = self.set_adapter
        d.adapter_get = self.adapter.get
        d.device_prop = lambda addr, name: self.props.get((addr, name))
        d.device_alias = lambda addr: addr
        d.bluez_devices = self.bluez_devices
        d.register_agent = self.agent.append
        d.set_device_class = lambda: None
        d.trust = lambda addr: self.props.__setitem__((addr, "Trusted"), True)
        d._remove_device = lambda addr: self.removed.append(addr) or False
        d.l2cap_socket = self.new_socket
        d.open_early = lambda: None       # (its listening channels: BluezLifecycleTest)
        # Never a real raw HCI socket: on a machine with Bluetooth, a probe or
        # a QoS request would reach its real controller.
        d.hci_socket = self.no_hci_socket
        d.clock = lambda: self.now
        d.last_reconnect = -1000.0
        return d

    def bluez_devices(self):
        """BlueZ's devices, from self.props."""
        devices = {}
        for (addr, name), value in self.props.items():
            devices.setdefault(addr, {})[name] = value
        return devices

    @staticmethod
    def no_hci_socket(dev):
        raise OSError(errno.ENODEV, "No such device")

    def set_adapter(self, name, value):
        self.adapter_sets.append((name, value))
        self.adapter[name] = value

    def new_socket(self, name="out"):
        s = FakeSocket(name)
        self.sockets.append(s)
        return s

    def known(self, *addrs):
        """PCs paired through AirKeys' pairing mode."""
        for addr in addrs:
            self.props[(addr, "Paired")] = True
            self.props[(addr, "Trusted")] = True
            hosts = self.d.saved.setdefault("hosts", [])
            if addr not in hosts:
                hosts.append(addr)

    def incoming(self, addr, psm):
        server, sock = FakeServer(), FakeSocket("in-%s-%x" % (addr[:2], psm))
        server.queue.append((sock, (addr, psm)))
        self.accepted.append(sock)
        self.d._on_accept(None, FakeGLib.IO_IN, server, psm)
        return sock

    def connect_host(self, addr=A):
        self.known(addr)
        ctrl, intr = FakeSocket("ctrl"), FakeSocket("intr")
        self.d.attach(addr, ctrl, intr)
        return ctrl, intr

    def add_client(self):
        server, sock = FakeServer(), FakeSocket("client")
        server.queue.append((sock, None))
        self.d._on_client(None, FakeGLib.IO_IN, server)
        return sock

    def statuses(self, client):
        return [json.loads(m[1:]) for m in client.sent if m[:1] == b"J"]


class DaemonTest(DaemonHarness):
    # ------------------------------------------------------ pairing (#2, #10)
    def test_pairing_drops_current_host_and_reports_pairing(self):
        ctrl, intr = self.connect_host(A)
        self.d.saved["last_host"] = A
        self.d.set_pairing(True)
        self.assertEqual(self.d.state_name(), "pairing")
        self.assertIsNone(self.d.host)
        self.assertTrue(ctrl.closed and intr.closed)
        self.assertIn(("Pairable", True), self.adapter_sets)
        self.assertIn(("DiscoverableTimeout", daemon.PAIRING_SECONDS), self.adapter_sets)
        self.assertNotIn(("DiscoverableTimeout", 0), self.adapter_sets)
        self.assertEqual(self.adapter_sets[-1:], [("Discoverable", True)])
        # The old PC is not paged while pairing, even when asked to.
        self.d.reconnect(force=True)
        self.assertIsNone(self.d.connecting)

    def test_pairing_wins_over_connected_in_state(self):
        self.connect_host(A)
        self.d.pairing = True
        self.assertEqual(self.d.state_name(), "pairing")

    def test_pairing_cancels_outgoing_and_pending_connections(self):
        self.known(A, B)
        self.d.saved["last_host"] = A
        self.d.reconnect(force=True)
        out = self.d.connecting[1]
        half = self.incoming(B, CTRL)
        self.assertTrue(out.closed)               # the incoming one won
        self.d.set_pairing(True)
        self.assertTrue(half.closed)
        self.assertEqual(self.d.pending, {})
        self.assertEqual(self.glib.find("_on_pending_timeout"), [])

    def test_new_host_attaching_ends_pairing(self):
        self.d.discoverable_timeout = 60
        self.d.original_alias = "cardputer"
        self.d.set_pairing(True)
        self.adapter_sets.clear()
        self.incoming(B, CTRL)                    # unpaired: fine in pairing mode
        self.assertEqual(self.d.state_name(), "pairing")
        self.incoming(B, INTR)
        self.assertEqual(self.d.state_name(), "connected")
        self.assertFalse(self.d.pairing)
        self.assertEqual(self.d.saved["last_host"], B)
        self.assertEqual(self.agent[-1], False)
        for change in (("Discoverable", False), ("DiscoverableTimeout", 60), ("Alias", "cardputer")):
            self.assertIn(change, self.adapter_sets)
        # Pairable goes back to what the system had (unknown here: True).
        self.assertEqual([v for n, v in self.adapter_sets if n == "Pairable"][-1], True)
        self.assertNotIn("pairable_before", self.d.saved)
        self.assertEqual(self.d.saved["hosts"], [B])
        self.assertEqual(self.glib.find("_pairing_expired"), [])

    def test_leaving_pairing_reconnects_last_host(self):
        self.known(A)
        self.d.saved["last_host"] = A
        self.d.set_pairing(True)
        self.d.last_reconnect = -1000.0
        self.d.set_pairing(False)
        self.assertFalse(self.d.pairing)
        self.assertEqual(self.d.connecting[0], A)
        self.assertEqual(self.d.state_name(), "connecting")

    def test_pairing_timeout_ends_pairing(self):
        self.d.set_pairing(True)
        self.glib.fire(self.glib.one("_pairing_expired"))
        self.assertFalse(self.d.pairing)
        self.assertIn(("Discoverable", False), self.adapter_sets)

    def test_pair_off_when_not_pairing_changes_nothing(self):
        self.known(A)
        self.d.saved["last_host"] = A
        self.d.set_pairing(False)
        self.assertEqual(self.adapter_sets, [])
        self.assertIsNone(self.d.connecting)

    # ------------------------------------------------- adapter state (#3, #20)
    def setup_bluez(self, saved, **adapter):
        self.d.saved = dict(saved)
        self.adapter.update(adapter)
        self.d.find_adapter = lambda: "/org/bluez/hci0"
        self.d.setup_adapter()

    def test_setup_cleans_up_after_a_run_that_died_while_pairing(self):
        self.setup_bluez({"original_alias": "cardputer", "discoverable_timeout": 0,
                          "pairable_before": False},
                         Alias=daemon.APP_NAME, DiscoverableTimeout=daemon.PAIRING_SECONDS, Pairable=True)
        for change in (("Discoverable", False), ("Pairable", False), ("DiscoverableTimeout", 0),
                       ("Alias", "cardputer")):
            self.assertIn(change, self.adapter_sets)
        self.assertNotIn("pairable_before", self.d.saved)
        self.assertEqual(self.d.saved["discoverable_timeout"], 0)

    def test_setup_does_not_touch_pairable_outside_pairing(self):
        self.setup_bluez({}, Pairable=True)
        self.assertNotIn("Pairable", [name for name, _ in self.adapter_sets])

    def test_pairing_restores_system_pairable_off(self):
        self.adapter["Pairable"] = False
        self.d.set_pairing(True)
        self.assertEqual(self.adapter["Pairable"], True)
        self.d.set_pairing(False)
        self.assertEqual(self.adapter["Pairable"], False)
        self.assertNotIn("pairable_before", self.d.saved)

    def test_setup_remembers_system_alias_and_timeout(self):
        self.setup_bluez({}, Alias="my-cardputer", DiscoverableTimeout=60)
        self.assertEqual(self.d.saved["original_alias"], "my-cardputer")
        self.assertEqual(self.d.saved["discoverable_timeout"], 60)
        self.assertNotIn("Alias", [name for name, _ in self.adapter_sets])

    def test_setup_fixes_timeout_left_at_zero_by_0_1_0(self):
        self.setup_bluez({"original_alias": "cardputer"}, DiscoverableTimeout=0)
        self.assertEqual(self.d.saved["discoverable_timeout"], daemon.BLUEZ_DISCOVERABLE_TIMEOUT)
        self.assertIn(("DiscoverableTimeout", daemon.BLUEZ_DISCOVERABLE_TIMEOUT), self.adapter_sets)

    def test_device_paired_by_the_system_is_refused(self):
        # e.g. headphones or a phone paired from Settings (even trusted):
        # they must never receive keystrokes.
        self.props[(B, "Paired")] = True
        self.props[(B, "Trusted")] = True
        sock = self.incoming(B, CTRL)
        self.assertTrue(sock.closed)
        self.assertEqual(self.d.pending, {})

    def test_last_host_from_older_version_is_still_known(self):
        self.props[(A, "Paired")] = True
        self.d.saved = {"last_host": A}
        self.assertTrue(self.d.is_known_host(A))
        self.assertFalse(self.d.is_known_host(B))

    def test_host_unpaired_elsewhere_is_refused(self):
        self.known(A)
        self.props[(A, "Paired")] = False         # removed in Bluetooth settings
        self.assertFalse(self.d.is_known_host(A))

    def test_forgetting_last_pc_falls_back_to_another_known_one(self):
        self.known(A, B)
        self.d.saved["last_host"] = B
        self.d.forget(B)
        self.assertEqual(self.d.saved["last_host"], A)
        self.d.forget(A)
        self.assertNotIn("last_host", self.d.saved)

    def test_forget_removes_host_from_known_list(self):
        self.known(A, B)
        self.d.saved["last_host"] = A
        self.d.handle_client(b'J{"cmd": "forget"}')
        self.assertEqual(self.d.saved["hosts"], [B])
        self.assertFalse(self.d.is_known_host(A))

    # --------------------------------------------------- pending channels (#1)
    def test_half_open_incoming_channel_expires(self):
        self.known(A)
        self.d.saved["last_host"] = A
        sock = self.incoming(A, CTRL)
        self.assertEqual(self.d.state_name(), "connecting")
        self.d.reconnect(force=True)
        self.assertIsNone(self.d.connecting)      # the host is connecting to us
        self.glib.fire(self.glib.one("_on_pending_timeout"))
        self.assertTrue(sock.closed)
        self.assertEqual(self.d.pending, {})
        self.assertEqual(self.glib.find("_on_pending_lost"), [])
        self.assertEqual(self.d.state_name(), "idle")
        self.d.reconnect(force=True)
        self.assertEqual(self.d.connecting[0], A)

    def test_pending_channel_hangup_drops_it(self):
        self.known(A)
        sock = self.incoming(A, CTRL)
        self.glib.fire(self.glib.one("_on_pending_lost"), FakeGLib.IO_HUP)
        self.assertTrue(sock.closed)
        self.assertEqual(self.d.pending, {})
        self.assertEqual(self.glib.find("_on_pending_timeout"), [])

    def test_pending_halves_from_two_hosts_keep_the_newest(self):
        self.known(A, B)
        a_ctrl = self.incoming(A, CTRL)
        b_intr = self.incoming(B, INTR)
        self.assertTrue(a_ctrl.closed)
        self.assertEqual(list(self.d.pending), [INTR])
        b_ctrl = self.incoming(B, CTRL)
        self.assertEqual(self.d.host, B)
        self.assertIs(self.d.ctrl, b_ctrl)
        self.assertIs(self.d.intr, b_intr)
        self.assertEqual(self.glib.find("_on_pending_timeout") + self.glib.find("_on_pending_lost"), [])

    def test_disconnect_command_clears_pending(self):
        self.known(A)
        sock = self.incoming(A, CTRL)
        self.d.handle_client(b'J{"cmd": "disconnect"}')
        self.assertTrue(sock.closed)
        self.assertEqual(self.d.state_name(), "idle")

    # ------------------------------------------------------------ reports (#4)
    def test_a_channel_taken_back_before_it_is_accepted(self):
        server = mock.Mock()
        server.accept.side_effect = BlockingIOError(errno.EAGAIN, "nobody")
        self.assertTrue(self.d._on_accept(None, FakeGLib.IO_IN, server, CTRL))
        self.assertEqual((self.d.pending, self.logs), ({}, []))
        self.assertFalse(self.d.listen(CTRL).blocking)        # or it would wait for the next host

    def test_sockets_are_non_blocking(self):
        ctrl, intr = self.connect_host(A)
        self.assertFalse(ctrl.blocking or intr.blocking)

    def test_full_socket_keeps_key_release_until_writable(self):
        ctrl, intr = self.connect_host(A)
        press, release = bytes([0, 0, 4, 0, 0, 0, 0, 0]), bytes(8)
        intr.room = 1
        self.d.send_report(hidp.REPORT_KEYBOARD, press)
        self.d.send_report(hidp.REPORT_KEYBOARD, release)
        self.assertEqual(intr.sent, [hidp.input_message(1, press)])
        self.assertEqual(self.d.control.current[1], release)
        self.d.send_report(hidp.REPORT_MOUSE, bytes([0, 3, 0, 0, 0]))
        self.d.send_report(hidp.REPORT_MOUSE, bytes([0, 4, 0, 0, 0]))
        intr.room = None
        self.glib.fire(self.glib.one("_on_writable"), FakeGLib.IO_OUT)
        self.assertEqual(intr.sent[1:], [hidp.input_message(1, release),
                                         hidp.input_message(2, bytes([0, 4, 0, 0, 0]))])
        self.assertEqual(len(self.d.outbox), 0)
        self.assertNotIn("out", self.d.watches)
        self.assertEqual(self.glib.find("_on_writable"), [])

    def test_writable_without_room_backs_off_instead_of_spinning(self):
        ctrl, intr = self.connect_host(A)
        intr.room = 0
        self.d.send_report(hidp.REPORT_KEYBOARD, bytes(8))
        self.glib.fire(self.glib.one("_on_writable"), FakeGLib.IO_OUT)
        self.assertEqual(self.glib.find("_on_writable"), [])
        self.glib.fire(self.glib.one("_on_retry"))
        self.glib.one("_on_writable")
        intr.room = None
        self.glib.fire(self.glib.one("_on_writable"), FakeGLib.IO_OUT)
        self.assertEqual(intr.sent, [hidp.input_message(1, bytes(8))])

    def test_dead_link_on_send_detaches(self):
        ctrl, intr = self.connect_host(A)
        intr.error = errno.ENOTCONN
        self.d.send_report(hidp.REPORT_KEYBOARD, bytes([0, 0, 4, 0, 0, 0, 0, 0]))
        self.assertIsNone(self.d.host)
        self.assertEqual(len(self.d.outbox), 0)
        self.assertFalse(any(self.d.control.current[1]))
        self.assertEqual(self.glib.sources, {})

    # -------------------------------------------------------- app clients (#5)
    def test_dropping_client_removes_its_watch_first(self):
        sock = self.add_client()
        self.glib.one("_on_client_msg")
        sock.error = errno.EPIPE
        self.d.publish()
        self.assertTrue(sock.closed)
        self.assertEqual(self.d.clients, {})
        self.assertEqual(self.glib.find("_on_client_msg"), [])

    def test_busy_client_is_not_dropped(self):
        sock = self.add_client()
        sock.room = 0
        self.d.publish()
        self.assertIn(sock.fd, self.d.clients)

    def test_client_hangup(self):
        sock = self.add_client()
        self.glib.fire(self.glib.one("_on_client_msg"), FakeGLib.IO_HUP)   # recv: empty -> EAGAIN
        self.assertIn(sock.fd, self.d.clients)
        sock.recv = lambda size: b""
        self.glib.fire(self.glib.one("_on_client_msg"), FakeGLib.IO_HUP)
        self.assertEqual(self.d.clients, {})
        self.assertTrue(sock.closed)

    # ---------------------------------------------------- outgoing connect (#6)
    def start_reconnect(self):
        self.known(A)
        self.d.saved["last_host"] = A
        self.d.reconnect(force=True)
        self.glib.fire(self.glib.one("_on_connected"), FakeGLib.IO_OUT)   # control is up

    def test_failed_interrupt_connect_removes_only_live_sources(self):
        self.start_reconnect()
        intr = self.d.connecting[2]
        intr.so_error = errno.ECONNREFUSED
        self.glib.fire(self.glib.one("_on_connected"), FakeGLib.IO_OUT)   # no GLib-CRITICAL
        self.assertIsNone(self.d.connecting)
        self.assertEqual(self.glib.sources, {})

    def test_connect_timeout_removes_only_live_sources(self):
        self.start_reconnect()
        self.glib.fire(self.glib.one("_connect_timeout"))
        self.assertIsNone(self.d.connecting)
        self.assertEqual(self.glib.sources, {})

    def test_only_a_press_calls_the_pc(self):
        # Opening the menu with Ctrl+Alt+Esc called the last PC, and Enter on
        # it, to connect, then hung up.
        self.known(A)
        self.d.saved["last_host"] = A
        for msg in (b"K" + bytes([5, 0, 0, 0, 0, 0, 0, 0]), b"K" + bytes(8), b"M" + bytes(5),
                    b"C" + bytes(2)):
            self.d.handle_client(msg)
            self.assertIsNone(self.d.connecting, msg)
        for msg in (b"K" + KEY, b"K" + bytes([5, 0, 0, 0, 0, 0, 0, 41]),
                    b"M" + bytes([1, 0, 0, 0, 0]), b"M" + bytes([0, 0, 3, 0, 0]),
                    b"C" + bytes([0xE9, 0])):
            self.d.last_reconnect = -1000.0
            self.d.handle_client(msg)
            self.assertEqual(self.d.connecting[0], A, msg)
            self.d.disconnect()

    def test_outgoing_connect_attaches(self):
        self.start_reconnect()
        self.glib.fire(self.glib.one("_on_connected"), FakeGLib.IO_OUT)
        self.assertEqual(self.d.state_name(), "connected")
        self.assertEqual(self.glib.find("_connect_timeout"), [])

    # ------------------------------------------------------------ forget (#7)
    def test_forget_connected_host_sends_virtual_cable_unplug(self):
        ctrl, intr = self.connect_host(A)
        FakeSocket.closed_order.clear()
        self.d.saved["last_host"] = A
        self.d.handle_client(b'J{"cmd": "forget"}')
        self.assertEqual(ctrl.sent, [bytes([0x15])])
        self.assertEqual(FakeSocket.closed_order, ["intr", "ctrl"])
        self.assertNotIn("last_host", self.d.saved)
        self.assertEqual(self.removed, [])            # after a grace period
        self.glib.fire(self.glib.one("<lambda>"))
        self.assertEqual(self.removed, [A])

    def test_forget_disconnected_host_removes_at_once(self):
        self.d.saved["last_host"] = A
        self.d.handle_client(b'J{"cmd": "forget"}')
        self.assertEqual(self.removed, [A])

    def test_unplug_from_host_forgets_it(self):
        ctrl, intr = self.connect_host(A)
        ctrl.inbox.append(bytes([0x15]))
        keep = self.glib.fire(self.d.watches["ctrl"], FakeGLib.IO_IN | FakeGLib.IO_HUP)
        self.assertFalse(keep)
        self.assertIsNone(self.d.host)
        self.assertEqual(self.removed, [A])
        self.assertEqual(self.glib.sources, {})

    # ------------------------------------------------- release on exit (#8)
    def test_app_exit_while_disconnected_does_not_page_the_pc(self):
        sock = self.add_client()
        self.known(A)
        self.d.saved["last_host"] = A
        self.d.control.current[hidp.REPORT_MOUSE] = bytes([0, 5, 0, 0, 0])
        self.d.drop_client(sock.fd)
        self.assertIsNone(self.d.connecting)
        self.assertFalse(any(self.d.control.current[hidp.REPORT_MOUSE]))

    def test_app_exit_while_connected_releases_keys(self):
        ctrl, intr = self.connect_host(A)
        sock = self.add_client()
        self.d.send_report(hidp.REPORT_KEYBOARD, bytes([2, 0, 4, 0, 0, 0, 0, 0]))
        self.d.drop_client(sock.fd)
        self.assertEqual(intr.sent[-1], hidp.input_message(1, bytes(8)))

    def test_detach_clears_reports(self):
        ctrl, intr = self.connect_host(A)
        self.d.send_report(hidp.REPORT_KEYBOARD, bytes([2, 0, 4, 0, 0, 0, 0, 0]))
        self.d.detach()
        self.assertFalse(any(self.d.control.current[hidp.REPORT_KEYBOARD]))

    # ------------------------------------------------------ PC system (0.2.0)
    def pair_new(self, addr, system=None):
        """Pairing mode (with the system the app sent), then addr attaches."""
        cmd = {"cmd": "pair", "on": True}
        if system is not None:
            cmd["system"] = system
        self.d.handle_client(b"J" + json.dumps(cmd).encode())
        self.incoming(addr, CTRL)
        self.incoming(addr, INTR)
        self.assertEqual(self.d.host, addr)

    def test_new_pc_gets_the_chosen_system(self):
        self.pair_new(B, "linux")
        self.assertEqual(self.d.saved["pcs"][B], {"system": "linux"})
        self.assertEqual(self.d.status()["system"], "linux")
        with open(daemon.STATE_FILE) as f:
            saved = json.load(f)
        self.assertEqual(saved["pcs"], {B: {"system": "linux"}})
        self.assertEqual(saved["hosts"], [B])           # still a list of addresses
        self.assertFalse(self.d.pairing)
        self.assertEqual((self.d.pair_system, self.d.pair_addrs), ("windows", set()))

    def test_windows_choice_is_stored_too(self):
        self.pair_new(B, "windows")
        self.assertEqual(self.d.saved["pcs"][B], {"system": "windows"})

    def test_new_phone_gets_android(self):
        self.pair_new(B, "android")
        self.assertEqual(self.d.saved["pcs"][B], {"system": "android"})
        self.assertEqual(self.d.status()["system"], "android")

    def test_known_pc_reconnecting_while_pairing_keeps_its_system(self):
        self.known(A)
        self.d.saved["pcs"] = {A: {"system": "linux"}}
        self.pair_new(A, "windows")                     # A came back, not a new PC
        self.assertEqual(self.d.pc_system(A), "linux")
        self.known(B)
        self.pair_new(B, "linux")                       # B: known, no entry (0.1.1)
        self.assertEqual(self.d.pc_system(B), "windows")
        self.assertNotIn(B, self.d.saved["pcs"])

    def test_known_pc_paired_again_in_the_window_gets_the_chosen_system(self):
        self.known(A)
        self.d.set_pairing(True, "linux")
        agent = daemon.Agent(None, daemon.AGENT_PATH, self.d)
        agent._check("/org/bluez/hci0/dev_AA_AA_AA_AA_AA_AA", "confirmation")
        self.assertEqual(self.d.pair_addrs, {A})
        self.incoming(A, CTRL)
        self.incoming(A, INTR)
        self.assertEqual(self.d.pc_system(A), "linux")

    def test_agent_outside_pairing_adds_nothing(self):
        agent = daemon.Agent(None, daemon.AGENT_PATH, self.d)
        with self.assertRaises(daemon.Rejected):
            agent._check("/org/bluez/hci0/dev_BB_BB_BB_BB_BB_BB", "confirmation")
        self.assertEqual(self.d.pair_addrs, set())

    def test_missing_or_unknown_system_in_pair_means_windows(self):
        for system in (None, "beos", "Linux", ["linux"], {"x": 1}, 3):
            self.setUp()
            self.pair_new(B, system)
            self.assertEqual(self.d.saved["pcs"][B], {"system": "windows"}, system)

    def test_cancel_and_timeout_clear_the_choice(self):
        self.d.set_pairing(True, "linux")
        self.d.pair_addrs.add(A)
        self.d.set_pairing(False)
        self.assertEqual((self.d.pair_system, self.d.pair_addrs), ("windows", set()))
        self.d.set_pairing(True, "linux")
        self.glib.fire(self.glib.one("_pairing_expired"))
        self.assertEqual(self.d.pair_system, "windows")
        # A known PC connecting afterwards is no new PC.
        self.known(A)
        self.incoming(A, CTRL)
        self.incoming(A, INTR)
        self.assertNotIn("pcs", self.d.saved)

    def test_system_command_changes_the_connected_pc(self):
        self.connect_host(A)
        self.known(B)
        client = self.add_client()
        self.d.handle_client(b'J{"cmd": "system", "value": "linux"}')
        self.assertEqual(self.d.saved["pcs"], {A: {"system": "linux"}})
        self.assertEqual(self.statuses(client)[-1]["system"], "linux")
        with open(daemon.STATE_FILE) as f:
            self.assertEqual(json.load(f)["pcs"], {A: {"system": "linux"}})
        self.d.handle_client(b'J{"cmd": "system", "value": "windows"}')
        self.assertEqual(self.d.pc_system(A), "windows")

    def test_system_command_while_idle_changes_the_last_pc(self):
        self.known(A, B)
        self.d.saved["last_host"] = B
        self.d.handle_client(b'J{"cmd": "system", "value": "linux"}')
        self.assertEqual(self.d.saved["pcs"], {B: {"system": "linux"}})
        self.assertEqual(self.d.status()["system"], "linux")
        self.assertIsNone(self.d.connecting)            # it pages nobody

    def test_bad_system_value_is_ignored_but_published(self):
        self.connect_host(A)
        client = self.add_client()
        before = len(client.sent)
        for value in ("beos", None, ["linux"], 1):
            self.d.handle_client(b"J" + json.dumps({"cmd": "system", "value": value}).encode())
        self.assertEqual(len(client.sent), before + 4)  # the app undoes its guess
        self.assertNotIn("pcs", self.d.saved)
        self.assertEqual(self.statuses(client)[-1]["system"], "windows")

    def test_system_command_without_a_pc(self):
        client = self.add_client()
        self.d.handle_client(b'J{"cmd": "system", "value": "linux"}')
        self.assertNotIn("pcs", self.d.saved)
        self.assertFalse(os.path.exists(daemon.STATE_FILE))
        st = self.statuses(client)[-1]
        self.assertIsNone(st["system"])
        self.assertEqual(st["pcs"], 0)

    def test_forget_removes_the_pc_system(self):
        self.known(A, B)
        self.d.saved["pcs"] = {A: {"system": "linux"}, B: {"system": "linux"}}
        self.d.forget(A)
        self.assertEqual(self.d.saved["pcs"], {B: {"system": "linux"}})
        self.d.saved["last_host"] = B
        self.d.handle_client(b'J{"cmd": "forget"}')
        self.assertEqual(self.d.saved["pcs"], {})

    def test_unplug_from_host_removes_the_pc_system(self):
        ctrl, intr = self.connect_host(A)
        self.d.saved["pcs"] = {A: {"system": "linux"}}
        ctrl.inbox.append(bytes([0x15]))
        self.glib.fire(self.d.watches["ctrl"], FakeGLib.IO_IN | FakeGLib.IO_HUP)
        self.assertEqual(self.d.saved["pcs"], {})

    def test_pcs_from_0_1_1_count_as_windows(self):
        self.props[(A, "Paired")] = True
        for saved in ({"hosts": [A], "last_host": A}, {"last_host": A}):
            self.d.saved = dict(saved)
            self.assertEqual(self.d.pc_system(A), "windows")
            st = self.d.status()
            self.assertEqual((st["system"], st["last_host"], st["pcs"]), ("windows", A, 1))
            self.assertTrue(self.d.set_pc_system(A, "linux"))
            self.assertEqual(self.d.status()["system"], "linux")

    def test_damaged_pcs_mean_windows(self):
        self.known(A)
        self.d.saved["last_host"] = A
        for pcs in ([], "x", 3, None, True, {A: "linux"}, {A: []}, {A: {"system": "beos"}},
                    {A: {"system": ["linux"]}}, {A: {"system": None}}, {A: {}}, {B: {"system": "linux"}}):
            self.d.saved["pcs"] = pcs
            self.assertEqual(self.d.pc_system(A), "windows", pcs)
            self.assertEqual(self.d.status()["system"], "windows", pcs)
            self.d.forget_host("CC:CC:CC:CC:CC:CC")     # must not crash either
            self.assertTrue(self.d.set_pc_system(A, "linux"), pcs)
            self.assertEqual(self.d.pc_system(A), "linux", pcs)
        self.assertEqual(self.d.pc_system(None), "windows")
        self.assertEqual(self.d.pc_system(3), "windows")

    def test_other_keys_of_an_entry_survive(self):
        # A newer version may store more per PC: keep it.
        self.known(A)
        self.d.saved["pcs"] = {A: {"system": "mac", "layout": "us"}}
        self.assertEqual(self.d.pc_system(A), "windows")
        self.d.set_pc_system(A, "linux")
        self.assertEqual(self.d.saved["pcs"][A], {"system": "linux", "layout": "us"})

    def test_only_known_pcs_get_a_system(self):
        self.assertFalse(self.d.set_pc_system(B, "linux"))
        self.assertFalse(self.d.set_pc_system(None, "linux"))
        self.known(A)
        self.assertFalse(self.d.set_pc_system(A, "beos"))
        self.assertNotIn("pcs", self.d.saved)

    def test_status_without_pcs(self):
        st = self.d.status()
        self.assertIsNone(st["system"])
        self.assertEqual(st["pcs"], 0)

    def test_status_counts_pcs(self):
        self.known(A, B)
        self.assertEqual(self.d.status()["pcs"], 2)

    def test_damaged_hosts_list(self):
        self.d.saved = {"hosts": 5, "last_host": A}
        self.assertEqual(self.d.known_hosts(), [A])
        self.d.saved = {"hosts": [A, 3, None, B]}
        self.assertEqual(self.d.known_hosts(), [A, B])
        self.d.saved = {"hosts": "AA:AA:AA:AA:AA:AA"}
        self.assertEqual(self.d.known_hosts(), [])
        self.assertEqual(self.d.status()["pcs"], 0)

    def test_state_round_trip_keeps_unknown_keys(self):
        self.known(A)
        self.d.saved["future"] = {"x": 1}
        self.d.set_pc_system(A, "linux")
        self.d.save_state()
        again = daemon.Daemon()
        self.assertEqual(again.saved["future"], {"x": 1})
        self.assertEqual(again.pc_system(A), "linux")
        self.assertEqual(again.saved["hosts"], [A])


# ------------------------------------------ Bluetooth comes and goes (0.2.0)
def not_permitted():
    """What RegisterProfile raises while bluetoothd's input plugin is loaded."""
    return FakeDBusException("UUID already registered", name="org.bluez.Error.NotPermitted")


class FakeProfileManager:
    """org.bluez.ProfileManager1: the next RegisterProfile calls raise
    `failures` in turn, then it succeeds."""

    def __init__(self):
        self.failures = []
        self.registered = []          # every RegisterProfile call
        self.unregistered = []

    def RegisterProfile(self, path, uuid, options):
        self.registered.append((path, uuid))
        if self.failures:
            raise self.failures.pop(0)

    def UnregisterProfile(self, path):
        self.unregistered.append(path)


class BluezLifecycleTest(DaemonHarness):
    """airkeysd before the Bluetooth setup, and while bluetoothd restarts."""

    def setUp(self):
        super().setUp()
        self.pm = FakeProfileManager()
        self.bluez_up = True
        self.adapters = ["/org/bluez/hci0"]
        self.starting(self.d)

    def starting(self, d):
        """d as when airkeysd has just started: nothing set up yet."""
        d.ready = d.adapter_ready = d.profile_registered = False
        d.adapter_path = None
        del d.open_early
        d.profile_manager = lambda: self.pm
        d.find_adapter = self.find_adapter
        return d

    def find_adapter(self):
        if not self.bluez_up:
            raise RuntimeError("bluetoothd is not running")
        if not self.adapters:
            raise RuntimeError("No Bluetooth adapter found")
        return self.adapters[0]

    def not_ready_logs(self):
        return [line for line in self.logs if "not ready" in line]

    def timer_ms(self, name):
        return self.glib.sources[self.glib.one(name)][1]

    def restart_bluetoothd(self):
        """bluetoothd leaves the bus and comes back (e.g. the setup's restart)."""
        self.d._on_bluez_owner(daemon.BLUEZ, ":1.4", "")
        self.d._on_bluez_owner(daemon.BLUEZ, "", ":1.9")

    def test_input_plugin_owning_hid_keeps_airkeysd_up_until_the_setup(self):
        # The 0.1.1 restart loop: RegisterProfile refused with NotPermitted.
        client = self.add_client()
        self.known(A)
        self.d.saved["last_host"] = A
        self.pm.failures = [not_permitted(), not_permitted()]
        self.assertFalse(self.d.bring_up())
        self.assertFalse(self.d.ready)
        st = self.statuses(client)[-1]
        self.assertEqual((st["state"], st["error"]), ("idle", "hid_busy"))
        self.assertEqual(self.d.servers, {})
        self.assertEqual(len(self.not_ready_logs()), 1)
        self.assertIn("UUID already registered", self.not_ready_logs()[0])
        self.assertEqual(self.timer_ms("_on_bluez_timer"), daemon.BLUEZ_RETRY_SECONDS * 1000)
        # The slow retry: still taken, not logged again, retried again later.
        self.glib.fire(self.glib.one("_on_bluez_timer"))
        self.assertEqual(len(self.pm.registered), 2)
        self.assertEqual(len(self.not_ready_logs()), 1)
        self.assertEqual(self.timer_ms("_on_bluez_timer"), daemon.BLUEZ_RETRY_SECONDS * 1000)
        # Meanwhile nothing pages the PC or enters pairing mode.
        self.d.reconnect(force=True)
        self.d.handle_client(b'J{"cmd": "connect"}')
        self.assertIsNone(self.d.connecting)
        self.d.handle_client(b'J{"cmd": "pair", "on": true, "system": "linux"}')
        self.assertFalse(self.d.pairing)
        self.assertNotIn(("Discoverable", True), self.adapter_sets)
        self.assertEqual(self.statuses(client)[-1]["state"], "idle")
        # The user applies the setup: the helper restarts bluetoothd without
        # its input plugin, and airkeysd recovers by itself.
        self.restart_bluetoothd()
        self.assertEqual(self.timer_ms("_on_bluez_timer"), daemon.BLUEZ_SETTLE_SECONDS * 1000)
        self.glib.fire(self.glib.one("_on_bluez_timer"))
        self.assertTrue(self.d.ready)
        self.assertEqual(self.pm.registered[-1], (daemon.PROFILE_PATH, hidp.HID_UUID))
        self.assertEqual(sorted(self.d.servers), [CTRL, INTR])
        for psm, server in self.d.servers.items():
            self.assertEqual(server.bound, (daemon.BDADDR_ANY, psm))
            self.assertTrue(server.listening)
        self.assertEqual(len(self.glib.find("_on_accept")), 2)
        self.assertIsNone(self.statuses(client)[-1]["error"])
        self.assertEqual(self.glib.find("_on_bluez_timer"), [])
        self.assertTrue(any("bluez ready" in line for line in self.logs))
        # And pages the last PC, as at start.
        self.glib.fire(self.glib.one("_reconnect_when_ready"))
        self.assertEqual(self.d.connecting[0], A)

    # ---- our channels first: bluetoothd with its input plugin, and no setup
    def owner(self, name):
        """Who is org.bluez on the bus ("" = nobody); what systemd is told."""
        def get(_):
            if not name:
                raise FakeDBusException("no owner", name=daemon.NO_OWNER)
            return name
        self.d.bus.get_name_owner = get

    def told(self):
        sent = []
        patcher = mock.patch.object(daemon, "notify", lambda text, fds=(): sent.append((text, list(fds))))
        patcher.start()
        self.addCleanup(patcher.stop)
        return sent

    def test_first_beside_the_input_plugin(self):
        sent = self.told()
        self.owner("")
        self.d.open_channels()                    # before bluetoothd, as its unit starts it
        self.assertTrue(self.d.first)
        fds = [self.d.servers[psm].fd for psm in (CTRL, INTR)]
        self.assertEqual(sent, [("FDSTORE=1\nFDNAME=hid", fds)])
        self.owner(":1.4")
        self.pm.failures = [not_permitted()]
        self.assertTrue(self.d.bring_up())
        self.assertEqual([uuid for _, uuid in self.pm.registered], [hidp.HID_UUID, daemon.PRIVATE_UUID])
        self.assertTrue(self.d.beside_input)
        self.assertIsNone(self.d.error)
        self.assertEqual(len(self.glib.find("_on_accept")), 2)
        # bluetoothd restarts: still first, not kept twice. Without its
        # plugin (the setup), the same UUID as ever.
        self.restart_bluetoothd()
        self.owner(":1.9")
        self.glib.fire(self.glib.one("_on_bluez_timer"))
        self.assertTrue(self.d.ready)
        self.assertEqual((self.pm.registered[-1][1], self.d.beside_input), (hidp.HID_UUID, False))
        self.assertEqual(len(sent), 1)

    def test_second_until_bluetoothd_restarts(self):
        sent = self.told()
        self.owner(":1.4")
        self.d.open_early()
        self.pm.failures = [not_permitted()] * 3
        self.assertFalse(self.d.bring_up())
        # Out of its way: no channels, and no record for a PC to find.
        self.assertEqual((self.d.servers, self.glib.find("_on_accept")), ({}, []))
        self.assertEqual((self.d.error, sent), ("hid_busy", [("FDSTOREREMOVE=1\nFDNAME=hid", [])]))
        self.glib.fire(self.glib.one("_on_bluez_timer"))       # the same bluetoothd
        self.assertEqual([uuid for _, uuid in self.pm.registered], [hidp.HID_UUID] * 2)
        self.owner("")
        self.d._on_bluez_owner(daemon.BLUEZ, ":1.4", "")
        self.assertTrue(self.d.first)
        self.owner(":1.9")
        self.d._on_bluez_owner(daemon.BLUEZ, "", ":1.9")
        self.glib.fire(self.glib.one("_on_bluez_timer"))
        self.assertTrue(self.d.ready and self.d.first)
        self.assertEqual(self.pm.registered[-1][1], daemon.PRIVATE_UUID)
        self.assertEqual(sent[-1][0], "FDSTORE=1\nFDNAME=hid")

    def test_second_to_a_bluetoothd_that_restarted_at_once(self):
        # It is back before we hear that it left: which of the two opened its
        # channels first is not known, so not ours.
        self.told()
        self.owner(":1.4")
        self.pm.failures = [not_permitted()] * 2
        self.d.bring_up()
        self.owner(":1.9")
        self.restart_bluetoothd()
        self.glib.fire(self.glib.one("_on_bluez_timer"))
        self.assertEqual((self.d.error, self.d.servers), ("hid_busy", {}))

    def test_first_only_if_the_bus_says_so(self):
        self.told()
        self.d.bus.get_name_owner = mock.Mock(side_effect=FakeDBusException("no answer"))
        with self.assertRaises(FakeDBusException):
            self.d.open_channels()
        self.owner(":1.4")                        # it may have been there all along
        self.assertFalse(self.d.are_first())

    def test_the_channels_systemd_kept(self):
        sent = self.told()
        self.owner(":1.4")
        kept = {CTRL: self.new_socket(), INTR: self.new_socket()}
        with mock.patch.object(daemon, "kept_channels", lambda: dict(kept)):
            self.d.open_channels()
        self.assertEqual((self.d.servers, self.d.first, sent), (kept, True, []))
        self.assertEqual(len(self.glib.find("_on_accept")), 2)

    def test_only_one_kept(self):
        self.told()
        self.owner(":1.4")
        with mock.patch.object(daemon, "kept_channels", lambda: {CTRL: self.new_socket()}):
            self.d.open_channels()
        self.assertEqual((sorted(self.d.servers), self.d.first), ([CTRL, INTR], False))

    def test_gives_way_to_an_input_device_until_the_setup(self):
        sent = self.told()
        self.owner("")
        self.d.open_channels()
        socks = list(self.d.servers.values())
        self.owner(":1.4")
        self.props.update({(B, "Paired"): True, (B, "Class"): 0x2540, (B, "UUIDs"): [hidp.HID_UUID]})
        self.pm.failures = [not_permitted()] * 2
        self.assertFalse(self.d.bring_up())
        self.assertEqual((self.d.error, self.d.servers, self.d.first), ("hid_busy", {}, False))
        self.assertTrue(all(s.closed for s in socks))
        self.assertEqual(self.glib.find("_on_accept"), [])
        self.assertEqual(sent[-1], ("FDSTOREREMOVE=1\nFDNAME=hid", []))
        self.glib.fire(self.glib.one("_on_bluez_timer"))      # again
        self.assertEqual((self.d.error, self.d.servers), ("hid_busy", {}))
        self.assertNotIn(daemon.PRIVATE_UUID, [uuid for _, uuid in self.pm.registered])
        self.glib.fire(self.glib.one("_on_bluez_timer"))      # the setup is done: no plugin
        self.assertTrue(self.d.ready)
        self.assertEqual(self.pm.registered[-1][1], hidp.HID_UUID)

    def test_a_pc_of_airkeys_comes_first(self):
        self.told()
        self.owner("")
        self.known(A)
        self.props.update({(B, "Paired"): True, (B, "Class"): 0x2540, (B, "UUIDs"): [hidp.HID_UUID]})
        self.pm.failures = [not_permitted()]
        self.d.open_early()
        self.assertTrue(self.d.bring_up())
        self.assertTrue(self.d.first and self.d.beside_input)

    def test_an_input_device_is_for_bluetoothd(self):
        # A keyboard of the CardputerZero itself comes to us, as we are first.
        calls = mock.Mock()
        self.d.bluez_iface = lambda path, iface: calls
        self.props.update({(B, "Paired"): True, (B, "Class"): 0x2540, (B, "UUIDs"): [hidp.HID_UUID]})
        self.assertTrue(self.d.bring_up())
        self.d.beside_input = True
        for pairing in (False, True):             # also while a new PC may come
            self.d.pairing = pairing
            calls.reset_mock()
            socks = [self.incoming(B, psm) for psm in (CTRL, INTR)]
            self.assertTrue(all(s.closed for s in socks))
            self.assertEqual((self.d.host, self.d.pending), (None, {}))
            self.assertEqual([c.args for c in calls.ConnectProfile.call_args_list], [(hidp.HID_UUID,)])
        self.d.pairing = False
        # A PC is not one, nor anything else once the setup is done.
        self.known(A)
        self.props.update({(A, "Paired"): True, (A, "Class"): 0x10C})
        self.assertFalse(self.d.is_input_device(A))
        self.d.beside_input = False
        calls.reset_mock()
        self.incoming(B, CTRL)
        calls.ConnectProfile.assert_not_called()

    def test_telling_systemd(self):
        # The real thing, with ordinary sockets: descriptors go to systemd and
        # come back, and nothing happens without it.
        path = os.path.join(self.tmp.name, "notify")
        with mock.patch.dict(os.environ):
            os.environ.pop("NOTIFY_SOCKET", None)
            daemon.notify("READY=1")
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as systemd:
                systemd.bind(path)
                systemd.settimeout(5)
                os.environ["NOTIFY_SOCKET"] = path
                daemon.notify("READY=1")
                self.assertEqual(systemd.recv(100), b"READY=1")
                daemon.notify("FDSTORE=1", [systemd.fileno()])
                data, fds, _, _ = socket.recv_fds(systemd, 100, 4)
                self.assertEqual((data, len(fds)), (b"FDSTORE=1", 1))
                os.close(fds[0])
            daemon.notify("READY=1")              # nobody there: said, never raised
        self.assertIn("telling systemd:", self.logs[-1])
        self.assertEqual(daemon.kept_channels({}), {})
        self.assertEqual(daemon.kept_channels({"LISTEN_PID": "1", "LISTEN_FDS": "2"}), {})
        ours = {"LISTEN_PID": str(os.getpid()), "LISTEN_FDS": "0"}
        daemon.kept_channels(ours)
        self.assertNotIn("LISTEN_PID", ours)      # taken once: later those numbers are other files

    def test_run_does_not_exit_before_the_setup(self):
        d = self.d
        d.serve = lambda: None
        d.bus = mock.MagicMock()
        self.pm.failures = [not_permitted()]
        with mock.patch.object(daemon.ipc, "SOCKET_PATH", os.path.join(self.tmp.name, "hid.sock")):
            d.run()                       # returns: the fake main loop does not block
            self.assertEqual((d.ready, d.error), (False, "hid_busy"))
            self.assertIs(d.profile.daemon, d)
            self.glib.one("_on_bluez_timer")
            d.stop()
        # Nothing of ours to take back from a bluetoothd that refused us.
        self.assertEqual(self.pm.unregistered, [])

    def test_stop_unregisters_the_profile(self):
        self.assertTrue(self.d.bring_up())
        with mock.patch.object(daemon.ipc, "SOCKET_PATH", os.path.join(self.tmp.name, "hid.sock")):
            self.d.stop()
        self.assertEqual(self.pm.unregistered, [daemon.PROFILE_PATH])

    def test_bluetoothd_missing_at_start(self):
        self.bluez_up = False
        client = self.add_client()
        self.assertFalse(self.d.bring_up())
        self.assertIsNone(self.statuses(client)[-1]["error"])    # nothing for the user to do
        self.assertIn("bluetoothd is not running", self.not_ready_logs()[0])
        self.assertEqual(self.pm.registered, [])
        self.bluez_up = True
        self.d._on_bluez_owner(daemon.BLUEZ, "", ":1.2")
        self.glib.fire(self.glib.one("_on_bluez_timer"))
        self.assertTrue(self.d.ready)
        self.assertEqual(self.d.adapter_path, "/org/bluez/hci0")

    def test_other_names_on_the_bus_are_ignored(self):
        self.assertTrue(self.d.bring_up())
        self.d._on_bluez_owner("org.example.Other", ":1.4", "")
        self.assertTrue(self.d.ready)
        self.assertEqual(self.glib.find("_on_bluez_timer"), [])

    def test_hid_channels_taken_count_as_setup_needed(self):
        binds = [errno.EADDRINUSE]
        made = []

        def l2cap_socket():
            s = self.new_socket("server")
            s.bind_error = binds.pop(0) if binds else None
            made.append(s)
            return s

        self.d.l2cap_socket = l2cap_socket
        client = self.add_client()
        self.assertFalse(self.d.bring_up())
        self.assertEqual(self.statuses(client)[-1]["error"], "hid_busy")
        self.assertTrue(made[0].closed)
        self.assertEqual(self.d.servers, {})
        self.assertIn("PSM 17/19", self.not_ready_logs()[0])
        self.glib.fire(self.glib.one("_on_bluez_timer"))
        self.assertTrue(self.d.ready)
        self.assertEqual(len(self.pm.registered), 1)      # the profile was not asked again
        self.assertEqual(sorted(self.d.servers), [CTRL, INTR])
        self.assertIsNone(self.statuses(client)[-1]["error"])

    def test_hid_channels_that_cannot_be_opened_have_their_own_code(self):
        # E.g. CAP_NET_BIND_SERVICE taken from the unit: not the setup's
        # business, but the app must say why no PC connects ("press any key"
        # would do nothing: nothing pages a PC until airkeysd is ready).
        binds = [errno.EACCES]

        def l2cap_socket():
            s = self.new_socket("server")
            s.bind_error = binds.pop(0) if binds else None
            return s

        self.d.l2cap_socket = l2cap_socket
        client = self.add_client()
        self.assertFalse(self.d.bring_up())
        self.assertEqual(self.statuses(client)[-1]["error"], daemon.CHANNELS_FAILED)
        self.assertEqual(len(self.not_ready_logs()), 1)
        self.assertIn("cannot open the HID channels", self.not_ready_logs()[0])
        self.assertIn("every %d s" % daemon.BLUEZ_RETRY_SECONDS, self.not_ready_logs()[0])
        self.glib.fire(self.glib.one("_on_bluez_timer"))  # e.g. fixed and the service reloaded
        self.assertTrue(self.d.ready)
        self.assertIsNone(self.statuses(client)[-1]["error"])

    def test_bluetoothd_restart_while_connected_keeps_the_link(self):
        self.assertTrue(self.d.bring_up())
        self.glib.fire(self.glib.one("_reconnect_when_ready"))      # no PC yet
        servers = dict(self.d.servers)
        ctrl, intr = self.connect_host(A)
        client = self.add_client()
        self.restart_bluetoothd()
        # Our kernel sockets: the PC stays connected and keeps receiving keys.
        self.assertEqual(self.d.host, A)
        self.assertFalse(ctrl.closed or intr.closed)
        self.assertEqual(self.statuses(client)[-1]["state"], "connected")
        self.assertFalse(self.d.ready)
        self.assertIsNone(self.d.adapter_path)            # no BlueZ calls meanwhile
        self.d.send_report(hidp.REPORT_KEYBOARD, bytes([0, 0, 4, 0, 0, 0, 0, 0]))
        self.assertEqual(len(intr.sent), 1)
        self.adapter_sets.clear()
        self.glib.fire(self.glib.one("_on_bluez_timer"))
        self.assertTrue(self.d.ready)
        self.assertEqual(len(self.pm.registered), 2)      # registered with the new one
        self.assertEqual(self.d.servers, servers)         # same listening sockets
        self.assertIn(("Discoverable", False), self.adapter_sets)   # adapter set up again
        self.glib.fire(self.glib.one("_reconnect_when_ready"))
        self.assertIsNone(self.d.connecting)
        self.assertEqual(self.d.host, A)

    def test_bluetoothd_leaving_ends_pairing_mode(self):
        self.assertTrue(self.d.bring_up())
        client = self.add_client()
        self.d.set_pairing(True, "linux")
        self.assertEqual(self.statuses(client)[-1]["state"], "pairing")
        self.adapter_sets.clear()
        self.agent.clear()
        self.d._on_bluez_owner(daemon.BLUEZ, ":1.4", "")
        self.assertFalse(self.d.pairing)
        self.assertEqual(self.d.pair_system, "windows")
        self.assertEqual(self.glib.find("_pairing_expired"), [])
        self.assertEqual((self.adapter_sets, self.agent), ([], []))   # no calls to a gone bluetoothd
        self.assertFalse(self.d.agent_registered)
        self.assertEqual(self.statuses(client)[-1]["state"], "idle")
        # Back: the adapter leaves pairing mode for good (alias, Pairable...).
        self.d._on_bluez_owner(daemon.BLUEZ, "", ":1.9")
        self.glib.fire(self.glib.one("_on_bluez_timer"))
        self.assertTrue(self.d.ready)
        self.assertIn(("Discoverable", False), self.adapter_sets)
        self.assertEqual([v for n, v in self.adapter_sets if n == "Pairable"], [True])

    def test_profile_release_registers_again(self):
        self.assertTrue(self.d.bring_up())
        daemon.Profile(None, daemon.PROFILE_PATH, self.d).Release()
        self.assertFalse(self.d.ready or self.d.profile_registered)
        self.glib.fire(self.glib.one("_on_bluez_timer"))
        self.assertTrue(self.d.ready)
        self.assertEqual(len(self.pm.registered), 2)

    def test_profile_still_registered_is_ours(self):
        self.pm.failures = [FakeDBusException("Already Exists", name="org.bluez.Error.AlreadyExists")]
        self.assertTrue(self.d.bring_up())

    def test_adapter_appearing_is_set_up_soon(self):
        self.adapters = []
        self.assertFalse(self.d.bring_up())
        self.assertIn("No Bluetooth adapter found", self.not_ready_logs()[0])
        self.d._on_interfaces_added("/org/bluez/hci0/dev_AA_AA_AA_AA_AA_AA", {"org.bluez.Device1": {}})
        self.assertEqual(self.timer_ms("_on_bluez_timer"), daemon.BLUEZ_RETRY_SECONDS * 1000)
        self.adapters = ["/org/bluez/hci0"]
        self.d._on_interfaces_added("/org/bluez/hci0", {"org.bluez.Adapter1": {}})
        self.assertEqual(self.timer_ms("_on_bluez_timer"), daemon.BLUEZ_SETTLE_SECONDS * 1000)
        self.glib.fire(self.glib.one("_on_bluez_timer"))
        self.assertTrue(self.d.ready)
        # Another adapter later: ours stays as it is.
        self.d._on_interfaces_added("/org/bluez/hci1", {"org.bluez.Adapter1": {}})
        self.assertEqual(self.glib.find("_on_bluez_timer"), [])
        self.assertTrue(self.d.adapter_ready)
        # Ours again (reset while pairing): set up again, pairing mode over.
        self.d.set_pairing(True)
        self.d._on_interfaces_added("/org/bluez/hci0", {"org.bluez.Adapter1": {}})
        self.assertFalse(self.d.pairing or self.d.adapter_ready)
        self.assertEqual(self.glib.find("_pairing_expired"), [])
        self.glib.fire(self.glib.one("_on_bluez_timer"))
        self.assertTrue(self.d.adapter_ready and self.d.ready)

    def test_watch_bluez_follows_bluetoothd(self):
        self.d.bus = mock.MagicMock()
        self.d.watch_bluez()
        calls = {c.kwargs["signal_name"]: c for c in self.d.bus.add_signal_receiver.call_args_list}
        owner = calls["NameOwnerChanged"]
        self.assertEqual(owner.args[0], self.d._on_bluez_owner)
        self.assertEqual((owner.kwargs["arg0"], owner.kwargs["bus_name"]),
                         (daemon.BLUEZ, "org.freedesktop.DBus"))
        added = calls["InterfacesAdded"]
        self.assertEqual(added.args[0], self.d._on_interfaces_added)
        self.assertEqual(added.kwargs["bus_name"], daemon.BLUEZ)

    def test_calls_go_to_the_running_bluetoothd_and_never_start_it(self):
        # By "org.bluez" a call made while Bluetooth stops would have D-Bus
        # start it, and systemd holds that start until airkeysd has stopped:
        # seen on the device, 90 s until it was killed.
        d = self.d
        d.bus = mock.Mock()
        d.bus.get_name_owner.return_value = ":1.42"
        with mock.patch.object(daemon.dbus, "Interface", side_effect=lambda obj, iface: obj):
            d.adapter_path = "/org/bluez/hci0"
            daemon.Daemon.bluez_iface(d, "/org/bluez/hci0", "org.bluez.Adapter1")
            daemon.Daemon.profile_manager(d)
            daemon.Daemon.agent_manager(d)
        self.assertEqual([c.args[0] for c in d.bus.get_object.call_args_list], [":1.42"] * 3)
        # It has just gone: nothing is asked of it, and stopping goes on.
        d.bus.get_object.reset_mock()
        d.bus.get_name_owner.side_effect = FakeDBusException("NameHasNoOwner")
        d.adapter_ready = d.profile_registered = True
        daemon.Daemon.teardown_bluez(d)
        d.bus.get_object.assert_not_called()

    def test_find_adapter_never_starts_bluetoothd(self):
        d = daemon.Daemon({})
        d.bus = mock.MagicMock()
        d.bus.name_has_owner.return_value = False
        with self.assertRaises(RuntimeError):
            d.find_adapter()
        d.bus.get_object.assert_not_called()           # no D-Bus activation

    def test_status_without_an_adapter_makes_no_bluez_calls(self):
        d = daemon.Daemon({})
        d.bus = mock.MagicMock()
        d.saved = {"hosts": [A], "last_host": A}
        st = d.status()
        self.assertEqual((st["adapter"], st["last_host"], st["state"]), (None, A, "idle"))
        d.bus.get_object.assert_not_called()

    def test_problem_codes(self):
        cases = [
            (not_permitted(), "hid_busy"),
            (FakeDBusException("org.bluez.Error.NotPermitted: UUID already registered"), "hid_busy"),
            (OSError(errno.EADDRINUSE, "Address already in use"), "hid_busy"),
            (FakeDBusException("not provided", name="org.freedesktop.DBus.Error.ServiceUnknown"), None),
            (RuntimeError("No Bluetooth adapter found"), None),
            (OSError(errno.EAFNOSUPPORT, "Address family not supported"), "hid_listen"),
            (PermissionError(errno.EACCES, "Permission denied"), "hid_listen"),
        ]
        for exc, code in cases:
            self.assertEqual(daemon.bluez_problem(exc)[0], code, exc)

    def test_hci_index(self):
        self.assertEqual(daemon.hci_index("/org/bluez/hci0"), 0)
        self.assertEqual(daemon.hci_index("/org/bluez/hci12"), 12)
        for bad in (None, "", "/org/bluez", "/org/bluez/hci0/dev_AA"):
            with self.assertRaises(ValueError):
                daemon.hci_index(bad)


# ------------------------------------------- developer knobs (0.2.0, A/B test)
class KnobTest(DaemonHarness):
    def test_env_int(self):
        env = {"N": "20", "SPACES": " 12 ", "EMPTY": "", "WORD": "fast", "NEG": "-5",
               "BIG": "5000", "FLOAT": "2.5"}
        self.assertEqual(daemon.env_int(env, "N", 1000), 20)
        self.assertEqual(daemon.env_int(env, "SPACES", 1000), 12)
        self.assertEqual(daemon.env_int(env, "MISSING", 1000), 0)
        self.assertEqual(daemon.env_int(env, "EMPTY", 1000), 0)
        self.assertEqual(self.logs, [])
        for name in ("WORD", "NEG", "BIG", "FLOAT"):
            self.assertEqual(daemon.env_int(env, name, 1000), 0, name)
        self.assertEqual(len(self.logs), 4)
        self.assertIn("ignored", self.logs[0])

    def test_defaults_ask_for_qos_and_do_not_merge(self):
        # As in 0.2.0. 0.2.1's tests on a CardputerZero showed that the
        # Bluetooth chip also freezes without QoS, so it stays on.
        self.assertEqual((daemon.QOS_US_DEFAULT, daemon.MOUSE_MIN_MS_DEFAULT), (10000, 0))
        d = daemon.Daemon({})
        self.assertIsNone(d.mouse)
        self.assertEqual((d.mouse_min_ms, d.qos_us), (0, 10000))
        self.assertFalse(d.outbox.add_motion)

    def test_qos_can_be_turned_off(self):
        self.assertEqual(daemon.Daemon({"AIRKEYS_QOS_US": "0"}).qos_us, 0)

    def test_a_bad_value_keeps_the_default(self):
        self.assertEqual(daemon.env_int({"X": "lots"}, "X", 100, 42), 42)
        self.assertEqual(daemon.env_int({"X": "101"}, "X", 100, 42), 42)
        self.assertEqual(daemon.env_int({}, "X", 100, 42), 42)
        self.assertEqual(daemon.env_int({"X": " 7 "}, "X", 100, 42), 7)
        self.assertEqual(daemon.Daemon({"AIRKEYS_QOS_US": "fast"}).qos_us, daemon.QOS_US_DEFAULT)
        self.assertEqual(daemon.Daemon({"AIRKEYS_MOUSE_MIN_MS": "-1"}).mouse_min_ms,
                         daemon.MOUSE_MIN_MS_DEFAULT)

    def test_only_knobs_off_their_defaults_are_logged_at_start(self):
        def start_logs(environ):
            self.logs.clear()
            d = self.make_daemon(environ)
            d.serve = d.watch_bluez = d.bring_up = lambda: None
            d.bus = mock.MagicMock()
            d.run()                       # returns: the fake main loop does not block
            return [line for line in self.logs if line.startswith("AIRKEYS_")]

        self.assertEqual(start_logs({}), [])
        self.assertEqual(start_logs({"AIRKEYS_MOUSE_MIN_MS": "0", "AIRKEYS_QOS_US": "10000"}), [])
        logs = start_logs({"AIRKEYS_MOUSE_MIN_MS": "25", "AIRKEYS_QOS_US": "0"})
        self.assertEqual(len(logs), 2)
        self.assertIn("every 25 ms", logs[0])
        self.assertIn("QoS latency not asked for", logs[1])
        self.assertIn("QoS latency 5000 us", start_logs({"AIRKEYS_QOS_US": "5000"})[0])
        # Were merging on by default, turning it off would be logged too.
        with mock.patch.object(daemon, "MOUSE_MIN_MS_DEFAULT", 25):
            self.assertIn("mouse motion is not merged",
                          start_logs({"AIRKEYS_MOUSE_MIN_MS": "0"})[0])

    def test_knobs_from_the_environment(self):
        d = daemon.Daemon({"AIRKEYS_MOUSE_MIN_MS": "20", "AIRKEYS_QOS_US": "10000"})
        self.assertAlmostEqual(d.mouse.interval, 0.02)
        self.assertTrue(d.outbox.add_motion)
        self.assertEqual(d.qos_us, 10000)

    def test_fake_stuck_is_off_unless_asked_for(self):
        self.assertEqual(daemon.Daemon({}).fake_stuck, 0)
        self.assertEqual(daemon.Daemon({"AIRKEYS_FAKE_STUCK": "1"}).fake_stuck, 1)
        for raw in ("2", "yes", "-1"):
            self.assertEqual(daemon.Daemon({"AIRKEYS_FAKE_STUCK": raw}).fake_stuck, 0, raw)


def mouse(dx=0, dy=0, buttons=0, wheel=0, pan=0):
    return struct.pack("<Bbbbb", buttons, dx, dy, wheel, pan)


class MouseCoalescingTest(DaemonHarness):
    """AIRKEYS_MOUSE_MIN_MS=20: at most one motion report per 20 ms."""

    def setUp(self):
        super().setUp()
        self.d = self.make_daemon({"AIRKEYS_MOUSE_MIN_MS": "20"})
        self.ctrl, self.intr = self.connect_host(A)

    def move(self, *args, **kw):
        self.d.send_report(hidp.REPORT_MOUSE, mouse(*args, **kw))

    def sent(self):
        return [hidp.mouse_fields(m[2:]) for m in self.intr.sent if m[1] == hidp.REPORT_MOUSE]

    def test_motion_within_the_interval_is_added_up(self):
        self.move(5, 1)                           # nothing sent lately: at once
        self.assertEqual(self.sent(), [(0, 5, 1, 0, 0)])
        self.now += 0.008
        self.move(3, 0)
        self.now += 0.004
        self.move(4, -2, wheel=1)
        self.assertEqual(len(self.sent()), 1)
        timer = self.glib.one("_on_mouse_due")              # armed by the first held one:
        self.assertIn(self.glib.sources[timer][1], (12, 13))  # due 20 ms after the last sent
        self.now += 0.008
        self.glib.fire(timer)
        self.assertEqual(self.sent(), [(0, 5, 1, 0, 0), (0, 7, -2, 1, 0)])
        self.assertEqual(self.glib.find("_on_mouse_due"), [])
        self.now += 0.050                         # idle a while: the next one at once
        self.move(1, 1)
        self.assertEqual(self.sent()[-1], (0, 1, 1, 0, 0))

    def test_button_changes_go_at_once_after_the_held_motion(self):
        self.move(5, 0)
        self.now += 0.005
        self.move(10, 0)
        self.move(-3, 2)
        self.move(buttons=1)                      # click: never delayed
        self.assertEqual(self.sent(), [(0, 5, 0, 0, 0), (0, 7, 2, 0, 0), (1, 0, 0, 0, 0)])
        self.glib.fire(self.glib.one("_on_mouse_due"))
        self.assertEqual(len(self.sent()), 3)     # nothing was left
        # Dragging: motion with the button held is merged the same way, and
        # the release goes out right after it.
        self.now += 0.005
        self.move(4, 4, buttons=1)
        self.move(buttons=0)
        self.assertEqual(self.sent()[3:], [(1, 4, 4, 0, 0), (0, 0, 0, 0, 0)])

    def test_no_motion_is_lost_beyond_the_report_range(self):
        self.move(1, 0)
        for _ in range(10):
            self.move(100, -100, pan=13)
        self.move(-128, 0)                        # out of range (an odd client): still counted
        self.now += 0.020
        self.glib.fire(self.glib.one("_on_mouse_due"))
        sent = self.sent()
        self.assertEqual([sum(r[i] for r in sent) for i in (1, 2, 3, 4)], [1 + 1000 - 128, -1000, 0, 130])
        self.assertTrue(all(abs(v) <= hidp.MOUSE_MAX for r in sent for v in r[1:]))
        self.assertEqual(len(sent), 1 + 8)       # 1000 in steps of at most 127

    def test_other_reports_send_the_held_motion_first(self):
        self.move(2, 2)
        self.move(3, 3)                           # held
        key = bytes([0, 0, 4, 0, 0, 0, 0, 0])
        self.d.send_report(hidp.REPORT_KEYBOARD, key)
        self.assertEqual([m[1] for m in self.intr.sent], [2, 2, 1])
        self.assertEqual(hidp.mouse_fields(self.intr.sent[1][2:]), (0, 3, 3, 0, 0))
        self.assertEqual(self.intr.sent[2], hidp.input_message(1, key))

    def test_full_socket_keeps_one_report_with_all_the_motion(self):
        self.intr.room = 0
        self.move(5, 0)
        self.now += 0.020
        self.move(6, 1)
        self.now += 0.020
        self.move(7, 1)
        self.assertEqual(len(self.d.outbox), 1)
        self.intr.room = None
        self.glib.fire(self.glib.one("_on_writable"), FakeGLib.IO_OUT)
        self.assertEqual(self.sent(), [(0, 18, 2, 0, 0)])

    def test_link_loss_drops_held_motion_and_its_timer(self):
        self.move(1, 0)
        self.move(2, 0)
        self.glib.one("_on_mouse_due")
        self.d.detach()
        # Nothing of the link is left. (The controller probe this input asked
        # for, held back by the rate limit, is not the link's: it stays.)
        left = [cb.__name__ for _, _, cb, _ in self.glib.sources.values()]
        self.assertEqual(left, ["_on_probe_due"])
        self.assertIsNone(self.d.mouse.deadline())
        ctrl, intr = self.connect_host(A)        # a new link starts with no button held
        self.d.send_report(hidp.REPORT_MOUSE, mouse(buttons=1))
        self.assertEqual(intr.sent, [hidp.input_message(2, mouse(buttons=1))])

    def test_app_exit_releases_a_held_button(self):
        client = self.add_client()
        self.move(buttons=1)
        self.move(3, 3, buttons=1)                # held: within the interval
        self.d.drop_client(client.fd)
        self.assertEqual(self.sent()[-2:], [(1, 3, 3, 0, 0), (0, 0, 0, 0, 0)])

    def test_off_by_default_every_report_goes_as_is(self):
        d = self.make_daemon({})
        ctrl, intr = FakeSocket("ctrl"), FakeSocket("intr")
        d.attach(A, ctrl, intr)
        for dx in (5, 3, 0):
            d.send_report(hidp.REPORT_MOUSE, mouse(dx))
        self.assertEqual(intr.sent, [hidp.input_message(2, mouse(dx)) for dx in (5, 3, 0)])
        self.assertEqual(self.glib.find("_on_mouse_due"), [])


# The controller's answers to the QoS request captured on the device
# (btmon, Windows PC, handle 0x000b).
QOS_STATUS_OK = bytes.fromhex("04 0f 04 00 01 07 08")
QOS_COMPLETE = bytes.fromhex("04 0d 15 00 0b 00 00 01 00 23 00 00 00 00 00 00 10 27 00 00 ff ff ff ff")
QOS_COMMAND = bytes.fromhex("01 07 08 14 0b 00 00 01 00 00 00 00 00 00 00 00 10 27 00 00 ff ff ff ff")
PC = "12:34:56:78:9A:BC"


class QosTest(DaemonHarness):
    """AIRKEYS_QOS_US=10000: HCI QoS_Setup on each PC's link."""

    def setUp(self):
        super().setUp()
        self.d = self.make_daemon({"AIRKEYS_QOS_US": "10000"})
        self.hci_devs, self.ioctls, self.hcis = [], [], []
        self.hci_error = None
        self.d.hci_socket = self.hci_socket
        self.d.hci_ioctl = self.hci_ioctl

    def hci_socket(self, dev):
        if self.hci_error:
            raise self.hci_error
        self.hci_devs.append(dev)
        s = FakeSocket("hci")
        self.hcis.append(s)
        return s

    def hci_ioctl(self, sock, request, buf):
        self.ioctls.append((request, bytes(buf)))
        buf[8:10] = struct.pack("<H", 0x000B)    # the kernel's answer: handle 0x000b
        return buf

    def connect_and_ask(self, addr=PC):
        ctrl, intr = self.connect_host(addr)
        timer = self.glib.one("_on_qos_due")
        self.assertEqual(self.glib.sources[timer][1], daemon.QOS_DELAY_MS)
        self.glib.fire(timer)
        return intr

    def qos_logs(self):
        return [line for line in self.logs if "QoS" in line]

    def test_qos_is_asked_for_once_the_channels_are_up(self):
        self.connect_and_ask()
        hci = self.hcis[0]
        self.assertEqual(self.hci_devs, [0])                       # hci0
        request, buf = self.ioctls[0]
        self.assertEqual(request, hidp.HCIGETCONNINFO)
        self.assertEqual(buf[:7], bytes.fromhex("bc 9a 78 56 34 12 01"))   # address, ACL
        filt = hidp.hci_event_filter((hidp.EVT_CMD_STATUS, hidp.EVT_QOS_SETUP_COMPLETE),
                                     hidp.OP_QOS_SETUP)
        self.assertEqual(hci.options, [(hidp.SOL_HCI, hidp.HCI_FILTER, filt)])   # before sending
        self.assertFalse(hci.blocking)
        self.assertEqual(hci.sent, [QOS_COMMAND])
        hci.inbox += [bytes.fromhex("04 0d 15 00 0c 00") + QOS_COMPLETE[6:],  # another link's
                      QOS_STATUS_OK, QOS_COMPLETE]
        keep = self.glib.fire(self.glib.one("_on_qos_event"), FakeGLib.IO_IN)
        self.assertFalse(keep)
        self.assertTrue(hci.closed)
        self.assertIsNone(self.d.qos)
        self.assertEqual(self.glib.find("_on_qos_timeout"), [])
        self.assertTrue(any("granted: latency 10000 us" in line for line in self.qos_logs()))

    def test_answer_in_parts_keeps_waiting(self):
        self.connect_and_ask()
        hci = self.hcis[0]
        hci.inbox.append(QOS_STATUS_OK)
        self.assertTrue(self.glib.fire(self.glib.one("_on_qos_event"), FakeGLib.IO_IN))
        self.assertFalse(hci.closed)
        hci.inbox.append(QOS_COMPLETE)
        self.assertFalse(self.glib.fire(self.glib.one("_on_qos_event"), FakeGLib.IO_IN))
        self.assertTrue(hci.closed)

    def test_failures_are_harmless_and_logged_once(self):
        self.hci_error = PermissionError(errno.EPERM, "Operation not permitted")
        intr = self.connect_and_ask()
        self.d.send_report(hidp.REPORT_KEYBOARD, bytes(8))       # the link works as before
        self.assertEqual(len(intr.sent), 1)
        self.d.detach()
        self.assertEqual(self.glib.sources, {})
        self.connect_and_ask()
        self.assertEqual(len(self.qos_logs()), 1)
        self.assertIn("Operation not permitted", self.qos_logs()[0])

    def test_refused_not_granted_or_no_answer(self):
        answers = [(bytes.fromhex("04 0f 04 0c 01 07 08"), "refused by the controller: status 0x0c"),
                   (QOS_COMPLETE[:3] + b"\x1a" + QOS_COMPLETE[4:], "not granted: status 0x1a"),
                   (None, "no answer")]
        for packet, text in answers:
            self.d.detach()
            self.connect_and_ask()
            hci = self.hcis[-1]
            if packet:
                hci.inbox += [packet]
                self.glib.fire(self.glib.one("_on_qos_event"), FakeGLib.IO_IN)
            else:
                self.glib.fire(self.glib.one("_on_qos_timeout"))
            self.assertTrue(hci.closed, text)
            self.assertIsNone(self.d.qos)
            self.assertIn(text, self.qos_logs()[-1])
            self.assertEqual(self.glib.find("_on_qos_event") + self.glib.find("_on_qos_timeout"), [])

    def test_a_second_request_closes_the_first(self):
        # E.g. the PC reconnects before the controller answered: the first
        # raw HCI socket, its watch and its timer must not leak.
        self.connect_and_ask()
        first = self.hcis[0]
        self.d.request_qos(PC)
        self.assertTrue(first.closed)
        self.assertEqual(len(self.glib.find("_on_qos_event")), 1)
        self.assertEqual(len(self.glib.find("_on_qos_timeout")), 1)
        self.assertIs(self.d.qos[0], self.hcis[1])
        self.assertFalse(self.hcis[1].closed)

    def test_link_gone_before_asking(self):
        self.connect_host(PC)
        self.d.detach()
        self.assertEqual(self.glib.sources, {})
        self.assertEqual(self.hcis, [])

    def test_no_adapter_known(self):
        self.connect_host(PC)
        self.d.adapter_path = None                                # bluetoothd away
        self.glib.fire(self.glib.one("_on_qos_due"))
        self.assertEqual(self.hcis, [])
        self.assertIn("QoS not requested", self.qos_logs()[0])

    def test_stop_closes_a_pending_request(self):
        self.connect_and_ask()
        with mock.patch.object(daemon.ipc, "SOCKET_PATH", os.path.join(self.tmp.name, "hid.sock")):
            self.d.stop()
        self.assertTrue(self.hcis[0].closed)
        self.assertIsNone(self.d.qos)

    def test_on_by_default(self):
        d = self.make_daemon({})
        d.attach(PC, FakeSocket("ctrl"), FakeSocket("intr"))
        self.assertEqual(len(self.glib.find("_on_qos_due")), 1)
        self.assertEqual(d.qos_us, 10000)

    def test_zero_turns_it_off(self):
        d = self.make_daemon({"AIRKEYS_QOS_US": "0"})
        d.attach(PC, FakeSocket("ctrl"), FakeSocket("intr"))
        self.assertEqual(self.glib.find("_on_qos_due"), [])

    def test_no_answer_asks_whether_the_controller_is_alive(self):
        self.connect_and_ask()
        self.glib.fire(self.glib.one("_on_qos_timeout"))
        probe = self.hcis[-1]
        self.assertIs(self.d.probe[0], probe)
        self.assertEqual(probe.sent, [hidp.read_local_version_command()])


# --------------------------------- is the controller alive? (0.2.1, hardware)
# Read Local Version Information: a Broadcom controller's answer, and another
# command's Command Complete (not ours).
VERSION_COMPLETE = bytes.fromhex("04 0e 0c 01 01 10 00 07 0e 01 07 0f 00 0e 22")
OTHER_COMPLETE = bytes.fromhex("04 0e 04 01 07 08 00")
ADAPTER = "/org/bluez/hci0"


class ControllerProbeTest(DaemonHarness):
    """The stuck-controller detection: probes, the two-strike rule, the rate
    limit, what "stuck" stops and what ends it."""

    def setUp(self):
        super().setUp()
        self.hcis, self.hci_devs = [], []
        self.hci_send_error = None
        self.d.hci_socket = self.hci_socket
        self.pm = FakeProfileManager()
        self.d.profile_manager = lambda: self.pm
        self.d.find_adapter = lambda: ADAPTER

    def hci_socket(self, dev):
        self.hci_devs.append(dev)
        s = FakeSocket("hci")
        s.error = self.hci_send_error
        self.hcis.append(s)
        return s

    def probes(self):
        return [s for s in self.hcis if s.sent == [hidp.read_local_version_command()]]

    def start(self):
        """airkeysd starting: Bluetooth becomes ready, the probe is due."""
        d = self.d
        d.ready = d.adapter_ready = d.profile_registered = False
        d.adapter_path = None
        self.assertTrue(d.bring_up())
        timer = self.glib.one("_on_probe_due")
        self.assertEqual(self.glib.sources[timer][1], daemon.PROBE_AFTER_READY * 1000)
        self.glib.fire(timer)
        return self.d.probe[0]

    def answer(self, packet=VERSION_COMPLETE):
        sock = self.d.probe[0]
        sock.inbox.append(packet)
        return self.glib.fire(self.glib.one("_on_probe_event"), FakeGLib.IO_IN)

    def silence(self):
        self.glib.fire(self.glib.one("_on_probe_timeout"))

    def make_stuck(self):
        self.start()
        self.silence()
        self.silence()
        self.assertTrue(self.d.stuck)

    def stuck_logs(self):
        return [line for line in self.logs if "answers no HCI command" in line]

    # ---------------------------------------------------------------- probes
    def test_probe_after_ready(self):
        sock = self.start()
        self.assertEqual(self.hci_devs, [0])
        filt = hidp.hci_event_filter(hidp.PROBE_EVENTS, hidp.OP_READ_LOCAL_VERSION)
        self.assertEqual(sock.options, [(hidp.SOL_HCI, hidp.HCI_FILTER, filt)])    # before sending
        self.assertFalse(sock.blocking)
        self.assertEqual(sock.sent, [hidp.read_local_version_command()])
        self.assertEqual(self.glib.sources[self.glib.one("_on_probe_timeout")][1],
                         daemon.PROBE_REPLY_MS)

    def test_an_answer_means_alive(self):
        sock = self.start()
        self.assertTrue(self.answer(OTHER_COMPLETE))          # another program's: keep waiting
        self.assertFalse(sock.closed)
        self.assertFalse(self.answer())
        self.assertTrue(sock.closed)
        self.assertIsNone(self.d.probe)
        self.assertEqual(self.glib.find("_on_probe_event") + self.glib.find("_on_probe_timeout"), [])
        self.assertFalse(self.d.stuck)
        self.assertIn("Bluetooth controller answers: HCI version 7, manufacturer 0x000f", self.logs)

    def test_two_misses_in_a_row_make_it_stuck(self):
        client = self.add_client()
        self.known(A)
        self.d.saved["last_host"] = A
        self.start()
        self.silence()
        self.assertFalse(self.d.stuck)
        self.assertEqual(len(self.probes()), 2)               # the confirming probe, at once
        self.assertTrue(any("asking again" in line for line in self.logs))
        self.silence()
        self.assertTrue(self.d.stuck)
        self.assertEqual(self.statuses(client)[-1]["error"], daemon.CONTROLLER_STUCK)
        self.assertEqual(len(self.stuck_logs()), 1)
        self.assertEqual(self.glib.find("_on_probe_event") + self.glib.find("_on_probe_timeout"), [])

    def test_log_lines_say_the_coexistence_state(self):
        # For reading a freeze's log: was WiFi/BT coexistence on? (btcoex
        # only reads its report; describe() never raises.)
        with mock.patch.object(daemon.btcoex, "describe",
                               return_value="on since 21:04 (1/30000/20000)"):
            self.make_stuck()
        self.assertEqual(len(self.stuck_logs()), 1)
        self.assertTrue(self.stuck_logs()[0].endswith(
            "; WiFi/BT coexistence: on since 21:04 (1/30000/20000)"), self.stuck_logs()[0])
        with mock.patch.object(daemon.btcoex, "describe", return_value="off"):
            self.connect_host(A)
        self.assertIn("connected to %s %s; WiFi/BT coexistence: off" % (A, A), self.logs)

    def test_fake_stuck_knob_ignores_the_answers(self):
        # AIRKEYS_FAKE_STUCK=1 (for trying the chip restart on a device).
        self.d.fake_stuck = 1
        self.start()
        self.assertTrue(self.answer())                        # ignored: still waiting
        self.assertIsNotNone(self.d.probe)
        self.silence()
        self.answer()
        self.silence()
        self.assertTrue(self.d.stuck)
        notes = [line for line in self.logs if line.startswith("AIRKEYS_FAKE_STUCK")]
        self.assertEqual(len(notes), 1)
        # The chip restarted (its adapter came back): taken as stuck again
        # by the next probes, so the restart can be tried again.
        self.d._on_interfaces_added(ADAPTER, {"org.bluez.Adapter1": {}})
        self.assertFalse(self.d.stuck)
        self.glib.fire(self.glib.one("_on_bluez_timer"))
        self.glib.fire(self.glib.one("_on_probe_due"))
        self.answer()
        self.silence()
        self.silence()
        self.assertTrue(self.d.stuck)

    def test_one_miss_then_an_answer_is_not_stuck(self):
        self.start()
        self.silence()
        self.answer()
        self.assertFalse(self.d.stuck)
        self.assertEqual(self.d.probe_misses, 0)
        # A later miss starts counting again from one.
        self.now += daemon.PROBE_MIN_INTERVAL
        self.d.controller_hint("test")
        self.silence()
        self.assertFalse(self.d.stuck)
        self.answer()

    def test_rate_limit(self):
        self.start()
        self.answer()
        for _ in range(3):                                    # e.g. hints in a burst
            self.d.controller_hint("test")
        self.assertEqual(len(self.probes()), 1)
        self.now += daemon.PROBE_MIN_INTERVAL - 1
        self.d.controller_hint("test")
        self.assertEqual(len(self.probes()), 1)
        self.now += 1
        self.d.controller_hint("test")
        self.assertEqual(len(self.probes()), 2)
        self.d.controller_hint("test")                        # one at a time
        self.assertEqual(len(self.probes()), 2)

    def test_a_hint_inside_the_rate_limit_is_deferred_not_dropped(self):
        # The probe 5 s after ready answered; then the chip froze on the
        # first page. Its timeout must still lead to a probe, without
        # waiting for a key press.
        self.known(A)
        self.d.saved["last_host"] = A
        self.start()
        self.answer()
        self.now += 5
        self.d.reconnect(force=True)
        self.glib.fire(self.glib.one("_connect_timeout"))
        self.assertIsNone(self.d.probe)                       # not yet: the rate limit
        due = self.glib.one("_on_probe_due")
        self.assertEqual(self.glib.sources[due][1], (daemon.PROBE_MIN_INTERVAL - 5) * 1000)
        self.d.controller_hint("another hint")                # still one deferred probe
        self.assertEqual(self.glib.find("_on_probe_due"), [due])
        self.now += daemon.PROBE_MIN_INTERVAL - 5
        self.glib.fire(due)
        self.assertEqual(len(self.probes()), 2)
        self.assertEqual(self.d.probe[3], "a reconnect timed out")
        self.silence()
        self.silence()
        self.assertTrue(self.d.stuck)
        self.assertEqual(self.glib.find("_on_probe_due"), [])

    def test_a_deferred_probe_that_fires_early_is_armed_again(self):
        # GLib's whole-second timers may fire a little early.
        self.start()
        self.answer()
        self.now += 4
        self.d.controller_hint("test")
        due = self.glib.one("_on_probe_due")
        self.now += daemon.PROBE_MIN_INTERVAL - 4 - 0.4
        self.glib.fire(due)
        self.assertIsNone(self.d.probe)
        again = self.glib.one("_on_probe_due")
        self.assertEqual(self.glib.sources[again][1], 1000)
        self.now += 0.4
        self.glib.fire(again)
        self.assertEqual(self.d.probe[3], "test")

    def test_a_probe_going_out_drops_the_deferred_one(self):
        self.start()
        self.answer()
        self.now += 4
        self.d.controller_hint("test")
        self.glib.one("_on_probe_due")
        self.now += daemon.PROBE_MIN_INTERVAL
        self.d.controller_hint("test")                        # e.g. the timer was late
        self.assertEqual(len(self.probes()), 2)
        self.assertEqual(self.glib.find("_on_probe_due"), [])
        # And the adapter going away drops a deferred one too.
        self.answer()
        self.now += 4
        self.d.controller_hint("test")
        self.glib.one("_on_probe_due")
        self.d._on_interfaces_removed(ADAPTER, ["org.bluez.Adapter1"])
        self.assertEqual(self.glib.find("_on_probe_due"), [])

    def test_a_probe_that_cannot_go_out_is_no_strike(self):
        # Adapter down (rfkill, Powered off): the kernel refuses the command.
        self.hci_send_error = errno.ENETDOWN
        self.start_without_probe()
        self.d.probe_misses = 1
        self.now += daemon.PROBE_MIN_INTERVAL
        self.d.controller_hint("test")
        self.assertIsNone(self.d.probe)
        self.assertEqual(self.d.probe_misses, 0)
        self.assertTrue(self.hcis[-1].closed)
        self.now += daemon.PROBE_MIN_INTERVAL
        self.d.controller_hint("test")
        notes = [line for line in self.logs if "controller probe not sent" in line]
        self.assertEqual(len(notes), 1)                       # logged once
        self.assertFalse(self.d.stuck)

    def start_without_probe(self):
        d = self.d
        d.ready = d.adapter_ready = d.profile_registered = False
        d.adapter_path = None
        self.assertTrue(d.bring_up())
        self.glib.fire(self.glib.one("_on_probe_due"))

    def test_socket_closed_while_waiting_is_no_strike(self):
        sock = self.start()
        sock.recv = lambda size: b""
        self.glib.fire(self.glib.one("_on_probe_event"), FakeGLib.IO_IN | FakeGLib.IO_HUP)
        self.assertIsNone(self.d.probe)
        self.assertEqual((self.d.probe_misses, self.d.stuck), (0, False))
        self.assertEqual(self.glib.find("_on_probe_timeout"), [])

    def test_no_adapter_no_probe(self):
        self.d.adapter_path = None
        self.d.controller_hint("test")
        self.assertEqual(self.hcis, [])

    # ------------------------------------------------------------- the hints
    def test_reconnect_timeout_probes(self):
        self.start()
        self.answer()
        self.now += daemon.PROBE_MIN_INTERVAL
        self.known(A)
        self.d.saved["last_host"] = A
        self.d.reconnect(force=True)
        self.glib.fire(self.glib.one("_connect_timeout"))
        self.assertEqual(len(self.probes()), 2)
        self.assertEqual(self.d.probe[3], "a reconnect timed out")

    def test_bluez_calls_that_time_out_probe(self):
        self.start()
        self.answer()
        self.now += daemon.PROBE_MIN_INTERVAL
        props = mock.Mock()
        props.Set.side_effect = FakeDBusException("Did not receive a reply",
                                                  name="org.freedesktop.DBus.Error.NoReply")
        d = daemon.Daemon.__new__(daemon.Daemon)
        d.__dict__.update(self.d.__dict__)
        d.adapter_props = lambda: props
        daemon.Daemon.set_adapter(d, "Discoverable", False)
        self.assertEqual(len(self.probes()), 2)
        self.assertEqual(d.probe[3], "adapter Discoverable timed out")

    def test_other_bluez_failures_do_not(self):
        self.start()
        self.answer()
        self.now += daemon.PROBE_MIN_INTERVAL
        self.d.bluez_call_failed(FakeDBusException("Not Ready", name="org.bluez.Error.NotReady"), "x")
        self.d.bluez_call_failed(FakeDBusException("Rejected", name="org.bluez.Error.Failed"), "x")
        self.assertEqual(len(self.probes()), 1)

    def test_call_timed_out(self):
        yes = [FakeDBusException("x", name="org.freedesktop.DBus.Error.NoReply"),
               FakeDBusException("x", name="org.freedesktop.DBus.Error.Timeout"),
               FakeDBusException("org.bluez.Error.Failed: Timeout", name="org.bluez.Error.Failed"),
               FakeDBusException("Authentication Failed", name="org.bluez.Error.Failed"),
               FakeDBusException("Connection timed out", name="org.bluez.Error.Failed")]
        no = [FakeDBusException("Authentication Failed", name="org.bluez.Error.AuthenticationFailed"),
              FakeDBusException("Busy", name="org.bluez.Error.Failed"),
              FakeDBusException("Timeout"),               # no name: not a D-Bus error
              RuntimeError("timeout"), OSError(errno.ETIMEDOUT, "Connection timed out")]
        for exc in yes:
            self.assertTrue(daemon.call_timed_out(exc), exc)
        for exc in no:
            self.assertFalse(daemon.call_timed_out(exc), exc)

    def test_hciconfig_timing_out_probes(self):
        # How the stuck chip first showed up: Write Class of Device at a
        # daemon start ("command 0x0c24 tx timeout").
        self.start()
        self.answer()
        self.now += daemon.PROBE_MIN_INTERVAL
        d = self.d
        d.adapter_props = lambda: mock.Mock(Get=mock.Mock(return_value=0x6C0000))
        calls = []

        def hciconfig(args):
            calls.append(args)
            return subprocess.CompletedProcess(["hciconfig"] + args, 1, b"", b"Can't write local "
                                               b"class of device on hci0: Connection timed out (110)\n")

        d.run_hciconfig = hciconfig
        daemon.Daemon.set_device_class(d)
        self.assertEqual(calls, [["hci0", "class", "0x6c05c0"]])
        self.assertEqual(len(self.probes()), 2)
        self.assertEqual(d.probe[3], "hciconfig class timed out")

        def hangs(args):
            raise subprocess.TimeoutExpired("hciconfig", 5)

        self.answer()
        self.now += daemon.PROBE_MIN_INTERVAL
        d.run_hciconfig = hangs
        daemon.Daemon.set_device_class(d)
        self.assertEqual(len(self.probes()), 3)

    def test_hciconfig_other_failures_do_not(self):
        self.start()
        self.answer()
        self.now += daemon.PROBE_MIN_INTERVAL
        d = self.d
        d.adapter_props = lambda: mock.Mock(Get=mock.Mock(return_value=0))
        d.run_hciconfig = lambda args: subprocess.CompletedProcess(
            args, 1, b"", b"Can't write local class of device on hci0: Operation not permitted (1)\n")
        daemon.Daemon.set_device_class(d)
        self.assertEqual(len(self.probes()), 1)
        self.assertTrue(any("Operation not permitted" in line for line in self.logs))

    # ------------------------------------------------------- while stuck
    def test_while_stuck_no_paging_or_pairing(self):
        client = self.add_client()
        self.known(A)
        self.d.saved["last_host"] = A
        self.make_stuck()
        sockets = len(self.sockets)
        self.d.handle_client(b'J{"cmd": "connect"}')
        self.d.send_report(hidp.REPORT_KEYBOARD, bytes([0, 0, 4, 0, 0, 0, 0, 0]))
        self.glib.fire(self.glib.one("_reconnect_when_ready"))
        self.assertIsNone(self.d.connecting)
        self.assertEqual(len(self.sockets), sockets)          # no L2CAP connect at all
        self.d.handle_client(b'J{"cmd": "pair", "on": true}')
        self.assertFalse(self.d.pairing)
        self.assertNotIn(("Discoverable", True), self.adapter_sets)
        self.assertTrue(any("pairing refused: the Bluetooth controller" in line for line in self.logs))
        st = self.statuses(client)[-1]
        self.assertEqual((st["state"], st["error"]), ("idle", daemon.CONTROLLER_STUCK))
        self.assertEqual(len(self.stuck_logs()), 1)           # said once

    def test_a_key_press_asks_again_and_an_answer_ends_it(self):
        client = self.add_client()
        self.known(A)
        self.d.saved["last_host"] = A
        self.make_stuck()
        self.d.send_report(hidp.REPORT_KEYBOARD, KEY)         # within the rate limit: nothing
        self.assertIsNone(self.d.probe)
        self.d.controller_hint("test")                        # nor deferred: keys ask again
        self.assertEqual(self.glib.find("_on_probe_due"), [])
        self.now += daemon.PROBE_MIN_INTERVAL
        self.d.send_report(hidp.REPORT_KEYBOARD, KEY)
        self.assertEqual(self.d.probe[3], "a reconnect was asked for")
        self.silence()                                        # still stuck: no new log line
        self.assertTrue(self.d.stuck)
        self.assertEqual(len(self.stuck_logs()), 1)
        self.assertIsNone(self.d.probe)                       # no confirming probe while stuck
        self.now += daemon.PROBE_MIN_INTERVAL
        self.d.handle_client(b'J{"cmd": "connect"}')
        self.answer()
        self.assertFalse(self.d.stuck)
        self.assertIsNone(self.statuses(client)[-1]["error"])
        self.assertEqual(self.d.connecting[0], A)            # and the page follows
        self.assertTrue(any("answers again" in line for line in self.logs))

    def test_stuck_cancels_a_page_and_pairing(self):
        self.known(A)
        self.d.saved["last_host"] = A
        self.start()
        self.d.reconnect(force=True)
        out = self.d.connecting[1]
        self.silence()
        self.silence()
        self.assertIsNone(self.d.connecting)
        self.assertTrue(out.closed)
        self.assertEqual(self.glib.find("_connect_timeout") + self.glib.find("_on_connected"), [])
        # Pairing mode: ended on our side only (no calls to a stuck bluetoothd).
        self.d.stuck, self.d.probe_misses = False, 0
        self.d.set_pairing(True)
        self.adapter_sets.clear()
        self.now += daemon.PROBE_MIN_INTERVAL
        self.d.controller_hint("test")
        self.silence()
        self.silence()
        self.assertFalse(self.d.pairing)
        self.assertEqual(self.adapter_sets, [])
        self.assertEqual(self.glib.find("_pairing_expired"), [])

    def test_status_reports_stuck_first(self):
        self.make_stuck()
        self.d.error = daemon.SETUP_NEEDED
        self.assertEqual(self.d.status()["error"], daemon.CONTROLLER_STUCK)
        self.d.stuck = False
        self.assertEqual(self.d.status()["error"], daemon.SETUP_NEEDED)

    def test_a_pc_getting_through_ends_it(self):
        self.known(A)
        self.make_stuck()
        self.incoming(A, CTRL)
        self.incoming(A, INTR)
        self.assertEqual(self.d.host, A)
        self.assertFalse(self.d.stuck)

    # -------------------------------------------- the chip restarted (rebind)
    def test_adapter_removed_and_back(self):
        client = self.add_client()
        self.known(A)
        self.d.saved["last_host"] = A
        self.make_stuck()
        self.now += daemon.PROBE_MIN_INTERVAL
        self.d.controller_hint("test")
        probe = self.d.probe[0]
        self.glib.fire(self.glib.one("_reconnect_when_ready"))
        # Ignored: another adapter, or a device going away.
        self.d._on_interfaces_removed("/org/bluez/hci1", ["org.bluez.Adapter1"])
        self.d._on_interfaces_removed(ADAPTER + "/dev_AA", ["org.bluez.Device1"])
        self.assertTrue(self.d.stuck)
        # airkeys-zero-bluetooth reset-controller: hci0 goes away...
        self.d._on_interfaces_removed(ADAPTER, ["org.bluez.Adapter1", "org.bluez.GattManager1"])
        self.assertFalse(self.d.stuck or self.d.ready or self.d.adapter_ready)
        self.assertIsNone(self.d.adapter_path)
        self.assertTrue(probe.closed)
        self.assertIsNone(self.d.probe)
        self.assertIsNone(self.statuses(client)[-1]["error"])
        self.assertEqual(self.timer_ms("_on_bluez_timer"), daemon.BLUEZ_RETRY_SECONDS * 1000)
        self.d.controller_hint("test")                       # no adapter: nothing to probe
        self.assertIsNone(self.d.probe)
        # ...and comes back: set up again, the last PC paged, a new probe
        # (not held back by the rate limit).
        self.d._on_interfaces_added(ADAPTER, {"org.bluez.Adapter1": {}})
        self.assertEqual(self.timer_ms("_on_bluez_timer"), daemon.BLUEZ_SETTLE_SECONDS * 1000)
        self.glib.fire(self.glib.one("_on_bluez_timer"))
        self.assertTrue(self.d.ready)
        self.assertEqual(self.d.adapter_path, ADAPTER)
        self.assertTrue(any("bluez ready" in line for line in self.logs))
        self.glib.fire(self.glib.one("_reconnect_when_ready"))
        self.assertEqual(self.d.connecting[0], A)
        self.glib.fire(self.glib.one("_on_probe_due"))
        self.assertIsNotNone(self.d.probe)

    def timer_ms(self, name):
        return self.glib.sources[self.glib.one(name)][1]

    def test_adapter_added_again_ends_it(self):
        # Without InterfacesRemoved first (a signal missed): the same.
        client = self.add_client()
        self.make_stuck()
        self.d._on_interfaces_added(ADAPTER, {"org.bluez.Adapter1": {}})
        self.assertFalse(self.d.stuck)
        self.assertIsNone(self.statuses(client)[-1]["error"])
        self.glib.fire(self.glib.one("_on_bluez_timer"))
        self.assertTrue(self.d.ready)
        self.glib.one("_on_probe_due")

    def test_adapter_removed_while_pairing(self):
        self.start()
        self.answer()
        self.d.set_pairing(True)
        self.d._on_interfaces_removed(ADAPTER, ["org.bluez.Adapter1"])
        self.assertFalse(self.d.pairing)
        self.assertEqual(self.glib.find("_pairing_expired"), [])

    def test_stop_closes_the_probe(self):
        sock = self.start()
        with mock.patch.object(daemon.ipc, "SOCKET_PATH", os.path.join(self.tmp.name, "hid.sock")):
            self.d.stop()
        self.assertTrue(sock.closed)
        self.assertEqual(self.glib.find("_on_probe_event") + self.glib.find("_on_probe_timeout")
                         + self.glib.find("_on_probe_due"), [])

    def test_watch_bluez_follows_adapters_going_away(self):
        self.d.bus = mock.MagicMock()
        self.d.watch_bluez()
        calls = {c.kwargs["signal_name"]: c for c in self.d.bus.add_signal_receiver.call_args_list}
        removed = calls["InterfacesRemoved"]
        self.assertEqual(removed.args[0], self.d._on_interfaces_removed)
        self.assertEqual((removed.kwargs["bus_name"], removed.kwargs["path"]), (daemon.BLUEZ, "/"))

    # ------------------------------- while a PC is connected (0.2.1, hardware)
    # The chip froze on links that were up: nothing reached the PC, yet the
    # link looked connected (idle: forever; typing: ~45 s until the kernel
    # gave up), so the app never restarted the chip. Now a watchdog and the
    # app's input probe it, and a stuck verdict drops the link.

    KEY = bytes([0, 0, 4, 0, 0, 0, 0, 0])

    def connected(self, client=False):
        """Bluetooth ready, the controller answered (at self.now), PC A
        connected. Returns (app client or None, ctrl, intr)."""
        sock = self.add_client() if client else None
        self.start()
        self.answer()
        self.glib.fire(self.glib.one("_reconnect_when_ready"))    # no last PC yet: nothing
        ctrl, intr = self.connect_host(A)
        return sock, ctrl, intr

    def link_sources(self):
        return [name for name in ("_on_link_watchdog", "_on_input_check", "_on_ctrl", "_on_intr",
                                  "_on_mouse_due", "_on_writable", "_on_retry")
                if self.glib.find(name)]

    def test_new_probe_timings(self):
        self.assertEqual((daemon.PROBE_MIN_INTERVAL, daemon.CONNECTED_PROBE_INTERVAL,
                          daemon.ACTIVE_PROBE_AGE), (10, 60, 10))
        self.assertEqual((daemon.PROBE_REPLY_MS, daemon.PROBE_STRIKES), (3000, 2))

    def test_watchdog_while_a_pc_is_connected(self):
        self.start()
        self.answer()
        self.assertEqual(self.glib.find("_on_link_watchdog"), [])     # no PC: none
        self.connect_host(A)
        dog = self.glib.one("_on_link_watchdog")
        self.assertEqual(self.timer_ms("_on_link_watchdog"), daemon.CONNECTED_PROBE_INTERVAL * 1000)
        for count in (2, 3):
            self.now += daemon.CONNECTED_PROBE_INTERVAL
            self.assertTrue(self.glib.fire(dog))                      # it repeats
            self.assertEqual(len(self.probes()), count)
            self.assertIn("a PC is connected", self.d.probe[3])
            self.answer()
        # A probe in flight, or one within the rate limit, already tells.
        self.now += daemon.CONNECTED_PROBE_INTERVAL
        self.d.controller_hint("test")
        self.assertTrue(self.glib.fire(dog))
        self.assertEqual(len(self.probes()), 4)
        self.answer()
        self.now += daemon.PROBE_MIN_INTERVAL - 1
        self.assertTrue(self.glib.fire(dog))
        self.assertEqual(len(self.probes()), 4)
        self.assertFalse(self.d.stuck)
        # The link goes: so does the watchdog.
        self.d.detach()
        self.assertEqual(self.glib.find("_on_link_watchdog"), [])
        self.connect_host(A)
        self.assertNotEqual(self.glib.one("_on_link_watchdog"), dog)  # a new one per link
        self.d.disconnect()
        self.assertEqual(self.link_sources(), [])

    def test_a_frozen_chip_on_an_idle_link_is_noticed_and_the_pc_paged_after_the_restart(self):
        client, ctrl, intr = self.connected(client=True)
        self.now += daemon.CONNECTED_PROBE_INTERVAL
        self.glib.fire(self.glib.one("_on_link_watchdog"))
        self.silence()
        self.assertEqual(self.d.host, A)                     # one miss: not yet
        self.silence()
        self.assertTrue(self.d.stuck)
        # The link is dropped: the app sees no PC connected and "bt_stuck",
        # which is what lets its automatic chip restart run.
        self.assertIsNone(self.d.host)
        self.assertTrue(ctrl.closed and intr.closed)
        st = self.statuses(client)[-1]
        self.assertEqual((st["state"], st["error"], st["last_host"]),
                         ("idle", daemon.CONTROLLER_STUCK, A))
        self.assertEqual(self.link_sources(), [])
        dropped = [line for line in self.logs if line.startswith("dropping the link to " + A)]
        self.assertEqual(len(dropped), 1)
        self.assertLess(self.logs.index(self.stuck_logs()[0]), self.logs.index(dropped[0]))
        # No paging while stuck: a key press only asks the chip again.
        sockets = len(self.sockets)
        self.d.handle_client(b"K" + self.KEY)
        self.assertIsNone(self.d.connecting)
        self.assertEqual(len(self.sockets), sockets)
        # The app restarts the chip: its adapter goes away and comes back,
        # airkeysd sets it up again and pages the last PC by itself.
        self.d._on_interfaces_removed(ADAPTER, ["org.bluez.Adapter1"])
        self.d._on_interfaces_added(ADAPTER, {"org.bluez.Adapter1": {}})
        self.assertFalse(self.d.stuck)
        self.glib.fire(self.glib.one("_on_bluez_timer"))
        self.assertTrue(self.d.ready)
        self.glib.fire(self.glib.one("_reconnect_when_ready"))
        self.assertEqual(self.d.connecting[0], A)
        self.glib.fire(self.glib.one("_on_connected"), FakeGLib.IO_OUT)   # control channel
        self.glib.fire(self.glib.one("_on_connected"), FakeGLib.IO_OUT)   # interrupt channel
        self.assertEqual(self.d.host, A)
        st = self.statuses(client)[-1]
        self.assertEqual((st["state"], st["error"]), ("connected", None))
        self.glib.one("_on_link_watchdog")
        # The new chip has not answered yet: the first key probes it at once.
        self.d.handle_client(b"K" + self.KEY)
        self.assertEqual(self.d.probe[3], "the app sent input to the PC")
        self.assertEqual(self.glib.find("_on_probe_due"), [])     # (it covers the one after ready)

    def test_input_probes_unless_an_answer_is_recent(self):
        self.connected()
        self.assertEqual(len(self.probes()), 1)
        # Answered just now: no probe, but one check once that answer is
        # ACTIVE_PROBE_AGE s old (the chip may have frozen right after it).
        self.now += 1
        self.d.handle_client(b"K" + self.KEY)
        check = self.glib.one("_on_input_check")
        self.assertEqual(self.timer_ms("_on_input_check"), (daemon.ACTIVE_PROBE_AGE - 1) * 1000)
        for _ in range(40):                                   # typing on: still that one timer
            self.now += 0.125
            self.d.handle_client(b"K" + self.KEY)
            self.d.handle_client(b"M" + mouse(3, 1))
        self.assertEqual(self.glib.find("_on_input_check"), [check])
        self.assertEqual(len(self.probes()), 1)
        self.now += daemon.ACTIVE_PROBE_AGE - 6
        self.glib.fire(check)
        self.assertEqual(len(self.probes()), 2)
        self.assertEqual(self.d.probe[3], "the app sent input to the PC")
        self.answer()
        # No answer in the last ACTIVE_PROBE_AGE s: the next input (mouse
        # motion too) probes at once, one at a time.
        self.now += daemon.ACTIVE_PROBE_AGE
        self.d.handle_client(b"M" + mouse(2))
        self.assertEqual(len(self.probes()), 3)
        self.assertEqual(self.glib.find("_on_input_check"), [])
        self.d.handle_client(b"K" + self.KEY)
        self.assertEqual(len(self.probes()), 3)
        self.answer()
        # Not connected: input pages the PC instead (no probe for it).
        self.d.detach()
        self.now += daemon.ACTIVE_PROBE_AGE
        self.d.probe_on_input()
        self.assertEqual(len(self.probes()), 3)

    def test_an_answer_after_the_input_covers_it(self):
        self.connected()
        self.now += 3
        self.d.handle_client(b"K" + self.KEY)
        check = self.glib.one("_on_input_check")
        self.now += 4
        self.d.probe_answered({"status": 0})                  # e.g. the watchdog's probe
        self.now += 3
        self.glib.fire(check)
        self.assertEqual(len(self.probes()), 1)
        self.assertEqual(self.glib.find("_on_probe_due"), [])
        self.now += 1
        self.d.handle_client(b"K" + self.KEY)                 # a new check for the new answer
        self.assertEqual(self.timer_ms("_on_input_check"), (daemon.ACTIVE_PROBE_AGE - 4) * 1000)

    def test_input_after_a_newer_answer_is_checked_too(self):
        # A key arms a check for the answer before it. The watchdog's probe is
        # answered, one more key comes while the check is pending, and the
        # chip freezes: the check must move on to that newer answer, so the
        # freeze is not left to the next watchdog round a minute later.
        self.connected()
        self.now += 1
        self.d.handle_client(b"K" + self.KEY)
        check = self.glib.one("_on_input_check")
        self.now += 4
        self.d.probe_answered({"status": 0})                  # e.g. the watchdog's probe
        self.now += 1
        self.d.handle_client(b"K" + self.KEY)                 # held back: a check is pending
        self.now += daemon.ACTIVE_PROBE_AGE - 6
        self.glib.fire(check)
        self.assertEqual(len(self.probes()), 1)               # the newer answer is only 5 s old
        self.assertEqual(self.timer_ms("_on_input_check"), (daemon.ACTIVE_PROBE_AGE - 5) * 1000)
        self.now += daemon.ACTIVE_PROBE_AGE - 5
        self.glib.fire(self.glib.one("_on_input_check"))
        self.assertEqual(len(self.probes()), 2)               # the frozen chip is asked
        self.silence()
        self.silence()
        self.assertTrue(self.d.stuck)
        self.assertIsNone(self.d.host)

    def test_the_link_going_takes_its_input_check(self):
        # A check left behind would block the next link's (probe_on_input
        # returns while one is in self.watches) until it fired.
        self.connected()
        self.now += 3
        self.d.handle_client(b"K" + self.KEY)
        self.glib.one("_on_input_check")
        self.d.detach()
        self.assertEqual(self.glib.find("_on_input_check"), [])
        self.assertNotIn("input_check", self.d.watches)
        self.connect_host(A)
        self.d.handle_client(b"K" + self.KEY)
        self.glib.one("_on_input_check")                      # the new link's own
        # Also when the chip is taken as stuck with a check pending.
        self.now += daemon.ACTIVE_PROBE_AGE - 3 - 0.5
        self.d.handle_client(b"K" + self.KEY)
        self.now += 0.5
        self.d.controller_hint("test")                        # a probe goes out
        self.assertEqual(len(self.probes()), 2)
        self.glib.one("_on_input_check")
        self.silence()
        self.silence()
        self.assertTrue(self.d.stuck)
        self.assertIsNone(self.d.host)
        self.assertEqual(self.glib.find("_on_input_check"), [])
        self.assertNotIn("input_check", self.d.watches)

    def test_input_probes_respect_the_rate_limit(self):
        self.connected()                                      # answered at self.now
        # A check that fires a hair early (before the rate limit ends) is
        # deferred, not dropped.
        self.now += 3
        self.d.handle_client(b"K" + self.KEY)
        self.now += daemon.ACTIVE_PROBE_AGE - 3 - 0.2
        self.glib.fire(self.glib.one("_on_input_check"))
        self.assertEqual(len(self.probes()), 1)
        due = self.glib.one("_on_probe_due")
        self.now += 0.2
        self.glib.fire(due)
        self.assertEqual(len(self.probes()), 2)
        self.answer()
        # A probe that could not go out still counts for the rate limit: no
        # retry at every key press, one when the interval ends.
        self.hci_send_error = errno.ENETDOWN
        self.now += daemon.ACTIVE_PROBE_AGE
        self.d.handle_client(b"K" + self.KEY)
        sockets = len(self.hcis)
        self.assertIsNone(self.d.probe)
        for _ in range(20):
            self.now += 0.25
            self.d.handle_client(b"K" + self.KEY)
        self.assertEqual(len(self.hcis), sockets)
        due = self.glib.one("_on_probe_due")                  # one for all those keys
        self.now += daemon.PROBE_MIN_INTERVAL - 5
        self.glib.fire(due)
        self.assertEqual(len(self.hcis), sockets + 1)
        self.d.handle_client(b"K" + self.KEY)
        self.assertEqual(len(self.hcis), sockets + 1)

    def test_a_key_held_back_by_the_rate_limit_is_not_lost(self):
        # The chip missed two probes in a row, then a PC got through all the
        # same (the chip works after all). The last answer is old, but the
        # rate limit holds a new probe back: the user's one key press inside
        # that interval must still lead to a probe, once the interval ends.
        self.make_stuck()                                     # two probes, no answer
        sent_at = self.now
        self.now += 1
        self.connect_host(A)
        self.assertFalse(self.d.stuck)
        self.now += 1
        self.d.handle_client(b"K" + self.KEY)
        self.assertEqual(len(self.probes()), 2)               # held back...
        due = self.glib.one("_on_probe_due")
        self.assertEqual(self.timer_ms("_on_probe_due"), (daemon.PROBE_MIN_INTERVAL - 2) * 1000)
        self.assertEqual(self.glib.find("_on_input_check"), [])
        self.now = sent_at + daemon.PROBE_MIN_INTERVAL
        self.glib.fire(due)
        self.assertEqual(len(self.probes()), 3)               # ...but not lost
        self.assertEqual(self.d.probe[3], "the app sent input to the PC")
        # Still no answer: two misses in a row drop the link.
        self.silence()
        self.silence()
        self.assertTrue(self.d.stuck)
        self.assertIsNone(self.d.host)

    def test_continuous_typing_costs_one_probe_every_ten_seconds(self):
        self.connected()
        step, sent_at, due = 0.125, [self.now], {}            # (exact in binary)
        timers = ("_on_input_check", "_on_probe_due")
        for _ in range(int(60 / step)):                       # a key every 125 ms for a minute
            self.now += step
            for sid in [sid for name in timers for sid in self.glib.find(name)]:
                if self.now >= due[sid]:
                    self.glib.fire(sid)
            for _ in range(2):
                if self.d.probe:
                    sent_at.append(self.now)
                    self.answer()
                self.d.handle_client(b"K" + self.KEY)
            for sid in [sid for name in timers for sid in self.glib.find(name)]:
                due.setdefault(sid, self.now + self.glib.sources[sid][1] / 1000.0)
        gaps = [b - a for a, b in zip(sent_at, sent_at[1:])]
        self.assertEqual(len(gaps), 6, sent_at)
        self.assertEqual(set(gaps), {daemon.ACTIVE_PROBE_AGE}, sent_at)

    def test_a_freeze_while_typing_is_noticed_within_seconds(self):
        client, ctrl, intr = self.connected(client=True)
        # The chip freezes right after answering; the user goes on typing.
        self.now += 1
        self.d.handle_client(b"K" + self.KEY)
        self.d.handle_client(b"M" + mouse(5))
        self.now += daemon.ACTIVE_PROBE_AGE - 1
        self.glib.fire(self.glib.one("_on_input_check"))
        self.silence()
        self.d.handle_client(b"K" + bytes(8))                 # while the confirming one waits
        self.assertEqual(len(self.probes()), 3)
        self.silence()
        # ACTIVE_PROBE_AGE s + two probes after the first key: stuck, link dropped.
        self.assertTrue(self.d.stuck)
        self.assertIsNone(self.d.host)
        self.assertEqual(len(self.d.outbox), 0)
        self.assertEqual(self.link_sources(), [])
        st = self.statuses(client)[-1]
        self.assertEqual((st["state"], st["error"]), ("idle", daemon.CONTROLLER_STUCK))
        self.assertEqual(len(self.stuck_logs()), 1)

    def test_a_pc_connecting_resets_the_misses(self):
        # One probe missed, the confirming one in flight, then a PC gets
        # through: the chip works, so it takes two new misses to drop it.
        self.start()
        self.silence()
        self.assertEqual(self.d.probe_misses, 1)
        self.connect_host(A)
        self.assertEqual(self.d.probe_misses, 0)
        self.silence()
        self.assertFalse(self.d.stuck)
        self.assertEqual(self.d.host, A)
        self.answer()
        self.assertEqual(self.d.probe_misses, 0)

    def test_fake_stuck_with_a_connected_pc(self):
        # AIRKEYS_FAKE_STUCK=1: a connected PC's link is dropped too, so the
        # app's restart can be tried with a PC connected.
        self.d.fake_stuck = 1
        client = self.add_client()
        self.start()
        self.glib.fire(self.glib.one("_reconnect_when_ready"))
        ctrl, intr = self.connect_host(A)
        self.answer()                                         # ignored
        self.silence()
        self.answer()
        self.silence()
        self.assertTrue(self.d.stuck)
        self.assertIsNone(self.d.host)
        self.assertTrue(intr.closed)
        st = self.statuses(client)[-1]
        self.assertEqual((st["state"], st["error"]), ("idle", daemon.CONTROLLER_STUCK))
        # The app restarts the chip; the PC is paged again and connects...
        self.d._on_interfaces_added(ADAPTER, {"org.bluez.Adapter1": {}})
        self.glib.fire(self.glib.one("_on_bluez_timer"))
        self.glib.fire(self.glib.one("_reconnect_when_ready"))
        self.glib.fire(self.glib.one("_on_connected"), FakeGLib.IO_OUT)
        self.glib.fire(self.glib.one("_on_connected"), FakeGLib.IO_OUT)
        self.assertEqual(self.statuses(client)[-1]["state"], "connected")
        # ...and the first key press finds the "stuck" chip again.
        self.d.handle_client(b"K" + self.KEY)
        self.answer()
        self.silence()
        self.answer()
        self.silence()
        self.assertTrue(self.d.stuck)
        self.assertIsNone(self.d.host)
        self.assertEqual(self.statuses(client)[-1]["error"], daemon.CONTROLLER_STUCK)


def press(usage, mods=0):
    return bytes([mods, 0, usage, 0, 0, 0, 0, 0])


UP = bytes(8)


def phrase(usages):
    """Keyboard reports that type one letter per usage: press, all up."""
    reports = []
    for usage in usages:
        reports += [press(usage), UP]
    return reports


# A dictated phrase whose reports must never reach a log: "secreto" as usages.
SECRET = phrase([0x16, 0x08, 0x06, 0x15, 0x08, 0x17, 0x12])


class RadioOffTest(DaemonHarness):
    """Bluetooth turned off: blocked (rfkill, as Gh0st OS boots) or powered
    down. airkeysd says so, waits, and never turns it on by itself."""

    def setUp(self):
        super().setUp()
        self.pm = FakeProfileManager()
        self.d.profile_manager = lambda: self.pm
        self.d.find_adapter = lambda: ADAPTER
        self.blocked = False
        self.d.set_adapter = self.set_bluez
        self.classes = []
        self.d.set_device_class = lambda: self.classes.append(self.adapter.get("Powered"))
        self.client = self.add_client()

    def set_bluez(self, name, value):
        """BlueZ 5.82: Powered is refused while the radio is blocked, and
        Discoverable while it is off (both only logged by airkeysd)."""
        if name == "Powered" and value and self.blocked:
            self.adapter_sets.append(("Powered refused", value))
        elif name == "Discoverable" and not self.adapter.get("Powered"):
            self.adapter_sets.append(("Discoverable refused", value))
        else:
            self.set_adapter(name, value)

    def start(self, powered, state, blocked=False):
        """airkeysd starting with the radio like this."""
        self.adapter.update(Powered=powered, PowerState=state)
        self.blocked = blocked
        d = self.d
        d.ready = d.adapter_ready = d.profile_registered = False
        d.adapter_path = None
        return d.bring_up()

    def radio(self, **changed):
        """BlueZ changes the adapter's properties and says so; a moment later
        airkeysd reads them."""
        self.adapter.update(changed)
        self.d._on_adapter_changed("org.bluez.Adapter1", changed, [], path=ADAPTER)
        for sid in self.glib.find("_on_radio_settled"):
            self.glib.fire(sid)

    def error(self):
        return self.statuses(self.client)[-1]["error"]

    def sets(self, name):
        return [v for n, v in self.adapter_sets if n == name]

    def test_blocked_at_start_says_so_until_it_is_turned_on(self):
        self.known(A)
        self.d.saved["last_host"] = A
        self.assertTrue(self.start(False, "off-blocked", blocked=True))
        self.assertEqual(self.error(), "bt_off")
        self.assertEqual(sum("Bluetooth is off" in line for line in self.logs), 1)
        # Nothing pages the PC and no pairing starts: nobody would see it.
        self.glib.fire(self.glib.one("_reconnect_when_ready"))
        self.d.handle_client(b'J{"cmd": "connect"}')
        self.d.send_report(hidp.REPORT_KEYBOARD, bytes([0, 0, 4, 0, 0, 0, 0, 0]))
        self.assertIsNone(self.d.connecting)
        self.d.handle_client(b'J{"cmd": "pair", "on": true, "system": "linux"}')
        self.assertFalse(self.d.pairing)
        self.assertEqual((self.sets("Discoverable"), self.sets("Pairable")), ([], []))
        st = self.statuses(self.client)[-1]
        self.assertEqual((st["state"], st["error"]), ("idle", "bt_off"))
        self.assertIn("pairing refused: Bluetooth is off", self.logs)
        # The user turns it on: as when Bluetooth becomes ready.
        self.blocked = False
        self.classes.clear()
        self.radio(PowerState="off-enabling")         # not on yet
        self.assertEqual(self.classes, [])
        self.radio(Powered=True, PowerState="on")
        self.assertIsNone(self.error())
        self.assertEqual(self.classes, [True])        # the class of device, with the power on
        self.glib.one("_on_probe_due")
        self.glib.fire(self.glib.one("_reconnect_when_ready"))
        self.assertEqual(self.d.connecting[0], A)
        self.d.set_pairing(True)
        self.assertTrue(self.d.pairing)
        self.assertEqual(self.sets("Discoverable"), [True])

    def test_never_turns_it_on_again(self):
        self.assertTrue(self.start(True, "on"))
        self.assertIsNone(self.error())
        self.adapter_sets.clear()
        for state in ("off", "off-blocked"):          # bluetoothctl power off; rfkill block
            self.radio(Powered=False, PowerState=state)
            self.assertEqual(self.error(), "bt_off")
        for sid in self.glib.find("_on_bluez_timer") + self.glib.find("_reconnect_when_ready"):
            self.glib.fire(sid)
        self.d.handle_client(b'J{"cmd": "pair", "on": true}')
        self.d.handle_client(b'J{"cmd": "connect"}')
        self.assertEqual(self.adapter_sets, [])

    def test_powering_on_at_start_is_not_off(self):
        # bluetoothd is turning it on (the chip loads its firmware): no
        # "Bluetooth is off" for a second at every boot or chip restart.
        self.assertTrue(self.start(False, "off-enabling", blocked=True))
        self.assertIsNone(self.error())
        self.radio(Powered=True, PowerState="on")
        self.assertIsNone(self.error())
        self.assertNotIn("bt_off", [st["error"] for st in self.statuses(self.client)])
        # It failed after all (BlueZ 5.82 then says PowerState "on").
        self.assertTrue(self.start(False, "off-enabling", blocked=True))
        self.radio(PowerState="on")
        self.assertEqual(self.error(), "bt_off")

    def test_older_bluez_without_power_state(self):
        self.adapter.pop("PowerState", None)
        self.adapter["Powered"] = False
        self.assertTrue(self.d.radio_is_off())
        self.adapter["Powered"] = True
        self.assertFalse(self.d.radio_is_off())
        del self.adapter["Powered"]                   # BlueZ does not say
        self.assertIsNone(self.d.radio_is_off())

    def test_turned_off_while_pairing_ends_it(self):
        self.assertTrue(self.start(True, "on"))
        self.adapter["Pairable"] = False
        self.d.set_pairing(True, "linux")
        self.assertEqual(self.adapter["Alias"], daemon.APP_NAME)
        self.radio(Powered=False, PowerState="off-blocked")
        self.assertFalse(self.d.pairing)
        self.assertEqual(self.glib.find("_pairing_expired"), [])
        # bluetoothd still takes the system's settings back.
        self.assertEqual((self.adapter["Alias"], self.adapter["Pairable"]), ("cardputer", False))
        self.assertEqual(self.agent[-1], False)
        st = self.statuses(self.client)[-1]
        self.assertEqual((st["state"], st["error"]), ("idle", "bt_off"))
        # Turned on again: pairing does not come back by itself.
        self.radio(Powered=True, PowerState="on")
        self.assertFalse(self.d.pairing)

    def test_turned_off_while_paging(self):
        self.known(A)
        self.d.saved["last_host"] = A
        self.assertTrue(self.start(True, "on"))
        self.d.reconnect(force=True)
        sock = self.d.connecting[1]
        self.radio(Powered=False, PowerState="off")
        self.assertIsNone(self.d.connecting)
        self.assertTrue(sock.closed)
        self.assertEqual(self.glib.find("_connect_timeout"), [])

    def test_turned_off_while_the_user_waits_for_a_device(self):
        self.known(A, B)
        self.assertTrue(self.start(True, "on"))
        self.d.handle_client(daemon.ipc.command("connect", addr=B))
        self.assertIsNotNone(self.d.wanted)
        self.radio(Powered=False, PowerState="off-blocked")
        self.assertEqual((self.d.wanted, self.glib.find("_on_wanted_expired")), (None, []))
        self.assertIsNone(self.statuses(self.client)[-1]["connect_failed"])     # (the error says it)
        for kw in ({}, {"addr": A}):                  # asked for while it is off
            self.d.handle_client(daemon.ipc.command("connect", **kw))
            self.assertEqual((self.d.wanted, self.d.connecting), (None, None))
            self.assertEqual(self.error(), "bt_off")
        self.radio(Powered=True, PowerState="on")
        self.d.last_reconnect = -1000.0
        self.glib.fire(self.glib.find("_reconnect_when_ready")[-1])
        self.assertEqual(self.d.connecting[0], A)     # the last one asked for

    def test_off_is_never_a_stuck_chip(self):
        # A probe in flight when the radio goes off must not count.
        hci = FakeSocket("hci")
        self.d.hci_socket = lambda dev: hci
        self.assertTrue(self.start(True, "on"))
        self.assertTrue(self.d.probe_controller("test"))
        self.d.probe_misses = 1
        self.radio(Powered=False, PowerState="off-blocked")
        self.assertIsNone(self.d.probe)
        self.assertTrue(hci.closed)
        self.assertEqual((self.d.probe_misses, self.d.stuck), (0, False))
        # What BlueZ answers while it is off does not ask for a probe.
        for name, text in (("org.bluez.Error.Blocked", "Blocked through rfkill"),
                           ("org.bluez.Error.Failed", "Not Powered"),
                           ("org.bluez.Error.Busy", "")):
            self.assertFalse(daemon.call_timed_out(FakeDBusException(text, name=name)), name)

    def test_a_frozen_chip_turned_off_and_on_is_still_frozen(self):
        # Turning Bluetooth off and on is what people try first. It cannot be
        # turned on again until the chip is restarted: "turn it on in Settings"
        # would be a dead end, and the app restarts the chip only for bt_stuck.
        self.assertTrue(self.start(True, "on"))
        self.d.stuck = True
        self.radio(Powered=False, PowerState="off")
        self.assertEqual(self.error(), "bt_stuck")
        self.radio(PowerState="off-enabling")
        self.radio(PowerState="on")                   # it failed (BlueZ 5.82 says so)
        self.assertEqual(self.error(), "bt_stuck")
        self.d._on_interfaces_removed(ADAPTER, ["org.bluez.Adapter1"])      # the app restarts it
        self.assertFalse(self.d.stuck)
        self.assertTrue(self.start(True, "on"))
        self.assertIsNone(self.error())
        # One that did come back on took the commands: it is not stuck.
        self.d.stuck = True
        self.radio(Powered=False, PowerState="off")
        self.radio(Powered=True, PowerState="on")
        self.assertIsNone(self.error())

    def test_the_setup_comes_first(self):
        self.pm.failures = [not_permitted(), not_permitted()]
        self.assertFalse(self.start(False, "off-blocked", blocked=True))
        self.assertEqual(self.error(), "hid_busy")
        self.radio(Powered=True, PowerState="on")     # still hid_busy, and tried again
        self.assertEqual((self.error(), len(self.pm.registered)), ("hid_busy", 2))

    def test_without_bluetoothd_it_is_not_off(self):
        self.assertTrue(self.start(False, "off-blocked", blocked=True))
        self.d._on_bluez_owner(daemon.BLUEZ, ":1.4", "")
        self.assertIsNone(self.error())               # the app's "service stopped" instead

    def test_a_bluetoothd_that_stops_did_not_turn_it_off(self):
        # bluetoothd turns its adapters off before it leaves (each restart,
        # e.g. the Bluetooth setup's): no "Bluetooth is off" in between.
        self.assertTrue(self.start(True, "on"))
        self.adapter.update(Powered=False, PowerState="off")
        self.d._on_adapter_changed("org.bluez.Adapter1", {"Powered": False}, [], path=ADAPTER)
        self.assertEqual(self.glib.sources[self.glib.one("_on_radio_settled")][1],
                         daemon.BLUEZ_SETTLE_SECONDS * 1000)
        self.d._on_bluez_owner(daemon.BLUEZ, ":1.4", "")
        self.glib.fire(self.glib.one("_on_radio_settled"))
        self.assertFalse(self.d.radio_off)
        self.assertNotIn("bt_off", [st["error"] for st in self.statuses(self.client)])

    def test_off_and_on_again_at_once(self):
        # APPLaunch's Settings > Bluetooth > "B: reset". No "Bluetooth is off",
        # but what the radio forgot is set again: pairing stays visible.
        self.assertTrue(self.start(True, "on"))
        hci = []
        self.d.hci_socket = lambda dev: hci.append(FakeSocket("hci")) or hci[-1]
        self.d.set_pairing(True)
        self.adapter["Discoverable"] = False
        self.adapter_sets.clear()
        self.classes.clear()
        for powered in (False, True):
            self.adapter["Powered"] = powered
            self.d._on_adapter_changed("org.bluez.Adapter1", {"Powered": powered}, [],
                                       path=ADAPTER)
        self.glib.fire(self.glib.one("_on_radio_settled"))
        self.assertFalse(self.d.radio_off)
        self.assertNotIn("bt_off", [st["error"] for st in self.statuses(self.client)])
        self.assertTrue(self.d.pairing)
        self.assertEqual(self.sets("Discoverable"), [True])
        self.assertTrue(self.classes)
        # The pairing watch knows nothing of the links that were cut: a new one.
        self.assertEqual([s.closed for s in hci], [True, False])
        self.d._on_adapter_changed("org.bluez.Adapter1", {"Powered": True}, [], path=ADAPTER)
        self.adapter_sets.clear()
        self.glib.fire(self.glib.one("_on_radio_settled"))      # nothing new: nothing done
        self.assertEqual(self.adapter_sets, [])

    def test_stop_leaves_no_timer(self):
        self.assertTrue(self.start(True, "on"))
        self.d._on_adapter_changed("org.bluez.Adapter1", {"Powered": False}, [], path=ADAPTER)
        with mock.patch.object(daemon.ipc, "SOCKET_PATH", os.path.join(self.tmp.name, "hid.sock")):
            self.d.stop()
        self.assertEqual(self.glib.find("_on_radio_settled"), [])

    def test_other_adapters_and_properties_are_ignored(self):
        self.assertTrue(self.start(True, "on"))
        self.d._on_adapter_changed("org.bluez.Adapter1", {"Powered": False}, [],
                                   path="/org/bluez/hci1")
        self.adapter["Powered"] = False
        self.d._on_adapter_changed("org.bluez.Adapter1", {"Discovering": True}, [], path=ADAPTER)
        self.assertEqual(self.glib.find("_on_radio_settled"), [])

    def test_pairable_stays_on_while_pairing(self):
        # Gh0st OS's Settings set Pairable to False when they open, and the
        # kernel then refuses the PC ("pairing not allowed").
        self.assertTrue(self.start(True, "on"))
        self.adapter_sets.clear()
        self.radio(Pairable=False)
        self.assertEqual(self.adapter_sets, [])       # not pairing: the system's own business
        self.d.set_pairing(True)
        self.adapter_sets.clear()
        self.radio(Pairable=False)
        self.assertEqual(self.adapter_sets, [("Pairable", True)])
        self.radio(Pairable=True)
        self.assertEqual(self.adapter_sets, [("Pairable", True)])
        self.d.set_pairing(False)
        self.assertEqual(self.adapter["Pairable"], False)    # as it was before

    def test_watch_bluez_follows_the_adapter(self):
        self.d.bus = mock.MagicMock()
        self.d.watch_bluez()
        calls = {c.kwargs.get("arg0"): c for c in self.d.bus.add_signal_receiver.call_args_list}
        changed = calls["org.bluez.Adapter1"]
        self.assertEqual(changed.args[0], self.d._on_adapter_changed)
        self.assertEqual((changed.kwargs["bus_name"], changed.kwargs["arg0"],
                          changed.kwargs["path_keyword"]),
                         (daemon.BLUEZ, "org.bluez.Adapter1", "path"))


class TypingTest(DaemonHarness):
    """The T message (voice dictation): paced typing, its ends and events."""

    def setUp(self):
        super().setUp()
        self.ipc = daemon.ipc

    def connected(self):
        """A connected PC and one app."""
        client = self.add_client()
        ctrl, intr = self.connect_host(A)
        return client, intr

    def send(self, client, msg):
        """msg arrives from client, through its socket watch (as on the device)."""
        client.inbox.append(msg)
        self.glib.fire(self.d.clients[client.fd][1], FakeGLib.IO_IN)

    def type(self, client, batch_id, reports):
        self.send(client, self.ipc.typing(batch_id, reports))

    @staticmethod
    def events(client):
        out = []
        for m in client.sent:
            if m[:1] == b"J":
                obj = json.loads(m[1:])
                if "ev" in obj:
                    out.append((obj["ev"], obj["id"], obj["result"], obj["sent"]))
        return out

    @staticmethod
    def keys(intr):
        """Keyboard reports the PC got."""
        return [m[2:] for m in intr.sent if m[:2] == bytes([0xA1, hidp.REPORT_KEYBOARD])]

    def timer(self):
        """The typing timer's interval in ms (None: no timer)."""
        sids = self.glib.find("_on_type_timer")
        self.assertLessEqual(len(sids), 1)
        return self.glib.sources[sids[0]][1] if sids else None

    def tick(self):
        self.glib.fire(self.glib.one("_on_type_timer"))

    def run_out(self, limit=10000):
        """Fire the typing timer until it is gone."""
        for _ in range(limit):
            if not self.glib.find("_on_type_timer"):
                return
            self.tick()
        self.fail("typing never ended")

    # ------------------------------------------------------------ status
    def test_status_says_it_takes_typing(self):
        self.assertIn("type", self.d.status()["features"])
        client = self.add_client()
        self.assertIn("type", self.statuses(client)[0]["features"])

    # ------------------------------------------------------------ parsing
    def test_malformed_typing_messages_are_ignored_and_logged_once_without_their_bytes(self):
        client, intr = self.connected()
        good = self.ipc.typing(1, SECRET)
        for msg in (good[:3], good[:-1], good + b"\x00", b"T", b"T\x01",
                    b"T\x01\x00" + b"".join(SECRET) * 40):           # 560 reports: too many
            self.send(client, msg)
        self.assertEqual(self.keys(intr), [])
        self.assertEqual(self.events(client), [])
        self.assertIsNone(self.timer())
        notes = [line for line in self.logs if "typing message" in line]
        self.assertEqual(len(notes), 1)
        self.assertIn("%d bytes" % 3, notes[0])
        self.assertNotIn("x16", " ".join(self.logs))
        self.assertNotIn(b"".join(SECRET).hex(), " ".join(self.logs))

    def test_the_client_watch_reads_typing_messages(self):
        client, intr = self.connected()
        self.type(client, 5, phrase([4]))
        self.run_out()
        self.assertEqual(self.keys(intr), phrase([4]))
        self.assertEqual(self.events(client), [("typed", 5, "done", 2)])

    # ------------------------------------------------------------ pacing
    def test_one_report_at_a_time_every_12_ms(self):
        client, intr = self.connected()
        reports = phrase([4, 5, 6])
        self.type(client, 1, reports)
        self.assertEqual(self.keys(intr), reports[:1])        # the first one at once
        self.assertEqual(self.timer(), daemon.TYPE_INTERVAL_MS)
        self.assertEqual(daemon.TYPE_INTERVAL_MS, 12)
        for n in range(2, len(reports) + 1):
            self.tick()
            self.assertEqual(self.keys(intr), reports[:n])
        # The last report went at once: its batch is done, nothing is left.
        self.assertEqual(self.events(client), [("typed", 1, "done", 6)])
        self.assertIsNone(self.timer())
        self.assertEqual(self.d.typing, collections.deque())
        self.assertEqual(self.d.type_queued, 0)

    def test_a_long_phrase_never_fills_the_hid_outbox(self):
        client, intr = self.connected()
        reports = phrase(list(range(4, 30)) * 9)             # 468 reports
        self.type(client, 2, reports)
        total = 0
        while self.glib.find("_on_type_timer"):
            self.assertLessEqual(len(self.d.outbox), 1)
            total += self.timer()
            self.tick()
        self.assertEqual(self.keys(intr), reports)            # every one, in order
        self.assertEqual(total, daemon.TYPE_INTERVAL_MS * (len(reports) - 1))
        self.assertEqual(self.events(client), [("typed", 2, "done", len(reports))])

    def test_nothing_moves_while_the_link_has_not_taken_the_last_report(self):
        client, intr = self.connected()
        reports = phrase([4, 5, 6, 7])
        intr.room = 1
        self.type(client, 1, reports)
        self.tick()                                   # report 2: EAGAIN, waits in the outbox
        self.assertEqual(self.keys(intr), reports[:1])
        self.assertEqual(len(self.d.outbox), 1)
        self.assertIn("out", self.d.watches)
        intervals = []
        for _ in range(5):
            intervals.append(self.timer())
            self.tick()                               # busy: doubles, nothing moves
            self.assertEqual(len(self.d.outbox), 1)
        intervals.append(self.timer())
        self.assertEqual(intervals, [12, 24, 48, 96, 96, 96])
        self.assertEqual(daemon.TYPE_MAX_INTERVAL_MS, 96)
        # Room again: the outbox empties, and the pace comes back step by step.
        intr.room = None
        self.glib.fire(self.glib.one("_on_writable"), FakeGLib.IO_OUT)
        self.assertEqual(self.keys(intr), reports[:2])
        self.tick()
        self.assertEqual(self.keys(intr), reports[:3])
        self.assertEqual(self.timer(), 48)
        self.tick()
        self.assertEqual(self.timer(), 24)
        self.tick()
        self.assertEqual(self.timer(), 12)
        self.run_out()
        self.assertEqual(self.keys(intr), reports)
        self.assertEqual(self.events(client), [("typed", 1, "done", 8)])

    def test_a_retry_watch_also_holds_it_back(self):
        client, intr = self.connected()
        intr.room = 0
        self.type(client, 1, phrase([4, 5]))
        self.glib.fire(self.glib.one("_on_writable"), FakeGLib.IO_OUT)   # writable, still full
        self.glib.one("_on_retry")
        self.tick()
        self.assertEqual(len(self.d.outbox), 1)
        self.assertEqual(self.keys(intr), [])

    def test_a_busy_outbox_at_the_start_does_not_slow_it_down(self):
        client, intr = self.connected()
        intr.room = 0
        self.d.send_report(hidp.REPORT_KEYBOARD, press(9))   # the app's own key waits
        self.type(client, 1, phrase([4]))
        self.assertEqual(self.timer(), daemon.TYPE_INTERVAL_MS)
        self.assertEqual(len(self.d.outbox), 1)              # the typing waits behind it

    def test_the_last_report_must_leave_the_outbox_before_done(self):
        client, intr = self.connected()
        reports = phrase([4])
        intr.room = 1
        self.type(client, 1, reports)
        self.tick()                                   # the release: EAGAIN
        self.assertEqual(self.events(client), [])
        self.tick()
        self.assertEqual(self.events(client), [])
        intr.room = None
        self.glib.fire(self.glib.one("_on_writable"), FakeGLib.IO_OUT)
        self.tick()
        self.assertEqual(self.events(client), [("typed", 1, "done", 2)])
        self.assertIsNone(self.timer())

    def test_batches_queue_in_order(self):
        client, intr = self.connected()
        first, second, third = phrase([4]), phrase([5, 6]), [press(0x2C), UP]
        self.type(client, 1, first)
        self.type(client, 2, second)
        self.type(client, 65535, third)
        self.run_out()
        self.assertEqual(self.keys(intr), first + second + third)
        self.assertEqual(self.events(client), [("typed", 1, "done", 2), ("typed", 2, "done", 4),
                                               ("typed", 65535, "done", 2)])

    def test_typing_goes_on_after_it_ended(self):
        client, intr = self.connected()
        self.type(client, 1, phrase([4]))
        self.run_out()
        self.type(client, 2, phrase([5]))
        self.run_out()
        self.assertEqual(self.keys(intr), phrase([4, 5]))
        self.assertEqual([e[1:3] for e in self.events(client)], [(1, "done"), (2, "done")])

    def test_too_much_queued_refuses_the_batch(self):
        client, intr = self.connected()
        big = phrase([4] * 250)                       # 500 reports
        for batch_id in range(8):                     # 4000 reports: still fits
            self.type(client, batch_id, big)
        self.type(client, 8, SECRET)
        self.assertEqual(self.events(client), [("typed", 8, "cancelled", 0)])
        self.assertEqual(daemon.TYPE_QUEUE_MAX, 4000)
        self.assertNotIn(b"".join(SECRET).hex(), " ".join(self.logs))
        self.run_out()
        self.assertEqual(len(self.keys(intr)), 4000)
        self.assertEqual([e[1:3] for e in self.events(client)[1:]],
                         [(n, "done") for n in range(8)])

    def test_typing_counts_as_input_for_the_controller_check(self):
        client, intr = self.connected()
        self.d.probe_answer_at = self.now                    # a fresh answer
        self.type(client, 1, phrase([4]))
        self.assertEqual(self.d.input_at, self.now)

    # ------------------------------------------------------------ no PC
    def test_no_link_answers_nolink_and_never_pages(self):
        client = self.add_client()
        self.known(A)
        self.d.saved["last_host"] = A
        self.type(client, 3, SECRET)
        self.assertEqual(self.events(client), [("typed", 3, "nolink", 0)])
        self.assertIsNone(self.d.connecting)
        self.assertEqual(self.glib.find("_connect_timeout"), [])
        self.assertEqual(self.sockets, [])                   # no L2CAP socket opened
        self.assertIsNone(self.timer())
        self.assertEqual(self.d.typing, collections.deque())
        # (A key press does page it.)
        self.send(client, b"K" + press(4))
        self.assertIsNotNone(self.d.connecting)

    def test_nolink_while_pairing_or_connecting(self):
        client = self.add_client()
        self.d.set_pairing(True)
        self.type(client, 1, phrase([4]))
        self.d.set_pairing(False)
        self.known(A)
        self.d.saved["last_host"] = A
        self.d.reconnect(force=True)
        self.type(client, 2, phrase([4]))
        self.assertEqual([e[1:3] for e in self.events(client)], [(1, "nolink"), (2, "nolink")])

    # ------------------------------------------------------------ stopping
    def stopped_midway(self, client, intr):
        """Batch 1 (7 letters) typed up to its 5th report (a press), and a
        batch 2 queued behind it."""
        self.type(client, 1, SECRET)
        self.type(client, 2, phrase([4]))
        for _ in range(4):
            self.tick()
        self.assertEqual(self.keys(intr), SECRET[:5])
        self.assertTrue(any(self.d.control.current[hidp.REPORT_KEYBOARD]))

    def assert_stopped(self, client, result, sent):
        self.assertEqual(self.events(client), [("typed", 1, result, sent), ("typed", 2, result, 0)])
        self.assertIsNone(self.timer())
        self.assertEqual(self.d.typing, collections.deque())
        self.assertEqual(self.d.type_queued, 0)
        self.assertIsNone(self.d.type_owner)

    def test_type_stop_cancels_and_releases_the_keys(self):
        client, intr = self.connected()
        self.stopped_midway(client, intr)
        self.send(client, self.ipc.command("type_stop"))
        self.assertEqual(self.keys(intr), SECRET[:5] + [UP])
        self.assert_stopped(client, "cancelled", 5)
        self.send(client, self.ipc.command("type_stop"))      # nothing left: nothing happens
        self.assertEqual(len(self.events(client)), 2)

    def test_stop_while_a_report_waits_counts_it_and_releases_after_it(self):
        client, intr = self.connected()
        self.stopped_midway(client, intr)
        self.tick()                                   # report 6 (all up) goes
        intr.room = 0
        self.tick()                                   # report 7 (a press) waits in the outbox
        self.send(client, self.ipc.command("type_stop"))
        intr.room = None
        self.glib.fire(self.glib.one("_on_writable"), FakeGLib.IO_OUT)
        # It still goes (the link is up), and the release right after it.
        self.assertEqual(self.keys(intr), SECRET[:7] + [UP])
        self.assert_stopped(client, "cancelled", 7)

    def test_stop_after_a_release_sends_no_extra_report(self):
        client, intr = self.connected()
        self.type(client, 1, SECRET)
        self.type(client, 2, phrase([4]))
        self.tick()                                   # 2 reports: a press, then all up
        self.send(client, self.ipc.command("type_stop"))
        self.assertEqual(self.keys(intr), SECRET[:2])
        self.assert_stopped(client, "cancelled", 2)

    def test_any_report_from_the_app_cancels_after_releasing(self):
        for msg in (b"K" + press(9), self.ipc.mouse(0, 5, 0), self.ipc.consumer(0xE9)):
            with self.subTest(kind=msg[:1]):
                self.setUp()
                client, intr = self.connected()
                self.stopped_midway(client, intr)
                self.send(client, msg)
                self.assertEqual(self.keys(intr)[:6], SECRET[:5] + [UP])
                rid = {b"K": 1, b"M": 2, b"C": 3}[msg[:1]]
                self.assertEqual(intr.sent[-1], hidp.input_message(rid, msg[1:]))
                self.assert_stopped(client, "cancelled", 5)

    def test_another_apps_report_cancels_too(self):
        client, intr = self.connected()
        other = self.add_client()
        self.stopped_midway(client, intr)
        self.send(other, b"K" + press(9))
        self.assert_stopped(client, "cancelled", 5)
        self.assertEqual(self.events(other), [])

    def test_events_go_only_to_the_app_that_typed(self):
        # Older apps take any J message for a status.
        client, intr = self.connected()
        old_app = self.add_client()
        self.type(client, 1, phrase([4]))
        self.run_out()
        self.assertEqual(self.events(client), [("typed", 1, "done", 2)])
        self.assertEqual(self.events(old_app), [])

    def test_another_apps_typing_replaces_the_first(self):
        client, intr = self.connected()
        other = self.add_client()
        self.stopped_midway(client, intr)
        self.type(other, 7, phrase([5]))
        self.assertEqual(self.events(client), [("typed", 1, "cancelled", 5),
                                               ("typed", 2, "cancelled", 0)])
        self.assertEqual(self.d.type_owner, other.fd)
        self.run_out()
        self.assertEqual(self.keys(intr), SECRET[:5] + [UP] + phrase([5]))
        self.assertEqual(self.events(other), [("typed", 7, "done", 2)])

    def test_the_typing_app_going_away_cancels(self):
        client, intr = self.connected()
        other = self.add_client()
        self.stopped_midway(client, intr)
        client.recv = lambda size: b""
        self.glib.fire(self.d.clients[client.fd][1], FakeGLib.IO_HUP)
        self.assertNotIn(client.fd, self.d.clients)
        self.assertEqual(self.keys(intr), SECRET[:5] + [UP])
        self.assertIsNone(self.timer())
        self.assertEqual(self.d.typing, collections.deque())
        self.assertEqual(self.events(other), [])
        self.assertEqual(self.events(client), [])     # gone: nobody to tell

    def test_another_app_going_away_does_not(self):
        client, intr = self.connected()
        other = self.add_client()
        self.stopped_midway(client, intr)
        self.d.drop_client(other.fd)
        self.assertEqual(self.timer(), daemon.TYPE_INTERVAL_MS)
        self.run_out()
        self.assertEqual(self.keys(intr), SECRET + phrase([4]))

    def test_last_client_going_away_cancels_typing_without_an_owner(self):
        client, intr = self.connected()
        self.d.handle_client(self.ipc.typing(1, SECRET))      # no client fd
        self.tick()
        self.d.drop_client(client.fd)
        self.assertEqual(self.keys(intr), SECRET[:2])
        self.assertIsNone(self.timer())
        self.assertEqual(self.d.typing, collections.deque())

    def test_link_lost_ends_it_as_lost(self):
        client, intr = self.connected()
        self.stopped_midway(client, intr)
        intr.room = 0
        self.tick()                                   # report 6 waits: never reaches the PC
        self.d.detach()
        self.assertEqual(self.keys(intr), SECRET[:5])  # no release on a dead link
        self.assert_stopped(client, "lost", 5)
        self.assertEqual(self.glib.find("_on_writable"), [])
        self.assertTrue(any("typing batch 1 lost" in line for line in self.logs))
        self.assertNotIn(b"".join(SECRET).hex(), " ".join(self.logs))

    def test_a_dead_link_on_send_ends_it_as_lost(self):
        client, intr = self.connected()
        self.stopped_midway(client, intr)
        intr.error = errno.ECONNRESET
        self.tick()
        self.assertIsNone(self.d.host)
        self.assert_stopped(client, "lost", 5)

    def test_the_link_hanging_up_ends_it_as_lost(self):
        client, intr = self.connected()
        self.stopped_midway(client, intr)
        self.glib.fire(self.d.watches["intr"], FakeGLib.IO_HUP)
        self.assert_stopped(client, "lost", 5)

    def test_another_pc_taking_over_ends_it_as_lost(self):
        client, intr = self.connected()
        self.stopped_midway(client, intr)
        self.known(B)
        self.d.attach(B, FakeSocket("ctrl-b"), FakeSocket("intr-b"))
        self.assertEqual(self.d.host, B)
        self.assert_stopped(client, "lost", 5)

    def test_the_host_check_on_each_step(self):
        client, intr = self.connected()
        self.stopped_midway(client, intr)
        self.d.host = B                               # (attach always detaches first)
        self.tick()
        self.assertEqual(self.keys(intr), SECRET[:5])
        self.assert_stopped(client, "lost", 5)

    def test_pairing_mode_ends_it_as_lost(self):
        client, intr = self.connected()
        self.stopped_midway(client, intr)
        self.send(client, self.ipc.command("pair", on=True))
        self.assert_stopped(client, "lost", 5)

    def test_a_stuck_controller_ends_it_as_lost(self):
        client, intr = self.connected()
        self.stopped_midway(client, intr)
        self.d.probe_misses = daemon.PROBE_STRIKES - 1
        self.d.probe_missed("a test")
        self.assertTrue(self.d.stuck)
        self.assert_stopped(client, "lost", 5)

    def test_daemon_stop_releases_and_cancels(self):
        client, intr = self.connected()
        self.stopped_midway(client, intr)
        self.d.stop()
        self.assertEqual(self.keys(intr), SECRET[:5] + [UP])
        self.assert_stopped(client, "cancelled", 5)

    # ------------------------------------------------------------ events
    def test_an_event_for_a_busy_app_comes_later_in_order(self):
        client, intr = self.connected()
        client.room = 0
        self.type(client, 1, phrase([4]))
        self.run_out()
        self.type(client, 2, phrase([5]))
        self.run_out()
        self.assertEqual(self.events(client), [])
        self.glib.fire(self.glib.one("_on_event_retry"))      # still busy
        self.assertEqual(self.events(client), [])
        client.room = 1
        self.glib.fire(self.glib.one("_on_event_retry"))
        self.assertEqual(self.events(client), [("typed", 1, "done", 2)])
        client.room = None
        self.glib.fire(self.glib.one("_on_event_retry"))
        self.assertEqual(self.events(client), [("typed", 1, "done", 2), ("typed", 2, "done", 2)])
        self.assertEqual(self.glib.find("_on_event_retry"), [])

    def test_a_new_event_waits_behind_the_ones_before_it(self):
        client, intr = self.connected()
        client.room = 0
        self.type(client, 1, phrase([4]))
        self.run_out()
        client.room = None
        self.type(client, 2, phrase([5]))
        self.run_out()
        self.assertEqual(self.events(client), [])
        self.glib.fire(self.glib.one("_on_event_retry"))
        self.assertEqual([e[1] for e in self.events(client)], [1, 2])

    def test_events_waiting_for_an_app_that_left_are_dropped(self):
        client, intr = self.connected()
        client.room = 0
        self.type(client, 1, phrase([4]))
        self.run_out()
        self.glib.one("_on_event_retry")
        self.d.drop_client(client.fd)
        self.assertEqual(self.glib.find("_on_event_retry"), [])
        self.assertEqual(len(self.d.events_waiting), 0)

    def test_the_event_backlog_is_bounded(self):
        client, intr = self.connected()
        client.room = 0
        for batch_id in range(daemon.EVENT_BACKLOG_MAX + 5):
            self.type(client, batch_id, phrase([4]))
            self.run_out()
        self.assertEqual(len(self.d.events_waiting), daemon.EVENT_BACKLOG_MAX)
        client.room = None
        self.glib.fire(self.glib.one("_on_event_retry"))
        self.assertEqual([e[1] for e in self.events(client)],
                         list(range(5, daemon.EVENT_BACKLOG_MAX + 5)))

    def test_a_dead_app_socket_on_an_event_drops_the_app(self):
        client, intr = self.connected()
        self.type(client, 1, phrase([4]))
        client.error = errno.EPIPE
        self.run_out()
        self.assertNotIn(client.fd, self.d.clients)
        self.assertIsNone(self.timer())

    # ------------------------------------------------------------ the rest unchanged
    def test_keys_without_typing_work_as_before(self):
        client, intr = self.connected()
        self.send(client, b"K" + press(4))
        self.send(client, b"K" + UP)
        self.assertEqual(self.keys(intr), [press(4), UP])
        self.assertEqual(self.events(client), [])
        self.assertIsNone(self.timer())

    def test_no_typing_sources_are_left_behind(self):
        client, intr = self.connected()
        self.type(client, 1, phrase([4, 5]))
        self.run_out()
        self.type(client, 2, phrase([4, 5]))
        self.tick()
        self.send(client, self.ipc.command("type_stop"))
        for name in ("_on_type_timer", "_on_event_retry", "_on_writable", "_on_retry"):
            self.assertEqual(self.glib.find(name), [], name)
        self.assertIsNone(self.d.type_timer)
        self.assertIsNone(self.d.event_timer)


# ------------------------------------- devices and the new device (0.3.1)
C = "CC:CC:CC:CC:CC:CC"
E = "EE:EE:EE:EE:EE:EE"


class DevicesHarness(DaemonHarness):
    """The remembered devices and the new one, with BlueZ's side in self.props
    (no tests here)."""

    # Sources of a connection or of pairing mode.
    SOURCES = ("_on_open_due", "_on_wanted_expired", "_connect_timeout", "_on_connected",
               "_on_pending_timeout", "_on_pending_lost", "_pairing_expired", "_on_pair_event",
               "_on_pair_due")

    def setUp(self):
        super().setUp()
        self.setup_devices()

    def setup_devices(self):
        self.client = self.add_client()
        self.agent_obj = daemon.Agent(None, daemon.AGENT_PATH, self.d)

    def command(self, cmd, **kw):
        self.d.handle_client(daemon.ipc.command(cmd, **kw), self.client.fd)

    def status(self):
        return self.statuses(self.client)[-1]

    def states(self):
        return {d["addr"]: d["state"] for d in self.status()["devices"]}

    def info(self):
        """(stage, address) of the last status' pair_info (None: none)."""
        info = self.status()["pair_info"]
        return info and (info["stage"], info["addr"])

    def guess(self):
        """(stage, address) of the computer that airkeysd calls on a guess (None:
        none), of which the app is told nothing."""
        self.assertIsNone(self.info())
        info = self.d.pair_info
        return info and (info["stage"], info["addr"])

    def failed(self):
        entry = self.status()["connect_failed"]
        return entry and (entry["addr"], entry["why"])

    def saved(self):
        with open(daemon.STATE_FILE) as f:
            return json.load(f)

    @staticmethod
    def path(addr):
        return daemon.device_path("/org/bluez/hci0", addr)

    def changed(self, addr, **props):
        """BlueZ changes these properties of a device, and says so."""
        for name, value in props.items():
            self.props[(addr, name)] = value
        self.d._on_device_changed(daemon.DEVICE_IFACE, props, [], path=self.path(addr))

    def device(self, addr, **props):
        for name, value in props.items():
            self.props[(addr, name)] = value

    def pair(self, addr, asked=False):
        """addr pairs, as it goes with kernel 6.12 and BlueZ 5.82: the kernel
        lets it without asking the agent (asked: the agent is asked), BlueZ has
        it as paired and says "Bonded" ("Paired" comes seconds later)."""
        if asked:
            self.agent_obj.RequestAuthorization(self.path(addr))
        self.props[(addr, "Paired")] = self.props[(addr, "Connected")] = True
        self.changed(addr, Bonded=True)

    def window(self, system="windows"):
        self.command("pair", on=True, system=system)
        self.assertTrue(self.d.pairing)

    def fire(self, name, cond=None):
        self.glib.fire(self.glib.one(name), cond)

    def answer(self, err=0):
        """The PC answers the channel we are opening (an errno: it fails)."""
        self.d.connecting[2 if self.d.connecting[2] else 1].so_error = err
        self.fire("_on_connected", FakeGLib.IO_OUT)

    def timer_ms(self, name):
        return self.glib.sources[self.glib.one(name)][1]

    def left(self):
        return sorted(name for name in self.SOURCES for _ in self.glib.find(name))

    def open_sockets(self):
        """HID channels that are still open on our side."""
        return [s for s in self.sockets + self.accepted if not s.closed]

    def assert_quiet(self):
        """No connection and no pairing mode: nothing of them is left."""
        self.assertEqual(self.left(), [])
        self.assertEqual(self.open_sockets(), [])
        self.assertIsNone(self.d.connecting or self.d.pair_info or self.d.wanted or self.d.open_timer)
        self.assertEqual(self.d.pending, {})

    def stop(self):
        with mock.patch.object(daemon.ipc, "SOCKET_PATH", os.path.join(self.tmp.name, "hid.sock")):
            self.d.stop()


class SameWindowTest(DevicesHarness):
    """Two devices pair in one pairing window; only one opens its keyboard."""

    def connects(self, addr):
        self.incoming(addr, CTRL)
        self.incoming(addr, INTR)

    def test_the_one_that_never_connected_is_not_kept(self):
        self.window()
        self.pair(A)                            # a stranger, or the wrong PC
        self.pair(B)
        self.connects(B)
        self.assertEqual((self.d.host, self.d.known_hosts()), (B, [B]))
        self.d.detach()                         # B sleeps: A may not take its place
        self.connects(A)
        self.assertIsNone(self.d.host)

    def test_one_paired_in_an_earlier_window_stays(self):
        # The user's own PC, whose keyboard did not open then.
        self.window()
        self.pair(A)
        self.command("pair", on=False)
        self.window()
        self.pair(B)
        self.connects(B)
        self.assertEqual(sorted(self.d.known_hosts()), sorted([A, B]))


class DevicesStatusTest(DevicesHarness):
    """The status' "devices" (and its size, whatever the devices are called)."""

    def test_devices_feature(self):
        self.assertEqual(daemon.ipc.FEATURE_DEVICES, "devices")
        self.assertIn("devices", self.status()["features"])
        st = self.status()
        self.assertEqual((st["devices"], st["pair_info"], st["connect_failed"]), ([], None, None))

    def test_order_and_states(self):
        self.known(A, B, C)
        self.d.saved["last_host"] = B
        self.d.publish()
        self.assertEqual(self.status()["devices"], [
            {"addr": B, "name": B, "state": None}, {"addr": C, "name": C, "state": None},
            {"addr": A, "name": A, "state": None}])
        self.d.reconnect(force=True)
        self.assertEqual(self.states(), {B: "connecting", C: None, A: None})
        self.incoming(C, CTRL)                        # it connects by itself: ours ends
        self.assertEqual(self.states(), {B: None, C: "connecting", A: None})
        self.incoming(C, INTR)
        self.assertEqual([(d["addr"], d["state"]) for d in self.status()["devices"]],
                         [(C, "connected"), (B, None), (A, None)])
        self.d.detach()                               # the last one stays first
        self.assertEqual([d["addr"] for d in self.status()["devices"]], [C, B, A])

    def test_at_most_twelve_and_only_addresses(self):
        hosts = ["00:00:00:00:00:%02X" % i for i in range(15)]
        self.d.saved = {"hosts": ["nonsense", hosts[0], "aa:aa", 5] + hosts, "last_host": hosts[1]}
        self.d.publish()
        self.assertEqual([d["addr"] for d in self.status()["devices"]],
                         [hosts[1]] + hosts[:3:-1])
        self.assertEqual(len(self.status()["devices"]), daemon.ipc.MAX_DEVICES)

    def test_state_file_without_a_list(self):             # (from 0.1.0)
        self.d.saved = {"last_host": A}
        self.d.publish()
        self.assertEqual([d["addr"] for d in self.status()["devices"]], [A])

    def test_the_status_always_fits_in_one_message(self):
        # BlueZ names have up to 248 bytes; JSON makes each character longer.
        hosts = ["00:00:00:00:00:%02X" % i for i in range(12)]
        for name in ("\U0001F600" * 62, "你" * 82, "\x01" * 248, "\\\"" * 124, "ñ" * 124,
                     "x" * 248, "DESKTOP-PC"):
            with self.subTest(name=name[:4]):
                self.d.names = {addr: name for addr in hosts}
                self.d.saved = {"hosts": list(hosts), "last_host": hosts[3]}
                self.adapter["Alias"] = name
                self.d.host = hosts[3]
                self.d.pairing = True
                self.d.passkey = "9999999999999999"
                self.d.stuck = True
                self.d.pair_info = {"stage": "no_keyboard", "addr": hosts[5]}
                self.d.connect_failed = {"addr": hosts[6], "why": "unpaired"}
                self.d.publish()
                msg = self.client.sent[-1]
                self.assertLessEqual(len(msg), 4096)
                st = json.loads(msg[1:])
                self.assertEqual({d["addr"] for d in st["devices"]}, set(hosts))
                cut = {d["name"] for d in st["devices"]} | {st["pair_info"]["name"],
                                                            st["connect_failed"]["name"]}
                self.assertEqual(len(cut), 1)
                cut = cut.pop()
                self.assertTrue(name.startswith(cut) and 12 <= len(cut) <= 48 or cut == name, cut)
                for whole in (st["host"], st["last_host"], st["adapter"]):
                    self.assertTrue(name.startswith(whole) and len(whole) >= len(cut))
        self.assertEqual(st["host"], "DESKTOP-PC")
        # A new app gets one too.
        self.d.names = {addr: "\U0001F600" * 62 for addr in hosts}
        self.assertLessEqual(len(self.add_client().sent[0]), 4096)

    # -------------------------------------------------------------- names
    def count_names(self):
        asked = []

        def alias(addr):
            asked.append(addr)
            return self.props.get((addr, "Alias")) or addr

        self.d.device_alias = alias
        self.d.names.clear()
        return asked

    def test_names_are_asked_for_once(self):
        asked = self.count_names()
        self.known(A, B)
        self.device(A, Alias="DESKTOP-PC")
        for _ in range(5):
            self.d.publish()
        self.assertEqual(sorted(asked), [A, B])
        self.assertEqual({d["addr"]: d["name"] for d in self.status()["devices"]},
                         {A: "DESKTOP-PC", B: B})
        # Connecting asks again (it may have another name by now).
        self.device(A, Alias="LAPTOP")
        self.connect_host(A)
        self.assertEqual(self.status()["host"], "LAPTOP")
        self.assertIn("connected to %s LAPTOP" % A, " ".join(self.logs))

    def test_a_name_that_changes(self):
        asked = self.count_names()
        self.known(A)
        self.d.publish()
        statuses = len(self.client.sent)
        self.changed(A, Alias="DESKTOP-PC")
        self.assertEqual(len(self.client.sent), statuses + 1)
        self.assertEqual(self.status()["devices"][0]["name"], "DESKTOP-PC")
        self.changed(A, Alias="DESKTOP-PC")                   # nothing new
        self.changed(B, Alias="PHONE")                        # not one of ours
        self.changed(A, RSSI=-50)
        self.assertEqual(len(self.client.sent), statuses + 1)
        self.assertNotIn(B, self.d.names)
        self.assertEqual(asked, [A])

    def test_a_device_bluez_forgot_keeps_its_name(self):
        self.count_names()
        self.known(A)
        self.device(A, Alias="DESKTOP-PC")
        self.d.publish()
        del self.props[(A, "Alias")]
        self.d._on_interfaces_removed(self.path(A), ["org.bluez.Device1"])
        self.d.refresh_names()
        self.d.refresh_name(A)
        self.assertEqual(self.d.status()["last_host"], None)
        self.assertEqual(self.d.status()["devices"][0]["name"], "DESKTOP-PC")

    def test_names_when_bluetooth_gets_ready(self):
        asked = self.count_names()
        self.known(A, B)
        self.device(A, Alias="DESKTOP-PC")
        self.device(B, Alias="LAPTOP")
        d = self.d
        d.ready = d.adapter_ready = False
        d.adapter_path = None
        self.assertEqual(d.status()["devices"][0]["name"], B)     # nobody to ask: not kept
        self.assertEqual(d.names, {})
        d.find_adapter = lambda: "/org/bluez/hci0"
        self.assertTrue(d.bring_up())
        self.assertEqual([e["name"] for e in self.status()["devices"]], ["LAPTOP", "DESKTOP-PC"])
        self.assertEqual(asked, [])                           # all in one call

    def test_the_devices_of_our_adapter(self):
        d = daemon.Daemon({})
        d.bus = mock.MagicMock()
        objects = {"/org/bluez/hci0": {"org.bluez.Adapter1": {}},
                   "/org/bluez/hci0/dev_AA_AA_AA_AA_AA_AA": {"org.bluez.Device1": {"Alias": "PC"}},
                   "/org/bluez/hci0/dev_AA_AA_AA_AA_AA_AA/sep1": {"org.bluez.MediaEndpoint1": {}},
                   "/org/bluez/hci1/dev_BB_BB_BB_BB_BB_BB": {"org.bluez.Device1": {}}}
        with mock.patch.object(daemon.dbus, "Interface") as iface:
            iface.return_value.GetManagedObjects.return_value = objects
            self.assertEqual(d.bluez_devices(), {})           # no adapter: no call
            d.bus.get_object.assert_not_called()
            d.adapter_path = "/org/bluez/hci0"
            self.assertEqual(d.bluez_devices(), {A: {"Alias": "PC"}})
            iface.return_value.GetManagedObjects.side_effect = FakeDBusException("gone")
            self.assertEqual(d.bluez_devices(), {})

    def test_watch_bluez_follows_the_devices(self):
        self.d.bus = mock.MagicMock()
        self.d.watch_bluez()
        calls = {c.kwargs.get("arg0"): c for c in self.d.bus.add_signal_receiver.call_args_list}
        changed = calls["org.bluez.Device1"]
        self.assertEqual(changed.args[0], self.d._on_device_changed)
        self.assertEqual((changed.kwargs["bus_name"], changed.kwargs["arg0"],
                          changed.kwargs["path_keyword"]),
                         (daemon.BLUEZ, "org.bluez.Device1", "path"))


class ChosenDeviceTest(DevicesHarness):
    """"connect" and "forget" with an address: the chosen device wins."""

    def setUp(self):
        super().setUp()
        self.known(A, B, C)
        self.d.saved["last_host"] = A

    def test_connect_lets_go_of_the_current_one(self):
        ctrl, intr = self.connect_host(A)
        self.d.last_reconnect = daemon.time.monotonic()       # no anti-storm wait
        before = len(self.client.sent)
        self.command("connect", addr=B)
        self.assertTrue(ctrl.closed and intr.closed)
        self.assertEqual(self.d.connecting[0], B)
        self.assertEqual((self.saved()["last_host"], self.saved()["hosts"]), (B, [C, A, B]))
        self.assertEqual(self.states(), {A: None, B: "connecting", C: None})
        self.assertEqual(self.status()["state"], "connecting")
        # It was never told as connected to somebody else meanwhile.
        self.assertEqual({st["addr"] for st in self.statuses(self.client)[before:]}, {None})
        # A phone comes back within a second of being let go of: not now.
        self.assertTrue(self.incoming(A, CTRL).closed)
        self.assertTrue(self.incoming(C, INTR).closed)
        self.assertEqual(self.d.connecting[0], B)
        self.answer()
        self.assertTrue(self.incoming(A, CTRL).closed)
        self.answer()
        self.assertEqual(self.d.host, B)
        self.assertEqual(self.states()[B], "connected")
        self.assertTrue(self.incoming(A, CTRL).closed)        # busy, as always
        self.assertEqual(self.left(), [])
        self.assertIsNone(self.d.wanted)
        # The choice is over: B goes away, and A may connect.
        self.d.detach()
        self.incoming(A, CTRL)
        self.incoming(A, INTR)
        self.assertEqual(self.d.host, A)

    def test_the_chosen_one_may_connect_by_itself(self):
        self.command("connect", addr=B)
        out = self.d.connecting[1]
        self.incoming(B, CTRL)                                # collides with our call: it wins
        self.assertTrue(out.closed)
        self.assertTrue(self.incoming(A, CTRL).closed)
        self.incoming(B, INTR)
        self.assertEqual(self.d.host, B)
        self.assertEqual(self.left(), [])

    def test_already_connected_to_it(self):
        ctrl, intr = self.connect_host(A)
        before = len(self.client.sent)
        self.command("connect", addr=A)
        self.assertFalse(ctrl.closed or intr.closed)
        self.assertEqual(len(self.client.sent), before + 1)
        self.assertIsNone(self.d.wanted)
        self.assertEqual(self.left(), [])

    def test_an_address_that_is_no_remembered_device_changes_nothing(self):
        ctrl, intr = self.connect_host(A)
        self.device(E, Paired=True, Connected=True, Icon="computer")
        saved = json.dumps(self.d.saved)
        for addr in (E, "", "nonsense", None, 5, ["x"], {"a": 1}, True, A + "0", A[:-1], A + "\n",
                     "../" + A):
            for cmd in ("connect", "forget"):
                before = len(self.client.sent)
                self.command(cmd, addr=addr)
                self.assertEqual(len(self.client.sent), before + 1, (cmd, addr))
        self.assertEqual((self.d.host, json.dumps(self.d.saved), self.removed), (A, saved, []))
        self.assertFalse(ctrl.closed or intr.closed)
        self.window()                                         # nor does it end pairing mode
        self.command("connect", addr=E)
        self.assertTrue(self.d.pairing)

    def test_lower_case_is_the_same_address(self):
        self.command("connect", addr=B.lower())
        self.assertEqual(self.d.connecting[0], B)

    def test_connect_ends_pairing_mode_without_paging_the_old_one(self):
        self.connect_host(A)
        self.window()
        self.adapter_sets.clear()
        self.command("connect", addr=C)
        self.assertFalse(self.d.pairing)
        self.assertIn(("Discoverable", False), self.adapter_sets)
        self.assertEqual([s.connected_to for s in self.sockets], [(C, CTRL)])
        self.assertTrue(self.incoming(A, CTRL).closed)
        self.assertEqual(self.left(), ["_connect_timeout", "_on_connected", "_on_wanted_expired"])

    def test_a_call_already_on_its_way_goes_on(self):
        self.d.send_report(hidp.REPORT_KEYBOARD, KEY)    # a key press calls A
        out = self.d.connecting[1]
        self.command("connect", addr=A)
        self.assertIs(self.d.connecting[1], out)
        self.assertTrue(self.incoming(B, CTRL).closed)
        self.answer(errno.EHOSTDOWN)                          # now it was asked for
        self.assertEqual(self.failed(), (A, "away"))

    def test_choosing_another_one_drops_the_call(self):
        self.command("connect", addr=B)
        out = self.d.connecting[1]
        self.command("connect", addr=C)
        self.assertTrue(out.closed)
        self.assertEqual(self.d.connecting[0], C)
        self.assertTrue(self.incoming(B, CTRL).closed)
        self.assertEqual(self.left(), ["_connect_timeout", "_on_connected", "_on_wanted_expired"])
        self.assertEqual(self.open_sockets(), [self.d.connecting[1]])

    def test_an_unknown_host_ends_no_call(self):
        self.device(E, Paired=True, Connected=True, Icon="phone")    # paired for its audio
        for cmd in ({}, {"addr": B}):
            self.command("connect", **cmd)
            out = self.d.connecting[1]
            for psm in (CTRL, INTR):
                self.assertTrue(self.incoming(E, psm).closed)
            self.assertIs(self.d.connecting[1], out)
            self.assertEqual(self.d.pending, {})
            self.command("disconnect")

    def test_choosing_drops_another_hosts_half(self):
        half = self.incoming(A, CTRL)
        self.command("connect", addr=B)
        self.assertTrue(half.closed)
        self.assertEqual(self.d.connecting[0], B)

    def test_its_own_half_is_kept_and_called_if_the_other_never_comes(self):
        half = self.incoming(B, CTRL)
        self.command("connect", addr=B)
        self.assertFalse(half.closed)
        self.assertIsNone(self.d.connecting)
        self.assertEqual(self.states()[B], "connecting")
        self.fire("_on_pending_timeout")
        self.assertEqual(self.d.connecting[0], B)             # not left alone
        self.assertEqual(self.states()[B], "connecting")
        self.incoming(B, CTRL)
        self.fire("_on_wanted_expired")                       # WANTED_SECONDS are over
        self.assertIsNone(self.failed())
        self.fire("_on_pending_lost", FakeGLib.IO_HUP)
        self.assertEqual(self.failed(), (B, "refused"))
        self.assert_quiet()

    def test_after_twenty_seconds_the_others_may_connect(self):
        self.command("connect", addr=B)
        self.assertEqual((daemon.WANTED_SECONDS, self.timer_ms("_on_wanted_expired")), (20, 20000))
        self.assertTrue(self.incoming(A, CTRL).closed)
        self.fire("_on_wanted_expired")
        self.assertEqual(self.d.connecting[0], B)             # (it ends by itself)
        self.answer(errno.ECONNREFUSED)
        self.assertEqual(self.failed(), (B, "refused"))       # still told
        self.command("connect", addr=B)
        self.fire("_on_wanted_expired")
        self.incoming(A, CTRL)
        self.incoming(A, INTR)
        self.assertEqual(self.d.host, A)
        self.assertIsNone(self.d.wanted)

    def test_once_it_fails_the_others_may_connect(self):
        self.command("connect", addr=B)
        self.answer(errno.EHOSTDOWN)
        self.assert_quiet()
        self.incoming(A, CTRL)
        self.incoming(A, INTR)
        self.assertEqual(self.d.host, A)
        self.assertIsNone(self.failed())                      # a PC attached

    # ------------------------------------------------------- what failed
    def test_why_it_failed(self):
        away = (errno.EHOSTDOWN, errno.EHOSTUNREACH, errno.ETIMEDOUT, errno.ENETDOWN)
        refused = (errno.ECONNREFUSED, errno.ECONNRESET, errno.EPERM, errno.ECONNABORTED, errno.EIO)
        # The PC has another key, or none (52: EBADE, as the kernel gives it).
        unpaired = (errno.EACCES, 52)
        for errnos, why in ((away, "away"), (refused, "refused"), (unpaired, "unpaired")):
            for err in errnos:
                self.command("connect", addr=B)
                self.assertIsNone(self.failed())
                self.answer(err)
                self.assertEqual(self.status()["connect_failed"], {"addr": B, "name": B, "why": why})
                self.assertEqual(self.status()["state"], "idle")
                self.command("connect", addr=B)
                self.answer()
                self.answer(err)                              # the second channel
                self.assertEqual(self.failed(), (B, why), err)
                self.assert_quiet()

    def test_a_connect_that_fails_at_once(self):
        def socket_without_route():
            s = self.new_socket()
            s.connect_result = errno.EHOSTUNREACH
            return s

        self.d.l2cap_socket = socket_without_route
        self.command("connect", addr=B)
        self.assertEqual(self.failed(), (B, "away"))
        self.assert_quiet()

    def test_no_answer_at_all(self):
        self.command("connect", addr=B)
        self.fire("_connect_timeout")
        self.assertEqual(self.failed(), (B, "away"))
        self.command("connect", addr=B)
        self.answer()                                         # it took the control channel
        self.fire("_connect_timeout")
        self.assertEqual(self.failed(), (B, "refused"))
        self.assert_quiet()

    def test_no_longer_paired(self):
        self.connect_host(A)
        self.props[(B, "Paired")] = False
        for _ in range(2):                                    # each time it is told anew
            before = len(self.client.sent)
            self.command("connect", addr=B)
            told = [st["connect_failed"] for st in self.statuses(self.client)[before:]]
            self.assertEqual(told, [None, {"addr": B, "name": B, "why": "unpaired"}])
        # It was the user's choice: what is typed no longer goes to A.
        self.assertIsNone(self.d.host)
        self.assertEqual(self.sockets, [])
        self.assertEqual(self.states(), {A: None, B: None, C: None})     # still listed
        self.assert_quiet()

    def test_plain_connect_is_told_too(self):
        self.command("connect")
        self.assertEqual(self.d.connecting[0], A)
        self.incoming(B, CTRL)                                # but keeps nobody out (as before)
        self.assertEqual(list(self.d.pending), [CTRL])
        self.incoming(B, INTR)
        self.assertEqual(self.d.host, B)
        self.assertIsNone(self.d.wanted)
        self.command("disconnect")
        self.command("connect")
        self.answer(errno.EHOSTDOWN)
        self.assertEqual(self.failed(), (B, "away"))
        self.props[(B, "Paired")] = False
        for _ in range(2):
            before = len(self.client.sent)
            self.command("connect")
            self.assertEqual([st["connect_failed"] and st["connect_failed"]["why"]
                              for st in self.statuses(self.client)[before:]], [None, "unpaired"])
        self.assert_quiet()

    def test_only_what_the_user_asked_for_is_told(self):
        self.d.send_report(hidp.REPORT_KEYBOARD, KEY)    # a key press
        self.answer(errno.EHOSTDOWN)
        self.assertIsNone(self.failed())
        self.d._reconnect_when_ready()                        # Bluetooth got ready
        self.d.last_reconnect = -1000.0
        self.d.reconnect()
        self.fire("_connect_timeout")
        self.assertIsNone(self.failed())
        self.window()
        self.command("pair", on=False)
        self.answer(errno.ECONNREFUSED)
        self.assertIsNone(self.failed())
        self.assert_quiet()

    def test_what_clears_it(self):
        def fail():
            self.command("connect", addr=B)
            self.answer(errno.EHOSTDOWN)
            self.assertEqual(self.failed(), (B, "away"))

        fail()
        self.d.last_reconnect = -1000.0
        self.d.send_report(hidp.REPORT_KEYBOARD, KEY)    # a new attempt, also by a key
        self.assertIsNone(self.failed())
        self.answer(errno.EHOSTDOWN)
        fail()
        self.command("forget", addr=C)                        # another one
        self.assertEqual(self.failed(), (B, "away"))
        self.command("forget", addr=B)
        self.assertIsNone(self.failed())

    # ------------------------------------------------ what ends the choice
    def test_disconnect_ends_the_choice(self):
        self.command("connect", addr=B)
        self.command("disconnect")
        self.assert_quiet()
        self.incoming(A, CTRL)
        self.incoming(A, INTR)
        self.assertEqual(self.d.host, A)

    def test_forget_with_an_address(self):
        ctrl, intr = self.connect_host(A)
        self.command("forget", addr=B)
        self.assertEqual((self.d.host, self.saved()["hosts"]), (A, [C, A]))
        self.assertEqual(self.removed, [B])
        self.assertFalse(ctrl.closed)
        self.assertNotIn(B, self.d.names)
        self.assertEqual(set(self.states()), {A, C})
        self.command("forget", addr=A)                        # the connected one
        self.assertEqual(ctrl.sent, [hidp.VIRTUAL_CABLE_UNPLUG_MSG])
        self.assertIsNone(self.d.host)
        self.assertEqual(self.saved()["last_host"], C)

    def test_forgetting_the_chosen_one(self):
        self.command("connect", addr=B)
        self.command("forget", addr=C)
        self.assertEqual(self.d.connecting[0], B)             # (another one: it goes on)
        self.command("forget", addr=B)
        self.assert_quiet()
        self.assertIsNone(self.failed())
        self.assertEqual(self.d.saved["last_host"], A)
        # The same while it is half connected.
        self.command("connect", addr=A)
        self.incoming(A, CTRL)
        self.command("forget", addr=A)
        self.assert_quiet()

    def test_bluetooth_not_ready(self):
        self.d.bluez_lost()
        before = len(self.client.sent)
        self.command("connect", addr=B)
        self.assertEqual(len(self.client.sent), before + 1)
        self.assertEqual(self.saved()["last_host"], B)        # paged once it is
        self.assertIsNone(self.failed())
        self.assert_quiet()
        self.d.adapter_path = "/org/bluez/hci0"
        self.d.ready = True
        self.d._reconnect_when_ready()
        self.assertEqual(self.d.connecting[0], B)

    def test_bluetooth_going_away_ends_the_choice(self):
        for away in (self.d.bluez_lost,
                     lambda: self.d._on_interfaces_removed("/org/bluez/hci0", ["org.bluez.Adapter1"]),
                     lambda: self.d._on_interfaces_added("/org/bluez/hci0", {"org.bluez.Adapter1": {}})):
            self.d.adapter_path = "/org/bluez/hci0"
            self.d.ready = self.d.adapter_ready = True
            self.command("connect", addr=B)
            away()
            self.assertIsNone(self.d.wanted)
            self.assertEqual(self.glib.find("_on_wanted_expired"), [])
            if self.d.connecting:                             # (our own socket: it ends by itself)
                self.answer(errno.ENETDOWN)
            self.assertIsNone(self.failed())
            self.assertEqual(self.left(), [])

    def test_a_stuck_controller_ends_the_choice(self):
        self.command("connect", addr=B)
        self.d.probe_misses = daemon.PROBE_STRIKES - 1
        self.d.probe_missed("a test")
        self.assertTrue(self.d.stuck)
        self.assert_quiet()
        self.assertIsNone(self.failed())
        # Chosen while it is stuck: the controller is asked, and if it
        # answers the page follows as for any choice.
        asked = []
        self.d.probe_controller = lambda why, confirm=False: asked.append(why)
        self.command("connect", addr=C)
        self.assertEqual(asked, ["a reconnect was asked for"])
        self.assertIsNone(self.d.connecting)
        self.d.last_reconnect = daemon.time.monotonic()
        self.d.probe_answered({"status": 0})
        self.assertEqual(self.d.connecting[0], C)
        self.assertTrue(self.incoming(A, CTRL).closed)
        self.answer(errno.EHOSTDOWN)
        self.assertEqual(self.failed(), (C, "away"))
        # It never answers: the choice ends after WANTED_SECONDS.
        self.d.stuck = True
        self.command("connect", addr=C)
        self.fire("_on_wanted_expired")
        self.assert_quiet()

    def test_stopping(self):
        self.command("connect", addr=B)
        self.stop()
        self.assert_quiet()

    def test_pairing_mode_ends_the_choice(self):
        self.command("connect", addr=B)
        self.window()
        self.assertIsNone(self.d.wanted)
        self.assertEqual(self.left(), ["_pairing_expired"])
        self.assertTrue(self.incoming(B, CTRL).closed)        # let go of for pairing
        self.assertFalse(self.incoming(A, CTRL).closed)       # (another one may, as before)

    def test_the_state_file_stays_readable_by_0_3_0(self):
        self.command("connect", addr=B)
        saved = self.saved()
        self.assertEqual(set(saved) - {"pcs"}, {"hosts", "last_host"})
        self.assertTrue(all(isinstance(h, str) for h in saved["hosts"]))


class NewDeviceTest(DevicesHarness):
    """Pairing mode: the device that pairs, until its keyboard is open."""

    def setUp(self):
        super().setUp()
        # A is the phone in use when the user pairs B, a new PC.
        self.connect_host(A)
        self.device(A, Icon="phone", Connected=True)
        self.device(B, Alias="DESKTOP-PC", Icon="computer")

    # --------------------------------------------------- remembered at once
    def test_it_is_remembered_as_soon_as_it_pairs(self):
        self.window("linux")
        self.assertIsNone(self.info())
        self.pair(B)
        self.assertEqual(self.info(), ("paired", B))
        self.assertEqual(self.status()["state"], "pairing")
        self.assertEqual(self.saved()["hosts"], [A, B])
        self.assertEqual(self.saved()["last_host"], B)
        self.assertEqual(self.saved()["pcs"], {B: {"system": "linux"}})
        self.assertTrue(self.props[(B, "Trusted")])
        self.assertEqual([d["addr"] for d in self.status()["devices"]], [B, A])
        self.assertEqual((daemon.OPEN_WAIT, self.timer_ms("_on_open_due")), (4, 4000))
        statuses, timer = len(self.client.sent), self.glib.one("_on_open_due")
        self.changed(B, Paired=True, ServicesResolved=True)   # seconds later: the same news
        self.assertEqual(len(self.client.sent), statuses)
        self.assertEqual(self.glib.one("_on_open_due"), timer)

    def test_paired_alone_is_enough(self):                    # (a BlueZ without "Bonded")
        self.window()
        self.changed(B, Connected=True)
        self.assertIsNone(self.info())
        self.changed(B, Paired=True)
        self.assertEqual(self.info(), ("paired", B))

    def test_the_agent_may_be_asked(self):                    # (e.g. for an old PC's PIN)
        self.window("linux")
        self.assertEqual(self.agent_obj.RequestPinCode(self.path(B)), "0000")
        self.assertIsNone(self.info())
        self.pair(B)
        self.assertEqual((self.info(), self.d.pc_system(B)), (("paired", B), "linux"))

    def test_a_device_that_comes_already_paired(self):
        self.window()
        props = {"Address": B, "Alias": "DESKTOP-PC", "Paired": True, "Bonded": True,
                 "Connected": True}
        self.device(B, **props)
        self.d._on_interfaces_added(self.path(B), {"org.bluez.Device1": props})
        self.assertEqual(self.info(), ("paired", B))
        self.assertEqual(self.saved()["last_host"], B)

    def test_a_phone_or_a_device_of_no_kind(self):
        # (A Linux PC in a virtual machine has no class, so no icon.)
        for icon in ("phone", None, "computer"):
            self.setUp()
            self.device(B, Icon=icon)
            self.window()
            self.pair(B)
            self.assertEqual((self.info(), self.saved()["last_host"]), (("paired", B), B), icon)
            self.fire("_on_open_due")
            self.assertEqual(self.d.connecting[0], B, icon)

    def test_paired_just_before_pairing_mode(self):
        # Its late "Paired" is no news: it paired for something else.
        self.device(E, Icon="phone", Paired=True, Connected=True)
        self.window()
        self.changed(E, Paired=True, ServicesResolved=True)
        self.changed(E, Connected=True)
        self.assertEqual((self.info(), self.d.known_hosts(), self.left()),
                         (None, [A], ["_pairing_expired"]))
        # BlueZ did not say who was paired: only what it tells as news counts.
        self.command("pair", on=False)
        self.answer(errno.EHOSTDOWN)
        self.d.bluez_devices = lambda: {}
        self.window()
        self.changed(E, Connected=True)
        self.assertEqual((self.info(), self.d.known_hosts()), (None, [A]))
        # Removed and paired in pairing mode, it is the new one.
        self.device(E, Paired=False, Connected=False)
        self.d._on_interfaces_removed(self.path(E), ["org.bluez.Device1"])
        self.pair(E)
        self.assertEqual(self.info(), ("paired", E))

    def test_paired_again_over_its_old_pairing(self):
        # BlueZ tells no change then (it was and stays paired).
        self.known(B)
        self.window("linux")
        self.agent_obj.RequestAuthorization(self.path(B))
        self.assertEqual(self.info(), ("paired", B))
        self.assertEqual(self.d.pc_system(B), "linux")
        # The same in the middle of our attempts: it starts over.
        self.fire("_on_open_due")
        self.answer(errno.ECONNREFUSED)
        self.fire("_on_open_due")
        out = self.d.connecting[1]
        self.agent_obj.RequestAuthorization(self.path(B))
        self.assertTrue(out.closed)
        self.assertEqual((self.info(), self.d.open_fails), (("paired", B), 0))
        self.assertEqual(self.left(), ["_on_open_due", "_pairing_expired"])

    def test_the_name_of_the_new_device(self):
        self.d.device_alias = lambda addr: self.props.get((addr, "Alias")) or addr
        self.window()
        self.pair(B)
        self.assertEqual(self.status()["pair_info"],
                         {"stage": "paired", "addr": B, "name": "DESKTOP-PC"})
        self.changed(B, Alias="LAPTOP")
        self.assertEqual(self.status()["pair_info"]["name"], "LAPTOP")

    def test_headphones_are_not_the_new_device(self):
        # The system pairs them itself, e.g. from its settings (the agent may be asked).
        for asked in (False, True):
            for icon in ("audio-headphones", "audio-headset", "audio-card", "input-mouse", "printer"):
                self.setUp()
                self.known(C)
                self.window()
                self.device(E, Icon=icon)
                self.pair(E, asked)
                self.changed(E, Paired=True, Connected=True)
                self.assertEqual((self.info(), self.d.known_hosts(), self.left()),
                                 (None, [A, C], ["_pairing_expired"]))
                self.assertNotIn((E, "Trusted"), self.props)
                self.assertFalse(self.incoming(C, CTRL).closed)   # and they keep nobody out
                self.pair(B)
                self.assertEqual(self.info(), ("paired", B))      # nor hide the new one
                self.agent_obj.RequestAuthorization(self.path(E))     # paired again over it
                self.assertEqual((self.info(), self.d.known_hosts()), (("paired", B), [A, C, B]))

    def test_a_tv_opens_the_channels_itself(self):            # (it looks like a loudspeaker)
        self.window("linux")
        self.device(E, Icon="audio-card")
        self.pair(E)
        self.incoming(E, CTRL)
        self.incoming(E, INTR)
        self.assertEqual((self.d.host, self.d.pc_system(E)), (E, "linux"))
        self.window()                                         # removed on both sides, added again
        self.assertTrue(self.incoming(E, CTRL).closed)
        self.changed(E, Paired=False)
        self.pair(E)
        self.incoming(E, CTRL)
        self.incoming(E, INTR)
        self.assertEqual(self.d.host, E)

    def test_only_in_pairing_mode(self):
        self.changed(B, Connected=True, Paired=True, Bonded=True)
        self.window()
        self.command("pair", on=False)
        self.answer()
        self.answer()                                         # A is back
        self.changed(B, Connected=True, Paired=True, Bonded=True)
        self.assertEqual((self.info(), self.d.known_hosts(), self.left()), (None, [A], []))

    def test_objects_that_are_no_device_of_ours(self):
        self.window()
        self.d.pair_addrs = {B}
        self.device(B, Paired=True, Connected=True)
        for path in ("/org/bluez/hci1/dev_BB_BB_BB_BB_BB_BB", "/org/bluez/hci0",
                     self.path(B) + "/sep1", self.path(B) + "/fd0", "/org/bluez/hci0/dev_", None):
            self.d._on_device_changed(daemon.DEVICE_IFACE, {"Paired": True}, [], path=path)
        self.d._on_device_changed("org.bluez.Battery1", {"Paired": True}, [], path=self.path(B))
        self.assertIsNone(self.info())

    def test_the_passkey_goes_once_it_paired(self):
        self.window()
        self.agent_obj.RequestConfirmation(self.path(B), 123456)
        self.assertEqual(self.status()["passkey"], "123456")
        self.changed(B, Paired=True, Bonded=True)
        self.assertIsNone(self.status()["passkey"])

    # ---------------------------------------------------- opening channels
    def test_the_pc_opens_its_channels_itself(self):
        self.window("linux")
        self.pair(B)
        self.incoming(B, CTRL)
        self.incoming(B, INTR)
        self.assertEqual((self.d.host, self.status()["state"]), (B, "connected"))
        self.assertIsNone(self.info())
        self.assertFalse(self.d.pairing)
        self.assertEqual(self.d.pc_system(B), "linux")
        self.assertEqual(self.left(), [])
        self.changed(B, Paired=True)                          # seconds later
        self.assertEqual((self.info(), self.left()), (None, []))

    def test_channels_before_bluez_tells_the_pairing(self):
        self.window("linux")
        self.agent_obj.RequestAuthorization(self.path(B))
        ctrl = self.incoming(B, CTRL)
        self.device(B, Paired=True, Connected=True)
        self.changed(B, Bonded=True)
        self.assertFalse(ctrl.closed)
        self.assertEqual(self.info(), ("paired", B))
        self.fire("_on_open_due")                             # it is connecting: no call
        self.assertIsNone(self.d.connecting)
        self.incoming(B, INTR)
        self.assertEqual((self.d.host, self.d.pc_system(B)), (B, "linux"))
        self.assertEqual(self.left(), [])

    def test_airkeysd_calls_them_if_the_pc_does_not(self):
        self.window()
        self.pair(B)
        self.fire("_on_open_due")
        self.assertEqual(self.info(), ("opening", B))
        self.assertEqual(self.d.connecting[1].connected_to, (B, CTRL))
        self.assertEqual(self.states(), {B: "connecting", A: None})
        self.assertEqual(self.status()["state"], "pairing")
        self.answer()
        self.assertEqual(self.d.connecting[2].connected_to, (B, INTR))
        self.answer()
        self.assertEqual((self.d.host, self.status()["state"]), (B, "connected"))
        self.assertFalse(self.d.pairing)
        self.assertIsNone(self.info())
        self.assertEqual(self.left(), [])

    def test_it_keeps_trying_and_says_so(self):
        self.window()
        self.pair(B)
        stages = []
        for err in (errno.ECONNREFUSED, errno.EHOSTDOWN, errno.ECONNREFUSED, None):
            self.fire("_on_open_due")
            stages.append(self.info())
            if err:
                self.answer(err)
            else:
                self.fire("_connect_timeout")
            stages.append(self.info())
            self.assertEqual((daemon.OPEN_RETRY, self.timer_ms("_on_open_due")), (6, 6000))
            self.assertIsNone(self.d.connecting)
        self.assertEqual([stage for stage, _ in stages],
                         ["opening", "opening", "opening"] + ["no_keyboard"] * 5)
        self.assertIsNone(self.failed())                      # (only for "connect")
        self.assertEqual(len([line for line in self.logs if "did not open" in line]), 1)
        self.fire("_on_open_due")
        self.answer()
        self.answer()
        self.assertEqual(self.d.host, B)
        self.assertEqual(self.left(), [])

    def test_its_own_channel_wins_over_our_call(self):
        self.window()
        self.pair(B)
        self.fire("_on_open_due")
        self.answer()
        ours = self.d.connecting[1:3]
        ctrl = self.incoming(B, CTRL)
        self.assertTrue(all(s.closed for s in ours))
        self.assertEqual(self.left(), ["_on_pending_lost", "_on_pending_timeout", "_pairing_expired"])
        intr = self.incoming(B, INTR)
        self.assertEqual((self.d.host, self.d.ctrl, self.d.intr), (B, ctrl, intr))

    def test_only_one_channel_counts_as_a_failure_and_goes_on(self):
        self.window()
        self.pair(B)
        self.fire("_on_open_due")
        for expected, source in (("opening", "_on_pending_timeout"), ("no_keyboard", "_on_pending_lost")):
            self.incoming(B, CTRL)
            self.assertIsNone(self.d.connecting)
            self.fire(source, FakeGLib.IO_HUP)
            self.assertEqual(self.info(), (expected, B))
            self.assertEqual(self.left(), ["_on_open_due", "_pairing_expired"])
        self.fire("_on_open_due")
        self.assertEqual(self.d.connecting[0], B)

    def test_a_timer_while_it_is_half_connected(self):
        self.window()
        self.pair(B)
        self.incoming(B, CTRL)
        self.fire("_on_open_due")                             # armed before: nothing to do
        self.assertIsNone(self.d.connecting)
        self.fire("_on_pending_timeout")
        self.glib.one("_on_open_due")                         # but then it goes on

    def test_bluez_not_answering_is_asked_again(self):
        self.window()
        self.pair(B)
        del self.props[(B, "Paired")]
        self.fire("_on_open_due")
        self.assertEqual((self.info(), self.d.connecting), (("paired", B), None))
        self.props[(B, "Paired")] = True
        self.d.ready = False                                  # our profile was released
        self.fire("_on_open_due")
        self.assertIsNone(self.d.connecting)
        self.d.ready = True
        self.fire("_on_open_due")
        self.assertEqual(self.d.connecting[0], B)

    def test_keys_go_nowhere_meanwhile(self):
        self.window()
        self.pair(B)
        sockets = len(self.sockets)
        self.command("connect")                               # (as before: not while pairing)
        self.d.send_report(hidp.REPORT_KEYBOARD, bytes([0, 0, 4, 0, 0, 0, 0, 0]))
        self.assertEqual(len(self.sockets), sockets)
        self.assertEqual(self.sockets, [])
        self.assertFalse(any(self.d.control.current[hidp.REPORT_KEYBOARD]))

    # ------------------------------------- the one let go of, and the others
    def test_the_one_let_go_of_stays_out(self):
        self.window()
        for psm in (CTRL, INTR, CTRL):
            self.assertTrue(self.incoming(A, psm).closed)
        self.assertTrue(self.d.pairing)
        self.pair(B)
        self.assertTrue(self.incoming(A, CTRL).closed)
        self.assertEqual(self.info(), ("paired", B))

    def test_one_being_called_or_half_connected_is_let_go_of_too(self):
        self.d.detach()
        self.d.reconnect(force=True)
        self.window()
        self.assertTrue(self.incoming(A, CTRL).closed)
        self.command("pair", on=False)
        self.answer(errno.EHOSTDOWN)
        half = self.incoming(A, CTRL)
        self.window()
        self.assertTrue(half.closed)
        self.assertTrue(self.incoming(A, CTRL).closed)
        self.assertEqual(self.d.pending, {})

    def test_it_may_pair_again(self):
        self.window("linux")
        self.changed(A, Paired=False)                         # removed on both sides
        self.assertTrue(self.incoming(A, CTRL).closed)
        self.pair(A)
        self.assertEqual(self.info(), ("paired", A))
        self.incoming(A, CTRL)
        self.incoming(A, INTR)
        self.assertEqual((self.d.host, self.d.pc_system(A)), (A, "linux"))

    def test_another_remembered_one_only_while_no_new_one_is_in_progress(self):
        self.known(C)
        self.window()
        half = self.incoming(C, CTRL)
        self.assertFalse(half.closed)
        self.agent_obj.RequestAuthorization(self.path(B))     # B is pairing right now
        self.assertTrue(self.incoming(C, INTR).closed)
        self.device(B, Paired=True, Connected=True)
        self.changed(B, Bonded=True)
        self.assertTrue(half.closed)                          # its half ends too
        for psm in (CTRL, INTR):
            self.assertTrue(self.incoming(C, psm).closed)
        self.assertEqual(self.d.pending, {})
        self.assertEqual(self.info(), ("paired", B))
        self.device(B, Connected=False)
        self.command("pair", on=False)
        self.window()                                         # nothing in progress: as before
        self.incoming(C, CTRL)
        self.incoming(C, INTR)
        self.assertEqual(self.d.host, C)

    def test_an_unknown_one_cannot_take_its_place(self):
        self.window()
        self.pair(B)
        self.device(E, Paired=True, Connected=True, Icon="phone")    # e.g. paired for its audio
        self.assertTrue(self.incoming(E, CTRL).closed)
        self.assertTrue(self.incoming(C, CTRL).closed)        # nobody BlueZ knows
        self.changed(E, Connected=True)
        self.assertEqual(self.info(), ("paired", B))
        self.command("pair", on=False)
        self.assertEqual(self.d.connecting[0], B)

    def test_the_last_one_to_pair_wins(self):
        self.window("linux")
        self.pair(B)
        half = self.incoming(B, CTRL)
        self.pair(C)
        self.assertTrue(half.closed)
        self.assertEqual(self.info(), ("paired", C))
        self.assertEqual(self.saved()["hosts"], [A, B, C])    # both stay in the list
        self.assertTrue(self.incoming(B, CTRL).closed)
        self.changed(B, Paired=True)                          # BlueZ's late news of B
        self.assertEqual(self.info(), ("paired", C))
        self.fire("_on_open_due")
        self.assertEqual(self.d.connecting[0], C)
        out = self.d.connecting[1]
        self.changed(B, Paired=False)
        self.pair(B)                                          # added again: now B is the last
        self.assertTrue(out.closed)
        self.assertEqual(self.info(), ("paired", B))
        self.incoming(B, CTRL)
        self.incoming(B, INTR)
        self.assertEqual(self.d.host, B)
        self.assertEqual(self.left(), [])

    # ------------------------------------------------- pairing mode ends
    def test_leaving_calls_the_new_one_and_never_the_old_one(self):
        for leave in (lambda: self.command("pair", on=False), lambda: self.fire("_pairing_expired")):
            self.setUp()
            self.window()
            self.pair(B)
            self.fire("_on_open_due")                         # in the middle of a call
            out = self.d.connecting[1]
            leave()
            self.assertTrue(out.closed)
            self.assertFalse(self.d.pairing)
            self.assertIsNone(self.info())
            self.assertEqual([s.connected_to[0] for s in self.sockets], [B, B])
            self.assertEqual(self.left(), ["_connect_timeout", "_on_connected", "_on_wanted_expired"])
            self.assertTrue(self.incoming(A, CTRL).closed)    # the phone comes back: not now
            self.answer()
            self.assertTrue(self.incoming(A, INTR).closed)
            self.answer()
            self.assertEqual(self.d.host, B)
            self.assertEqual(self.left(), [])

    def test_leaving_with_the_new_one_half_connected(self):
        self.window()
        self.pair(B)
        half = self.incoming(B, CTRL)
        self.command("pair", on=False)
        self.assertFalse(half.closed)
        self.assertTrue(self.incoming(A, CTRL).closed)
        self.incoming(B, INTR)
        self.assertEqual(self.d.host, B)
        self.assertEqual(self.left(), [])

    def test_the_new_one_does_not_answer_after_leaving(self):
        self.window()
        self.pair(B)
        self.command("pair", on=False)
        self.answer(errno.ECONNREFUSED)
        self.assertIsNone(self.failed())                      # the user did not ask to connect
        self.assert_quiet()
        self.assertEqual(self.d.saved["last_host"], B)        # keys page it, not the old one
        self.d.last_reconnect = -1000.0
        self.d.send_report(hidp.REPORT_KEYBOARD, KEY)
        self.assertEqual(self.d.connecting[0], B)
        self.incoming(A, CTRL)                                # now the phone may
        self.incoming(A, INTR)
        self.assertEqual(self.d.host, A)

    def test_leaving_without_a_new_one(self):
        self.window()
        self.command("pair", on=False)
        self.assertEqual(self.d.connecting[0], A)
        self.incoming(A, CTRL)
        self.incoming(A, INTR)
        self.assertEqual(self.d.host, A)
        self.assertEqual(self.left(), [])

    def test_an_unknown_half_ends_with_pairing_mode(self):
        self.window()
        half = self.incoming(E, CTRL)
        self.assertFalse(half.closed)
        self.command("pair", on=False)
        self.assertTrue(half.closed)                          # its other one would be refused
        self.assertEqual(self.d.connecting[0], A)             # and it holds nobody up

    def test_nothing_goes_on_after_pairing_mode(self):
        def stuck():
            self.d.probe_misses = daemon.PROBE_STRIKES - 1
            self.d.probe_missed("a test")

        ends = {"bluetoothd gone": lambda: self.d.bluez_lost(), "stuck": stuck, "stopping": self.stop,
                "adapter removed": lambda: self.d._on_interfaces_removed(
                    "/org/bluez/hci0", ["org.bluez.Adapter1"]),
                "adapter reset": lambda: self.d._on_interfaces_added(
                    "/org/bluez/hci0", {"org.bluez.Adapter1": {}})}
        steps = {"paired": lambda: None,
                 "calling": lambda: self.fire("_on_open_due"),
                 "one channel open": lambda: (self.fire("_on_open_due"), self.answer()),
                 "call failed": lambda: (self.fire("_on_open_due"), self.answer(errno.ECONNREFUSED)),
                 "monitor": lambda: self.d.set_pair_info("retry", B)}
        for adopted in (False, True):
            for step in steps:
                for end in ends:
                    with self.subTest(adopted=adopted, step=step, end=end):
                        self.setUp()
                        if adopted:
                            self.device(B, Paired=True, Connected=True)
                        self.window()
                        if not adopted:
                            self.pair(B)
                        self.assertEqual(self.guess() if adopted else self.info(), ("paired", B))
                        self.assertEqual(self.d.pair_adopted, adopted)
                        steps[step]()
                        ends[end]()
                        self.assertFalse(self.d.pairing)
                        self.assert_quiet()
                        self.assertEqual((self.d.pair_addrs, self.d.pair_dropped,
                                          self.d.paired_known), (set(), set(), set()))

    def test_asked_for_again_while_it_is_on(self):
        self.window()
        self.pair(B)
        self.fire("_on_open_due")
        out = self.d.connecting[1]
        self.device(B, Connected=False)
        self.window("linux")
        self.assertTrue(out.closed)
        self.assertIsNone(self.info())
        self.assertEqual(self.left(), ["_pairing_expired"])
        self.assertTrue(self.incoming(A, CTRL).closed)        # still the one let go of
        self.incoming(B, CTRL)                                # (it cannot pair again: it is paired)
        self.incoming(B, INTR)
        self.assertEqual((self.d.host, self.d.pc_system(B)), (B, "linux"))

    def test_pairing_again_after_it_failed(self):
        # Its keyboard did not open; the user leaves and tries again, while
        # airkeysd calls it: it is the new one, not the one let go of.
        self.window()
        self.pair(B)
        self.command("pair", on=False)
        self.assertEqual(self.d.connecting[0], B)
        self.window("linux")
        self.assertEqual(self.guess(), ("paired", B))         # it is connected: called again
        self.device(B, Connected=False)
        self.window("linux")
        self.assertIsNone(self.info())
        self.changed(B, Connected=True)                       # its Bluetooth was restarted
        self.assertEqual(self.guess(), ("paired", B))
        self.incoming(B, CTRL)
        self.incoming(B, INTR)
        self.assertEqual((self.d.host, self.d.pc_system(B)), (B, "linux"))
        # From now on it is one like any other.
        self.window()
        self.assertIsNone(self.info())
        self.assertTrue(self.incoming(B, CTRL).closed)

    def test_disconnect_in_pairing_mode(self):
        self.window()
        self.pair(B)
        self.fire("_on_open_due")
        out = self.d.connecting[1]
        self.command("disconnect")
        self.assertTrue(out.closed)
        self.assertEqual(self.left(), ["_on_open_due", "_pairing_expired"])   # it goes on

    # ------------------------------------------------- its pairing goes away
    def test_its_pairing_is_removed(self):
        for gone in (lambda: self.changed(B, Paired=False),
                     lambda: self.d._on_interfaces_removed(self.path(B), ["org.bluez.Device1"]),
                     lambda: (self.device(B, Paired=False), self.fire("_on_open_due"))):
            self.setUp()
            self.window()
            self.pair(B)
            gone()
            self.assertIsNone(self.info())
            self.assertEqual(self.left(), ["_pairing_expired"])
            self.assertIn(B, self.states())                   # it stays in the list
            self.assertFalse(self.d.pair_addrs)
            self.props[(B, "Paired")] = False
            self.assertFalse(self.d.is_known_host(B))
            self.pair(B)                                      # added again
            self.assertEqual(self.info(), ("paired", B))
            self.props[(B, "Paired")] = False
            self.command("connect", addr=B)
            self.assertEqual(self.failed(), (B, "unpaired"))

    def test_another_ones_pairing_is_removed(self):
        self.window()
        self.pair(B)
        self.changed(C, Paired=False)
        self.d._on_interfaces_removed(self.path(C), ["org.bluez.Device1"])
        self.assertEqual(self.info(), ("paired", B))

    def test_forgetting_the_new_one(self):
        for step in (lambda: None, lambda: self.fire("_on_open_due"), lambda: self.incoming(B, CTRL)):
            self.setUp()
            self.window()
            self.pair(B)
            step()
            self.command("forget", addr=B)
            self.assertEqual((self.info(), self.removed), (None, [B]))
            self.assertEqual(self.left(), ["_pairing_expired"])
            self.assertEqual(self.open_sockets(), [])
            self.assertEqual(self.saved()["hosts"], [A])
            self.command("pair", on=False)
            self.assertEqual(self.d.connecting[0], A)

    def test_forgetting_another_one(self):
        self.window()
        self.pair(B)
        self.fire("_on_open_due")
        self.command("forget", addr=A)
        self.assertEqual(self.d.connecting[0], B)
        self.assertEqual(self.info(), ("opening", B))

    def test_unplugged_by_the_new_one(self):
        self.window()
        self.pair(B)
        ctrl = self.incoming(B, CTRL)
        self.incoming(B, INTR)
        ctrl.inbox.append(bytes([0x15]))
        self.glib.fire(self.d.watches["ctrl"], FakeGLib.IO_IN)
        self.assertEqual((self.d.host, self.d.known_hosts(), self.removed), (None, [A], [B]))
        self.assert_quiet()

    # -------------------------------------------- why a pairing fails (monitor)
    def test_stages_from_the_pairing_monitor(self):
        self.assertFalse(self.d.set_pair_info("stale_pc", B))     # not in pairing mode
        self.device(B, Paired=True)                               # (its old pairing)
        self.window()
        self.assertFalse(self.d.set_pair_info("nonsense", B))
        self.assertIsNone(self.info())
        self.assertTrue(self.d.set_pair_info("stale_pc", B))
        self.assertEqual(self.info(), ("stale_pc", B))
        self.assertEqual(self.left(), ["_pairing_expired"])       # nothing to call
        self.assertTrue(self.d.set_pair_info("retry", B))
        self.d._on_interfaces_removed(self.path(B), ["org.bluez.Device1"])   # what it removed
        self.assertEqual(self.info(), ("retry", B))
        self.pair(B)
        self.assertEqual(self.info(), ("paired", B))
        self.incoming(B, CTRL)
        self.incoming(B, INTR)
        self.assertEqual(self.d.host, B)

    def test_a_stage_of_the_monitor_ends_our_calls(self):
        self.window()
        self.pair(B)
        self.fire("_on_open_due")
        out = self.d.connecting[1]
        self.assertTrue(self.d.set_pair_info("retry", B))
        self.assertTrue(out.closed)
        self.assertEqual(self.left(), ["_pairing_expired"])

    def test_a_stage_of_another_one_does_not_hide_the_new_one(self):
        self.window()
        self.pair(B)
        self.assertFalse(self.d.set_pair_info("stale_pc", C))
        self.assertEqual(self.info(), ("paired", B))
        self.glib.one("_on_open_due")

    def test_the_others_with_a_stage_of_the_monitor(self):
        self.known(C)
        self.window()
        self.d.set_pair_info("stale_pc", B)
        self.assertTrue(self.incoming(C, CTRL).closed)        # remembered: not now
        self.assertFalse(self.incoming(B, CTRL).closed)
        self.incoming(E, CTRL)                                # a new one that works after all
        self.incoming(E, INTR)
        self.assertEqual(self.d.host, E)


class PairMonitorTest(DevicesHarness):
    """The controller's events in pairing mode (hidp.PairWatch), and what
    airkeysd makes of them. B is the PC being paired, A the phone in use."""

    def setUp(self):
        super().setUp()
        self.hci = []
        self.d.hci_socket = self.hci_socket
        self.d._remove_device = self.remove_device
        self.d.device_alias = lambda addr: self.props.get((addr, "Alias")) or addr
        self.connect_host(A)
        self.device(A, Icon="phone")
        self.device(B, Alias="DESKTOP-PC", Icon="computer")
        self.device(E, Alias="Headphones", Icon="audio-headphones")

    def hci_socket(self, dev):
        self.assertEqual(dev, 0)
        self.hci.append(FakeSocket("hci"))
        return self.hci[-1]

    def remove_device(self, addr):
        """BlueZ forgets it, and says so later (removal_told)."""
        self.removed.append(addr)
        for key in [key for key in self.props if key[0] == addr]:
            del self.props[key]

    def removal_told(self, addr):
        self.d._on_interfaces_removed(self.path(addr), ["org.bluez.Device1"])

    def events(self, *packets):
        self.hci[-1].inbox += packets
        self.assertTrue(self.glib.fire(self.glib.one("_on_pair_event"), FakeGLib.IO_IN))

    def wait(self, seconds):
        self.now += seconds
        self.fire("_on_pair_due")

    def tries(self, addr, status=5, handle=42):
        """What the controller tells of a new pairing that addr starts (with
        this status: bluetoothd refuses it)."""
        return (up(addr, handle), io_response(addr), io_request(addr)) \
            + ((refused(addr), paired(addr, status)) if status else (paired(addr),))

    def new_pairing(self, addr):
        """addr pairs as a new device: the kernel accepts it by itself, so the
        agent is never asked."""
        self.events(*self.tries(addr, 0), encrypted())
        self.device(addr, Icon="computer", Alias="DESKTOP-PC")
        self.pair(addr)

    def sources(self):
        return self.glib.find("_on_pair_event") + self.glib.find("_on_pair_due")

    # ------------------------------------------------------- the socket
    def test_only_in_pairing_mode(self):
        self.assertEqual(self.hci, [])
        self.window()
        self.assertEqual(self.hci[0].options, [(hidp.SOL_HCI, hidp.HCI_FILTER,
                                                hidp.hci_event_filter(hidp.PAIR_EVENTS))])
        self.assertFalse(self.hci[0].blocking)
        self.new_pairing(B)
        self.assertEqual((self.info(), self.removed), (("paired", B), []))
        self.window()                                       # asked for again: a new one
        self.assertEqual([s.closed for s in self.hci], [True, False])
        self.events(up(C), no_key(C))
        self.assertEqual(len(self.glib.find("_on_pair_due")), 1)
        self.command("pair", on=False)
        self.assertTrue(self.hci[1].closed)
        self.assertIsNone(self.d.pair_watch)
        self.assertEqual(self.sources(), [])
        self.assertEqual([s.sent for s in self.hci], [[], []])      # it only reads

    def test_no_raw_socket(self):
        self.d.hci_socket = self.no_hci_socket
        self.window()
        self.assertIsNone(self.d.pair_watch)
        self.assertEqual(len([line for line in self.logs if "cannot be read" in line]), 1)
        self.pair(B)
        self.assertEqual(self.info(), ("paired", B))

    def test_the_socket_ends(self):
        def broken_recv(size):
            raise OSError(errno.ENODEV, "No such device")

        for end in (lambda s: s.inbox.append(b""), lambda s: setattr(s, "recv", broken_recv)):
            for name in ("_on_pair_event", "_on_pair_due"):
                self.window()
                self.events(up(B), no_key(B))
                end(self.hci[-1])
                self.assertFalse(self.glib.fire(self.glib.one(name), FakeGLib.IO_HUP))
                self.assertTrue(self.hci[-1].closed)
                self.assertIsNone(self.d.pair_watch)
                self.assertEqual(self.sources(), [])
                self.assertTrue(self.d.pairing)             # pairing goes on without it

    def test_nothing_of_it_is_left(self):
        def stuck():
            self.d.probe_misses = daemon.PROBE_STRIKES - 1
            self.d.probe_missed("a test")

        for end in (self.d.bluez_lost, stuck, lambda: self.d.radio_changed(True), self.stop,
                    lambda: self.command("connect", addr=A), self.d._pairing_expired,
                    lambda: self.d._on_interfaces_removed("/org/bluez/hci0", ["org.bluez.Adapter1"]),
                    lambda: self.d._on_interfaces_added("/org/bluez/hci0", {"org.bluez.Adapter1": {}}),
                    lambda: (self.incoming(E, CTRL), self.incoming(E, INTR))):
            self.d.adapter_path = "/org/bluez/hci0"
            self.d.ready = self.d.adapter_ready = True
            self.d.radio_off = self.d.stuck = False
            self.window()
            self.d.hci_socket = self.hci_socket
            self.events(up(B), no_key(B))
            end()
            self.assertFalse(self.d.pairing)
            self.assertIsNone(self.d.pair_watch)
            self.assertEqual(self.sources(), [])
            self.assertTrue(self.hci[-1].closed)

    # ------------------------------------------------- the PC's old pairing
    def test_a_pc_with_an_old_pairing(self):
        self.window()
        self.events(up(B), no_key(B), down())
        self.assertIsNone(self.info())                      # it may still pair
        self.assertEqual(self.timer_ms("_on_pair_due"), hidp.OLD_KEY_WAIT * 1000)
        self.wait(hidp.OLD_KEY_WAIT)
        self.assertEqual(self.status()["pair_info"],
                         {"stage": "stale_pc", "addr": B, "name": "DESKTOP-PC"})
        self.assertEqual((self.removed, self.d.known_hosts()), ([], [A]))
        self.assertEqual(self.glib.find("_on_pair_due"), [])
        # It tries again: told once.
        logs, sent = len(self.logs), len(self.client.sent)
        self.events(up(B), no_key(B), down())
        self.wait(hidp.OLD_KEY_WAIT)
        self.assertEqual((len(self.logs), len(self.client.sent)), (logs, sent))
        self.new_pairing(B)                                 # removed there and added again
        self.assertEqual(self.info(), ("paired", B))

    def test_it_was_removed_there_as_told(self):
        self.window()
        self.events(up(B), no_key(B), down())
        self.wait(hidp.OLD_KEY_WAIT)
        self.assertEqual(self.info(), ("stale_pc", B))
        self.events(up(B), io_response(B), io_request(B))
        self.assertIsNone(self.info())                      # not true any more: the steps again
        self.events(paired(B, 5), down())                   # refused on the PC
        self.assertIsNone(self.info())
        self.events(up(B), no_key(B), down())               # (or it has one after all)
        self.wait(hidp.OLD_KEY_WAIT)
        self.assertEqual(self.info(), ("stale_pc", B))
        self.device(C, Icon="computer")
        self.events(up(C, 43), io_response(C), io_request(C))       # another one pairs: not yet
        self.assertEqual(self.info(), ("stale_pc", B))

    def test_an_old_phone_does_not_end_our_calls_to_a_computer(self):
        self.device(B, Paired=True, Connected=True)
        self.device(C, Icon="phone")
        self.window()
        self.assertEqual(self.guess(), ("paired", B))
        self.events(up(C), no_key(C), down())
        self.wait(hidp.OLD_KEY_WAIT)
        self.assertEqual(self.guess(), ("paired", B))
        self.fire("_on_open_due")                           # its keyboard is still called
        self.assertEqual(self.d.connecting[0], B)

    def test_two_of_them(self):
        self.device(C, Icon="phone")
        self.window()
        self.events(up(B), no_key(B))
        self.now += 1                                       # (the timer is early for this one)
        self.events(up(C, 43), no_key(C))
        self.assertEqual(len(self.glib.find("_on_pair_due")), 1)
        self.wait(hidp.OLD_KEY_WAIT - 1)
        self.assertEqual(self.info(), ("stale_pc", B))
        self.wait(hidp.OLD_KEY_WAIT)
        self.assertEqual(self.info(), ("stale_pc", C))
        self.assertEqual(self.glib.find("_on_pair_due"), [])

    def test_it_pairs_after_all(self):
        self.window()
        self.events(up(B), no_key(B))
        self.hci[-1].inbox += [io_response(B), io_request(B)]       # not read yet
        self.wait(hidp.OLD_KEY_WAIT)
        self.assertIsNone(self.info())
        self.assertEqual(self.glib.find("_on_pair_due"), [])

    def test_an_old_pairing_is_not_told_over_a_device_that_paired(self):
        self.device(C, Icon="computer")
        self.window()
        self.new_pairing(B)
        self.events(up(C, 43), no_key(C), down(43))
        self.wait(hidp.OLD_KEY_WAIT)
        self.assertEqual(self.info(), ("paired", B))

    def test_headphones_with_an_old_key(self):
        # They page the CardputerZero by themselves when they are turned on.
        self.window()
        self.events(up(E), no_key(E), down())
        self.wait(hidp.OLD_KEY_WAIT)
        self.assertIsNone(self.info())
        # One BlueZ knows nothing of may be headphones too.
        self.events(up(C), no_key(C), down())
        self.wait(hidp.OLD_KEY_WAIT)
        self.assertIsNone(self.info())

    def test_paired_here_after_all(self):
        # The kernel may also not use a key that bluetoothd has.
        self.known(B)
        self.window()
        self.events(up(B), no_key(B), down())
        self.wait(hidp.OLD_KEY_WAIT)
        self.assertEqual((self.info(), self.removed), (None, []))

    # ------------------------------------------------------ our old pairing
    def test_our_old_pairing_is_removed_so_that_it_can_pair(self):
        self.known(B)
        self.window()
        self.events(*self.tries(B))                         # bluetoothd refused it
        self.assertEqual(self.removed, [B])
        self.assertEqual(self.status()["pair_info"],
                         {"stage": "retry", "addr": B, "name": "DESKTOP-PC"})
        self.assertIn(B, self.d.known_hosts())
        self.removal_told(B)
        self.assertEqual(self.info(), ("retry", B))
        self.new_pairing(B)
        self.assertEqual((self.info(), self.removed), (("paired", B), [B]))

    def test_the_one_that_paired_but_did_not_open_its_keyboard(self):
        # What the app then tells the user to do: remove it there, add it again.
        self.window("linux")
        self.new_pairing(B)
        for _ in range(daemon.OPEN_FAILURES):
            self.fire("_on_open_due")
            self.answer(errno.ECONNREFUSED)
        self.assertEqual(self.info(), ("no_keyboard", B))
        self.fire("_on_open_due")
        out = self.d.connecting[1]
        self.events(down(), *self.tries(B))
        self.assertEqual((self.info(), self.removed), (("retry", B), [B]))
        self.assertTrue(out.closed)                         # nobody to call until it pairs
        self.assertEqual(self.left(), ["_on_pair_event", "_pairing_expired"])
        self.removal_told(B)
        self.new_pairing(B)
        self.assertEqual((self.info(), self.timer_ms("_on_open_due")), (("paired", B), 4000))
        self.incoming(B, CTRL)
        self.incoming(B, INTR)
        self.assertEqual((self.d.host, self.d.pc_system(B), self.removed), (B, "linux", [B]))

    def test_it_was_removed_there_while_we_call_it(self):
        # Our call tells it (EACCES: it has another pairing by now), and then
        # nothing of ours gets in the way of its new one.
        for err in (52, errno.EACCES):
            self.setUp()
            self.window()
            self.new_pairing(B)
            self.fire("_on_open_due")
            self.answer(err)
            self.assertIsNone(self.info())                  # the steps: it is to be added again
            self.assertEqual((self.removed, self.left()), ([], ["_on_pair_event", "_pairing_expired"]))
            self.changed(B, Connected=True)                 # it comes to pair: it is no guess now
            self.command("disconnect")
            self.assertEqual(self.left(), ["_on_pair_event", "_pairing_expired"])
            self.events(down(), *self.tries(B))
            self.assertEqual((self.info(), self.removed), (("retry", B), [B]))
            self.removal_told(B)
            self.new_pairing(B)
            self.assertEqual(self.info(), ("paired", B))
            self.incoming(B, CTRL)
            self.incoming(B, INTR)
            self.assertEqual(self.d.host, B)

    def test_our_call_got_in_the_way_of_its_new_pairing(self):
        for first in ("the controller", "the call"):
            self.setUp()
            self.window()
            self.new_pairing(B)
            self.fire("_on_open_due")
            if first == "the call":
                self.answer(52)
            self.events(down(), calls(B), up(B), key_missing(), down())
            self.assertEqual((self.info(), self.removed), (("retry", B), [B]))
            self.assertEqual(self.left(), ["_on_pair_event", "_pairing_expired"])
            self.removal_told(B)
            self.new_pairing(B)
            self.assertEqual(self.info(), ("paired", B))

    def test_the_one_we_guessed(self):
        self.device(B, Paired=True, Connected=True)
        self.window()
        self.assertEqual(self.guess(), ("paired", B))
        self.events(*self.tries(B))
        self.assertEqual((self.info(), self.removed), (("retry", B), [B]))
        self.assertEqual(self.left(), ["_on_pair_event", "_pairing_expired"])

    def test_the_one_let_go_of_for_pairing(self):
        for told in (True, False):                          # its channels may be faster than BlueZ
            self.setUp()
            self.window("linux")
            self.assertTrue(self.incoming(A, CTRL).closed)
            self.events(*self.tries(A))                     # AirKeys Zero was removed on the phone
            self.assertEqual((self.info(), self.removed), (("retry", A), [A]))
            self.removal_told(A)
            self.device(A, Icon="phone", Paired=True, Connected=True)
            if told:
                self.pair(A)
            self.incoming(A, CTRL)
            self.incoming(A, INTR)
            self.assertEqual((self.d.host, self.d.pc_system(A)), (A, "linux"))

    def test_while_another_one_is_being_paired(self):
        self.device(C, Icon="computer", Paired=True)
        self.window()
        self.new_pairing(B)
        self.events(*self.tries(C, handle=43))
        self.assertEqual(self.info(), ("paired", B))        # B stays on the screen
        self.assertEqual(self.removed, [C])                 # but C's next try works

    def test_removing_it_did_not_work(self):
        self.known(B)
        self.d._remove_device = self.removed.append
        self.window()
        self.events(*self.tries(B))
        self.assertEqual((self.info(), self.removed), (None, [B]))      # so nothing is promised

    def test_a_pairing_that_is_good_is_never_removed(self):
        self.known(B)
        self.device(E, Paired=True)
        self.window()
        self.events(up(B), encrypted(), *self.tries(B)[1:], down())     # it has just used it
        self.events(up(B), io_response(B), io_request(B), paired(B, 5), down())     # B refuses
        self.events(up(B), no_key(B), io_request(B), io_response(B), refused(B), paired(B, 5),
                    down())                                             # we began it
        self.events(*self.tries(B)[1:])                                 # a link from before
        self.events(*self.tries(E))                         # headphones
        self.assertEqual((self.info(), self.removed), (None, []))
        # It failed and then paired, while airkeysd was busy: that one is new.
        self.events(*self.tries(C), down(), *self.tries(C, 0))
        self.assertEqual(self.removed, [])

    def test_a_pairing_that_fails_for_another_reason(self):
        self.window()                                       # B is not paired here: refused there
        self.events(*self.tries(B))
        self.assertEqual((self.info(), self.removed), (None, []))

    def test_a_pairing_we_start_changes_nothing(self):
        self.window()                                       # headphones, from the desktop's settings
        self.events(up(E), no_key(E), io_request(E), io_response(E), paired(E), down())
        self.pair(E)
        self.assertEqual((self.info(), self.d.known_hosts()), (None, [A]))


class LetGoTest(DevicesHarness):
    """The user disconnected: nothing calls anybody until they ask."""

    def setUp(self):
        super().setUp()
        self.known(B, A)
        self.connect_host(A)

    def let_go(self):
        self.command("disconnect")
        self.assertTrue(self.status()["let_go"])
        self.assertEqual(self.status()["state"], "idle")

    def anything(self):
        """Whatever is typed, moved or dictated, and Bluetooth coming back."""
        for msg in (b"K" + KEY, b"K" + bytes([5, 0, 41, 0, 0, 0, 0, 0]), b"M" + bytes([1, 0, 0, 0, 0]),
                    b"M" + bytes([0, 5, 5, 0, 0]), b"C" + bytes([0xE9, 0]),
                    daemon.ipc.typing(1, [KEY, bytes(8)])):
            self.d.last_reconnect = -1000.0
            self.d.handle_client(msg, self.client.fd)
        self.d._reconnect_when_ready()
        self.d.stuck = True
        self.d.probe_answered({"status": 0})

    def comes_back(self, addr):
        """addr opens both channels by itself. Did it get in?"""
        refused = [self.incoming(addr, psm).closed for psm in (CTRL, INTR)]
        self.assertEqual(len(set(refused)), 1)
        return self.d.host == addr

    def test_nothing_calls_anybody(self):
        self.assertIs(self.status()["let_go"], False)
        self.let_go()
        self.anything()
        self.assertEqual(self.sockets, [])
        self.assertTrue(self.status()["let_go"])
        self.assertEqual(json.loads(self.client.sent[-2][1:]).get("result", "nolink"), "nolink")
        self.fire("_on_let_go_over")                        # however long it lasts
        self.anything()
        self.assertEqual(self.sockets, [])
        self.assertEqual(self.glib.find("_on_let_go_over"), [])

    def test_a_lost_connection_is_not_let_go(self):
        self.d.detach()                                     # out of range, the PC went to sleep...
        self.assertFalse(self.status()["let_go"])
        self.d.handle_client(b"K" + KEY)
        self.assertEqual(self.d.connecting[0], A)
        self.command("disconnect")                          # a call the user ends
        self.assertTrue(self.status()["let_go"])
        self.assertIsNone(self.d.connecting)
        self.d.last_reconnect = -1000.0
        self.d.handle_client(b"K" + KEY)
        self.assertIsNone(self.d.connecting)

    def test_it_dropped_just_before_the_user_asked(self):
        self.d.detach()
        self.let_go()
        self.assertFalse(self.comes_back(A))

    def test_it_is_kept_out_for_a_while(self):
        self.let_go()
        self.assertEqual((daemon.LET_GO_SECONDS, self.timer_ms("_on_let_go_over")), (20, 20000))
        self.assertFalse(self.comes_back(A))                # a phone does, within a second
        self.assertIn("refusing %s: the user disconnected it" % A, self.logs)
        self.assertTrue(self.status()["let_go"])
        self.fire("_on_let_go_over")
        self.assertTrue(self.comes_back(A))                 # afterwards as any other
        self.assertFalse(self.status()["let_go"])

    def test_only_that_one_is_kept_out(self):
        self.let_go()
        self.assertTrue(self.comes_back(B))
        self.assertFalse(self.status()["let_go"])
        self.assertEqual(self.glib.find("_on_let_go_over"), [])
        self.command("disconnect")                          # now it is B
        self.assertFalse(self.comes_back(B))
        self.assertTrue(self.comes_back(A))

    def test_asked_twice(self):
        self.let_go()
        self.let_go()
        self.assertEqual(len(self.glib.find("_on_let_go_over")), 1)
        self.assertFalse(self.comes_back(A))

    def test_what_the_user_asks_for_ends_it(self):
        for kw in ({}, {"addr": A}, {"addr": B}):
            self.let_go()
            before = len(self.client.sent)
            self.command("connect", **kw)
            self.assertFalse(any(st["let_go"] for st in self.statuses(self.client)[before:]))
            addr = kw.get("addr", A)
            self.assertEqual(self.d.connecting[0], addr)
            self.assertEqual((self.d.let_go_hosts, self.glib.find("_on_let_go_over")), (set(), []))
            self.incoming(addr, CTRL)                       # it is faster: not kept out now
            self.incoming(addr, INTR)
            self.assertEqual(self.d.host, addr)
            self.d.attach(A, FakeSocket("ctrl"), FakeSocket("intr"))
        self.let_go()
        self.command("connect", addr=C)                     # no remembered device: no wish
        self.assertTrue(self.status()["let_go"])

    def test_a_connection_that_fails_ends_it_too(self):
        self.let_go()
        self.command("connect")
        self.answer(errno.EHOSTDOWN)
        self.assertEqual((self.failed(), self.status()["let_go"]), ((A, "away"), False))
        self.d.last_reconnect = -1000.0
        self.d.handle_client(b"K" + KEY)                    # as always
        self.assertEqual(self.d.connecting[0], A)

    def test_asked_for_while_bluetooth_is_away(self):
        for away in ("ready", "radio_off"):
            self.let_go()
            setattr(self.d, away, not getattr(self.d, away))
            self.command("connect")
            self.assertFalse(self.status()["let_go"])
            self.assertEqual((self.d.connecting, self.d.wanted), (None, None))
            setattr(self.d, away, not getattr(self.d, away))
            self.d.last_reconnect = -1000.0
            self.d._reconnect_when_ready()
            self.assertEqual(self.d.connecting[0], A)       # once it is back
            self.d.attach(A, FakeSocket("ctrl"), FakeSocket("intr"))

    def test_bluetooth_coming_and_going_does_not_end_it(self):
        self.let_go()
        self.d.bluez_lost()
        self.d.adapter_path = "/org/bluez/hci0"
        self.d.find_adapter = lambda: "/org/bluez/hci0"
        self.d.profile_manager = FakeProfileManager
        self.d._on_interfaces_added("/org/bluez/hci0", {"org.bluez.Adapter1": {}})
        self.fire("_on_bluez_timer")
        self.assertTrue(self.d.ready)
        self.fire("_reconnect_when_ready")
        self.assertIsNone(self.d.connecting)
        self.d.radio_changed(True)
        self.d.radio_changed(False)
        self.glib.fire(self.glib.find("_reconnect_when_ready")[-1])
        self.assertIsNone(self.d.connecting)
        self.assertTrue(self.status()["let_go"])

    def test_airkeys_opened_again(self):
        self.let_go()
        second = self.add_client()                          # another program: nothing changes
        self.assertTrue(self.statuses(second)[0]["let_go"])
        self.assertIsNone(self.d.connecting)
        for client in (self.client, second):
            self.d.drop_client(client.fd)
        self.d._reconnect_when_ready()                      # while it is closed
        self.assertIsNone(self.d.connecting)
        self.client = self.add_client()
        self.assertFalse(self.statuses(self.client)[0]["let_go"])
        self.assertEqual(self.d.connecting[0], A)           # as always
        self.assertEqual(self.glib.find("_on_let_go_over"), [])

    # ---------------------------------------------------- with pairing mode
    def test_pairing_mode_left_without_a_device(self):
        for end in (lambda: self.command("pair", on=False), lambda: self.fire("_pairing_expired")):
            self.let_go()
            self.window()
            self.assertFalse(self.status()["let_go"])
            end()
            # The user had disconnected A, not pairing mode: it is not called.
            self.assertEqual((self.status()["state"], self.status()["let_go"]), ("idle", True))
            self.assertEqual((self.sockets, self.d.wanted), ([], None))
            self.anything()
            self.assertEqual(self.sockets, [])
            self.d.attach(A, FakeSocket("ctrl"), FakeSocket("intr"))
        self.window()                                       # connected when it began
        self.command("pair", on=False)
        self.assertEqual(self.d.connecting[0], A)           # so it gets it back

    def test_a_device_that_pairs_ends_it(self):
        self.let_go()
        self.window()
        self.pair(C)
        self.command("pair", on=False)
        self.assertEqual(self.d.connecting[0], C)
        self.assertFalse(self.status()["let_go"])
        self.command("disconnect")                          # it is not let in either
        self.assertTrue(self.status()["let_go"])
        self.assertFalse(self.comes_back(C))
        self.window()
        self.command("pair", on=False)                      # nothing paired: still nobody
        self.assertEqual((self.d.connecting, self.d.wanted), (None, None))
        self.assertTrue(self.status()["let_go"])

    def test_a_device_that_connects_in_pairing_mode_ends_it(self):
        self.let_go()
        self.fire("_on_let_go_over")
        self.window()
        self.assertTrue(self.comes_back(B))                 # (a remembered one may, as always)
        self.command("pair", on=False)
        self.assertFalse(self.status()["let_go"])

    def test_the_one_let_go_of_stays_out_of_pairing_mode(self):
        self.let_go()
        self.window()
        self.fire("_on_let_go_over")
        self.assertFalse(self.comes_back(A))                # it would end pairing mode
        self.assertTrue(self.d.pairing)
        self.pair(A, asked=True)                            # unless it pairs again
        self.assertTrue(self.comes_back(A))

    # ------------------------------------------------------------ its end
    def test_forgetting(self):
        self.let_go()
        self.command("forget", addr=A)
        self.assertTrue(self.status()["let_go"])            # there is B, and it is not called
        self.anything()
        self.assertEqual(self.sockets, [])
        self.assertNotIn(A, self.d.let_go_hosts)
        self.command("forget", addr=B)
        self.assertFalse(self.status()["let_go"])           # nobody left
        self.assertEqual(self.glib.find("_on_let_go_over"), [])
        self.command("disconnect")                          # nobody to let go of
        self.assertFalse(self.status()["let_go"])
        self.assertEqual(self.glib.find("_on_let_go_over"), [])

    def test_in_pairing_mode_it_is_about_the_new_device(self):
        self.window()
        self.pair(C)
        self.incoming(C, CTRL)
        self.command("disconnect")                          # its half connection
        self.assertEqual((self.d.let_go, self.d.let_go_hosts), (False, set()))
        self.assertTrue(self.d.pairing)
        self.assertTrue(self.comes_back(C))

    def test_stopping(self):
        self.let_go()
        self.stop()
        self.assertEqual(self.glib.find("_on_let_go_over"), [])


class AdoptedComputerTest(DevicesHarness):
    """A computer that had paired with the CardputerZero before (to use it as
    a speaker, or with AirKeys 0.3.0 without its keyboard ever opening)."""

    def setUp(self):
        super().setUp()
        self.connect_host(A)
        self.device(A, Icon="phone", Connected=True)
        self.device(B, Icon="computer", Paired=True, Connected=True)

    def test_connected_when_pairing_mode_begins(self):
        self.window("linux")
        self.assertEqual(self.guess(), ("paired", B))
        self.assertEqual(self.timer_ms("_on_open_due"), 4000)
        self.fire("_on_open_due")
        self.assertEqual(self.guess(), ("opening", B))
        self.assertEqual(self.d.known_hosts(), [A])           # only if its channels open
        self.assertNotIn((B, "Trusted"), self.props)
        self.answer()
        self.answer()
        self.assertEqual((self.d.host, self.d.pc_system(B)), (B, "linux"))
        self.assertEqual(self.saved()["hosts"], [A, B])
        self.assertFalse(self.d.pairing)
        self.assertEqual(self.left(), [])

    def test_connecting_in_pairing_mode(self):
        self.device(B, Connected=False)
        self.window()
        self.assertIsNone(self.guess())
        self.changed(B, Connected=True)
        self.assertEqual(self.guess(), ("paired", B))
        self.incoming(B, CTRL)                                # and it opens them itself
        self.incoming(B, INTR)
        self.assertEqual(self.d.host, B)
        self.assertEqual(self.left(), [])

    def test_never_anything_but_a_computer(self):
        for icon in ("phone", "audio-headphones", "audio-headset", "audio-card", "input-keyboard",
                     "", None):
            self.setUp()
            self.device(B, Icon=icon)
            self.window()
            self.assertIsNone(self.guess(), icon)
            self.changed(B, Connected=True)
            self.assertEqual((self.guess(), self.left()), (None, ["_pairing_expired"]), icon)
        self.changed(B, Icon="computer")                      # BlueZ learns what it is
        self.assertEqual(self.guess(), ("paired", B))

    def test_only_a_paired_and_connected_one(self):
        for props in ({"Paired": False}, {"Connected": False}):
            self.setUp()
            self.device(B, **props)
            self.window()
            self.changed(B, Icon="computer")
            self.assertIsNone(self.guess(), props)

    def test_not_the_remembered_ones(self):
        self.known(B)
        self.d.saved["last_host"] = A
        self.window()
        self.changed(B, Connected=True)
        self.changed(A, Connected=True, Icon="computer")      # the one let go of
        self.assertIsNone(self.guess())

    def test_its_keyboard_does_not_open(self):
        self.window()
        for _ in range(3):
            self.fire("_on_open_due")
            self.answer(errno.ECONNREFUSED)
        self.assertEqual(self.guess(), ("no_keyboard", B))
        self.command("pair", on=False)
        self.assertEqual(self.d.known_hosts(), [A])           # not remembered
        self.assertEqual(self.d.connecting[0], A)             # so the old one is back
        self.assertEqual(self.left(), ["_connect_timeout", "_on_connected"])

    def test_it_goes_away(self):
        self.device(C, Icon="computer", Paired=True)
        self.window()
        self.fire("_on_open_due")
        self.changed(B, Connected=False)
        self.answer(errno.EHOSTDOWN)
        self.assertIsNone(self.guess())                        # not paged on and on
        self.assertEqual(self.left(), ["_pairing_expired"])
        self.changed(B, Connected=True)                       # it is back
        self.assertEqual(self.guess(), ("paired", B))
        self.fire("_on_open_due")
        self.fire("_connect_timeout")                         # there, but it does not answer
        self.assertEqual(self.guess(), ("opening", B))
        # It leaves, and another one is there.
        self.fire("_on_open_due")
        self.device(B, Connected=False)
        self.device(C, Connected=True)
        self.answer(errno.EHOSTDOWN)
        self.assertEqual(self.guess(), ("paired", C))

    def test_it_has_no_good_pairing_any_more(self):
        self.device(C, Icon="computer", Paired=True, Connected=True)
        self.window()
        addr = self.guess()[1]
        self.fire("_on_open_due")
        self.answer(errno.EACCES)
        other = {B: C, C: B}[addr]
        self.assertEqual(self.guess(), ("paired", other))     # the other one is tried
        self.changed(addr, Connected=True)
        self.assertEqual(self.guess(), ("paired", other))
        self.fire("_on_open_due")
        self.answer(errno.EACCES)
        self.assertIsNone(self.guess())
        self.assertEqual(self.left(), ["_pairing_expired"])

    def test_the_last_computer_to_connect(self):
        self.device(C, Icon="computer", Paired=True)
        self.window()
        self.fire("_on_open_due")
        out = self.d.connecting[1]
        self.changed(C, Connected=True)
        self.assertEqual(self.guess(), ("paired", C))
        self.assertTrue(out.closed)
        timer = self.glib.one("_on_open_due")
        self.changed(C, Connected=True)                       # the same one: no new start
        self.assertEqual(self.glib.one("_on_open_due"), timer)
        self.changed(B, Icon="computer")                      # no news of a connection
        self.assertEqual(self.guess(), ("paired", C))

    def test_a_device_that_pairs_takes_its_place(self):
        self.window()
        self.fire("_on_open_due")
        out = self.d.connecting[1]
        self.pair(E)
        self.assertTrue(out.closed)
        self.assertEqual(self.info(), ("paired", E))
        self.changed(B, Connected=True)
        self.assertEqual(self.info(), ("paired", E))
        self.assertTrue(self.incoming(B, CTRL).closed)        # nobody takes it from that one

    def test_it_pairs_itself(self):
        self.window()
        self.fire("_on_open_due")
        self.changed(B, Paired=False)                         # removed on both sides
        self.assertIsNone(self.guess())
        self.pair(B)
        self.assertEqual(self.info(), ("paired", B))
        self.assertFalse(self.d.pair_adopted)
        self.assertEqual(self.d.pair_addrs, {B})
        self.assertEqual(self.saved()["last_host"], B)
        self.assertEqual(self.left(), ["_on_open_due", "_pairing_expired"])

    def test_a_device_that_opens_its_channels_takes_its_place(self):
        # The user connects from a phone that had paired for its audio.
        self.device(E, Icon="phone", Paired=True, Connected=True)
        self.window()
        self.fire("_on_open_due")
        out = self.d.connecting[1]
        self.incoming(E, CTRL)
        self.assertTrue(out.closed)
        self.fire("_on_pending_timeout")                      # only one: back to the computer
        self.assertEqual(self.guess(), ("opening", B))
        self.assertEqual(self.left(), ["_on_open_due", "_pairing_expired"])
        self.incoming(E, CTRL)
        self.incoming(E, INTR)
        self.assertEqual(self.d.host, E)
        self.assertEqual(self.left(), [])

    def test_remembered_ones_stay_out_meanwhile(self):
        self.known(C)
        self.window()
        self.assertTrue(self.incoming(A, CTRL).closed)
        self.assertTrue(self.incoming(C, CTRL).closed)

    def test_not_while_another_one_connects(self):
        self.device(B, Connected=False)
        self.known(C)
        self.window()
        half = self.incoming(C, CTRL)
        self.changed(B, Connected=True)
        self.assertFalse(half.closed)
        self.assertIsNone(self.guess())
        self.fire("_on_pending_timeout")
        self.assertEqual(self.guess(), ("paired", B))          # it came to nothing: now B

    def test_a_pc_just_forgotten_is_not_called(self):
        self.d.attach(B, FakeSocket("ctrl"), FakeSocket("intr"))
        self.command("forget", addr=B)
        self.window()                                         # before BlueZ removed it
        self.glib.fire(self.glib.one("<lambda>"))
        self.assertEqual(self.removed, [B])
        self.d._on_interfaces_removed(self.path(B), ["org.bluez.Device1"])
        self.assertIsNone(self.guess())
        self.assertEqual(self.left(), ["_pairing_expired"])


class ConnectionsFuzzTest(DevicesHarness):
    """Anything in any order: no timer or socket outlives its state, and only
    devices that may have them get the keyboard channels."""

    ADDRS = {A: "phone", B: "computer", C: "computer", E: "audio-headphones"}
    ADAPTER = "/org/bluez/hci0"

    def start(self, rng):
        self.rng = rng
        self.setUp()
        d = self.d
        d.find_adapter = lambda: self.ADAPTER
        d.profile_manager = FakeProfileManager
        d.hci_socket = self.hci_socket
        d._remove_device = self.remove_device
        self.hci = []
        self.unpaired = set()         # removed in BlueZ, which has not told yet
        self.adapter["Powered"] = True
        for addr, icon in self.ADDRS.items():
            self.device(addr, Icon=icon, Paired=rng.random() < 0.5, Connected=False)
        self.known(*rng.sample(sorted(self.ADDRS), rng.randint(0, 2)))
        if d.known_hosts():
            d.saved["last_host"] = d.known_hosts()[-1]

    def hci_socket(self, dev):
        self.hci.append(FakeSocket("hci"))
        return self.hci[-1]

    def remove_device(self, addr):
        self.removed.append(addr)
        self.device(addr, Paired=False, Connected=False)
        self.unpaired.add(addr)
        return False

    def bluez_up(self):
        return self.d.adapter_path is not None

    def hci_events(self, addr):
        """The controller tells how addr pairs, or tries to."""
        what, events = self.rng.choice((
            ("refused", [up(addr), io_response(addr), io_request(addr), refused(addr), paired(addr, 5),
                         down()]),
            ("refused half way", [up(addr), io_response(addr), io_request(addr), refused(addr), down()]),
            ("refused half way, our call", [calls(addr), up(addr), key_missing(), down()]),
            ("our call", [up(addr), key_missing(), down()]),
            ("refused there", [up(addr), io_response(addr), io_request(addr), paired(addr, 5), down()]),
            ("refused, then paired", [up(addr), io_response(addr), io_request(addr), refused(addr),
                                      paired(addr, 5), io_response(addr), io_request(addr),
                                      paired(addr), down()]),
            ("refused with a good key", [up(addr), encrypted(), io_response(addr), io_request(addr),
                                         refused(addr), paired(addr, 5), down()]),
            ("refused, ours", [up(addr), no_key(addr), io_request(addr), io_response(addr),
                               refused(addr), paired(addr, 5), down()]),
            ("old key", [up(addr), no_key(addr), down()]),
            ("old key, then paired", [up(addr), no_key(addr), io_response(addr), io_request(addr),
                                      paired(addr), down()])))
        self.d.pair_watch[0].inbox += events
        self.fire("_on_pair_event", FakeGLib.IO_IN)
        return what

    def bluez_tells(self):
        """BlueZ's news of the devices that were removed."""
        for addr in sorted(self.unpaired):
            self.d._on_interfaces_removed(self.path(addr), ["org.bluez.Device1"])
        self.unpaired.clear()

    def step(self):
        d, rng = self.d, self.rng
        addr = rng.choice(sorted(self.ADDRS))
        if (d.stuck or not d.ready) and rng.random() < 0.3:
            d._on_interfaces_added(self.ADAPTER, {"org.bluez.Adapter1": {}})
            self.fire("_on_bluez_timer")                      # the chip was restarted
            return "restarted"
        self.now += rng.choice((0, 0, 1, 3))
        kind = rng.choices(("command", "incoming", "source", "bluez", "pair", "key", "hci", "radio",
                            "rare"), (3, 4, 14, 3, 2, 2, 1.5, 0.5, 1))[0]
        if kind == "key":
            d.last_reconnect = -1000.0
            d.send_report(hidp.REPORT_KEYBOARD, KEY)
            return "key"
        if kind == "hci":
            return "%s: %s" % (self.hci_events(addr), addr) if d.pair_watch else "no watch"
        if kind == "radio":
            for powered in rng.choice(((False,), (True,), (True,), (False, True))):
                if self.bluez_up():
                    self.adapter["Powered"] = powered
                    d._on_adapter_changed("org.bluez.Adapter1", {"Powered": powered}, [],
                                          path=self.ADAPTER)
            return "radio %s" % self.adapter["Powered"]
        if kind == "command":
            cmd, kw = rng.choice((("pair", {"on": True}), ("pair", {"on": True}), ("pair", {"on": True}),
                                  ("pair", {"on": False}),
                                  ("connect", {}), ("connect", {"addr": addr}), ("connect", {"addr": addr}),
                                  ("disconnect", {}), ("forget", {}), ("forget", {"addr": addr})))
            self.command(cmd, **kw)
            return "%s %s" % (cmd, kw)
        if kind == "incoming":
            psm = rng.choice((CTRL, INTR))
            self.incoming(addr, psm)
            return "incoming %s %d" % (addr, psm)
        if kind == "source":
            sids = [sid for name in self.SOURCES + ("_on_intr", "_on_bluez_timer", "_reconnect_when_ready",
                                                    "_on_let_go_over", "_on_radio_settled")
                    for sid in self.glib.find(name)]
            if rng.random() < 0.9:
                # (Pairing mode and a PC's link last much longer than the rest.)
                long = self.glib.find("_pairing_expired") + self.glib.find("_on_intr")
                sids = [sid for sid in sids if sid not in long]
            if not sids:
                return "no source"
            sid = rng.choice(sids)
            name = self.glib.sources[sid][2].__name__
            for sock in (d.connecting or [None] * 3)[1:3]:
                if sock:
                    sock.so_error = rng.choice((0, 0, 0, errno.ECONNREFUSED, errno.EHOSTDOWN,
                                                errno.EACCES))
            self.glib.fire(sid, FakeGLib.IO_HUP)
            return "fired " + name
        if kind == "rare":
            what = rng.choice(("lost", "back", "removed", "added", "released", "stuck", "monitor",
                               "reopened"))
            if what == "lost":
                d._on_bluez_owner(daemon.BLUEZ, ":1.4", "")
            elif what == "back":
                d._on_bluez_owner(daemon.BLUEZ, "", ":1.9")
            elif what == "removed":
                d._on_interfaces_removed(self.ADAPTER, ["org.bluez.Adapter1"])
            elif what == "added":
                d._on_interfaces_added(self.ADAPTER, {"org.bluez.Adapter1": {}})
            elif what == "released":
                d.profile_released()
            elif what == "stuck":
                d.probe_misses = daemon.PROBE_STRIKES - 1
                d.probe_missed("a test")
            elif what == "monitor":
                d.set_pair_info(rng.choice(("stale_pc", "retry")), addr)
            else:
                d.drop_client(self.client.fd)
                d.last_reconnect = -1000.0
                self.client = self.add_client()               # AirKeys closed and opened again
                self.assertFalse(d.let_go)
            return what
        if not self.bluez_up():
            return "no bluez"
        if kind == "pair":
            again = self.props[(addr, "Paired")]
            if again and not (d.pairing and rng.random() < 0.3):
                self.changed(addr, Paired=True)               # at most its late news
                return "paired " + addr
            if d.pairing and (again or rng.random() < 0.3):
                self.agent_obj.RequestAuthorization(self.path(addr))
                if rng.random() < 0.3:
                    return "let pair " + addr                 # and it came to nothing
            self.device(addr, Paired=True, Connected=True)
            self.changed(addr, **{rng.choice(("Bonded", "Paired")): True})
            if d.pairing and self.ADDRS[addr] != "audio-headphones":
                # The new device wins, whatever was going on.
                self.assertEqual((d.opening_addr(), d.pair_adopted, d.saved["last_host"]),
                                 (addr, False, addr))
            return "pair " + addr
        what = rng.choice(("connected", "disconnected", "unpaired", "removed", "alias"))
        if what == "connected":
            self.changed(addr, Connected=True)
        elif what == "disconnected":
            self.changed(addr, Connected=False)
        elif what == "unpaired":
            self.changed(addr, Paired=False)
        elif what == "removed":
            self.device(addr, Paired=False, Connected=False)
            d._on_interfaces_removed(self.path(addr), ["org.bluez.Device1"])
        else:
            self.changed(addr, Alias="NAME-%d" % rng.randint(0, 5))
        return what + " " + addr

    def check(self, before, what):
        d = self.d
        count = {name: len(self.glib.find(name)) for name in self.SOURCES}
        # Timers: exactly those of the state.
        self.assertEqual(count["_pairing_expired"], int(d.pairing))
        self.assertEqual(count["_on_open_due"], int(bool(d.open_timer)))
        self.assertEqual(count["_connect_timeout"], int(bool(d.connecting)))
        self.assertEqual(count["_on_connected"], int(bool(d.connecting)))
        self.assertEqual(count["_on_pending_timeout"], len(d.pending))
        self.assertEqual(count["_on_pending_lost"], len(d.pending))
        self.assertEqual(count["_on_wanted_expired"], int(bool(d.wanted and d.wanted[1])))
        self.assertEqual(count["_on_pair_event"], int(bool(d.pair_watch)))
        self.assertEqual(count["_on_pair_due"], int(bool(d.pair_watch and d.pair_watch[2])))
        self.assertEqual(len(self.glib.find("_on_let_go_over")), int(bool(d.let_go_timer)))
        self.assertEqual(len(self.glib.find("_on_radio_settled")), int(bool(d.radio_timer)))
        # Sockets: exactly those of the state.
        self.assertEqual([s for s in self.hci if not s.closed],
                         sorted((entry[0] for entry in (d.pair_watch, d.probe) if entry),
                                key=self.hci.index))
        mine = [d.ctrl, d.intr] + [entry[1] for entry in d.pending.values()] \
            + (d.connecting or [None] * 3)[1:3]
        listening = list(d.servers.values())
        self.assertEqual({s.fd for s in mine if s}, {s.fd for s in self.open_sockets()
                                                     if s not in listening})
        self.assertLessEqual(len(d.pending), 1)
        if not d.pairing:
            self.assertIsNone(d.pair_info or d.open_timer)
            self.assertFalse(d.pair_adopted or d.pair_addrs or d.pair_dropped or d.paired_known
                             or d.pair_watch)
        if d.opening_addr():
            self.assertTrue(d.open_timer or d.connecting or d.pending)     # something goes on
        if d.host:
            self.assertFalse(d.pairing or d.connecting or d.wanted or d.let_go)
        if d.let_go:
            self.assertFalse(d.wanted or (d.connecting and not d.pairing))      # nobody is called
            self.assertTrue(d.known_hosts())
        self.assertTrue(d.let_go or not (d.let_go_timer or d.let_go_hosts))
        self.assertTrue(d.let_go_timer or not d.let_go_hosts)
        if d.radio_off and d.adapter_ready:
            self.assertFalse(d.pairing or d.wanted)
        if d.pair_watch and d.pair_watch[3].no_key:
            self.assertTrue(d.pair_watch[2])
        st = d.status()
        self.assertEqual(st["let_go"], d.let_go and not d.pairing)
        self.assertEqual(bool(st["pair_info"]), bool(d.pair_info and not d.pair_adopted))
        # Which pairings were removed? Only what the user forgot (or the PC, with
        # its "unplug"), and that of a device which tried to pair anew.
        for addr in self.removed[before["removed"]:]:
            self.assertTrue(what.startswith("forget")
                            or what in ("refused: " + addr, "refused half way: " + addr,
                                        "refused half way, our call: " + addr), (what, addr))
        if d.wanted:
            self.assertEqual(d.wanted[0], d.saved["last_host"])
        if d.pairing and d.connecting:
            self.assertEqual(d.connecting[0], d.opening_addr())
        self.assertFalse(d.unopened - set(d.known_hosts()))
        # Who is remembered? Headphones only if they got the channels.
        new = set(d.known_hosts()) - before["known"]
        self.assertTrue(not new or before["pairing"])
        self.assertTrue(E not in new or d.host == E)
        # Who got the channels?
        if d.host and d.host != before["host"]:
            by_itself = what.startswith("incoming")
            if before["pairing"]:
                new = d.host not in before["known"] or d.host in before["unopened"]
                paired_now = d.host in before["pair_addrs"]
                self.assertTrue(paired_now or d.host not in before["dropped"] or d.host == before["new"])
                self.assertTrue(by_itself or new or paired_now)
                if not (by_itself or paired_now or d.host in before["unopened"]):
                    self.assertEqual(self.ADDRS[d.host], "computer")       # the guess
                if before["new"] and d.host != before["new"] and not paired_now:
                    self.assertTrue(new and (before["adopted"] or not before["opening"]))
            else:
                self.assertIn(d.host, before["known"])
                if before["alone"]:
                    self.assertEqual(d.host, before["alone"])
                self.assertNotIn(d.host, before["let_go_hosts"])
                self.assertTrue(by_itself or not before["let_go"])
        msg = daemon.ipc.fitted_status(st)
        self.assertLessEqual(len(msg), 4096)

    def snapshot(self):
        d = self.d
        return {"host": d.host, "pairing": d.pairing, "known": set(d.known_hosts()),
                "unopened": set(d.unopened), "pair_addrs": set(d.pair_addrs),
                "dropped": set(d.pair_dropped), "new": d.pair_info and d.pair_info["addr"],
                "opening": d.opening_addr(), "adopted": d.pair_adopted, "let_go": d.let_go,
                "let_go_hosts": set(d.let_go_hosts), "removed": len(self.removed),
                "alone": d.wanted[0] if d.wanted and d.wanted[2] else None}

    def test_anything_in_any_order(self):
        reached = collections.Counter()
        for seed in range(250):
            self.start(random.Random(seed))
            trace = []
            for _ in range(80):
                before = self.snapshot()
                what = self.step()
                trace.append(what)
                try:
                    self.check(before, what)
                    self.bluez_tells()
                    self.check(self.snapshot(), "BlueZ told it")
                except AssertionError as e:
                    self.fail("seed %d after %s: %s" % (seed, trace[-12:], e))
                if self.d.host != before["host"] and self.d.host:
                    reached["attached"] += 1
                if self.d.pair_info:
                    reached[self.d.pair_info["stage"]] += 1
                if self.d.connect_failed:
                    reached[self.d.connect_failed["why"]] += 1
                reached["adopted"] += self.d.pair_adopted
                reached["let_go"] += self.d.let_go and not self.d.pairing
                reached["let_go, kept out"] += bool(self.d.let_go_hosts) and "incoming" in what
                reached["let_go in pairing mode"] += self.d.let_go and self.d.pairing
                reached["off"] += self.d.status()["error"] == "bt_off"
                reached["removed"] += what.startswith("refused") and len(self.removed) > before["removed"]
            self.stop()
            self.assertEqual(self.left(), [])
            self.assertEqual([s for s in self.open_sockets() if s not in self.d.servers.values()], [])
        # (It did go everywhere.)
        for state in ("attached", "adopted", "let_go", "let_go, kept out", "let_go in pairing mode", "off",
                      "removed") + daemon.ipc.PAIR_STAGES + daemon.ipc.FAILED_WHYS:
            self.assertGreater(reached[state], 20, state)


if __name__ == "__main__":
    unittest.main()
