"""Connection/pairing logic of airkeysd, run against stand-ins for dbus and
GLib (no Bluetooth, no D-Bus, no main loop): sources are only recorded, and
the tests fire them by hand."""

import collections
import errno
import importlib
import json
import os
import struct
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys import hidp  # noqa: E402

A = "AA:AA:AA:AA:AA:AA"
B = "BB:BB:BB:BB:BB:BB"
CTRL, INTR = hidp.PSM_CONTROL, hidp.PSM_INTERRUPT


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
        d.register_agent = self.agent.append
        d.set_device_class = lambda: None
        d.trust = lambda addr: self.props.__setitem__((addr, "Trusted"), True)
        d._remove_device = lambda addr: self.removed.append(addr) or False
        d.l2cap_socket = self.new_socket
        # Never a real raw HCI socket: on a machine with Bluetooth, a probe or
        # a QoS request would reach its real controller.
        d.hci_socket = self.no_hci_socket
        d.clock = lambda: self.now
        d.last_reconnect = -1000.0
        return d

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
        self.d.send_report(hidp.REPORT_KEYBOARD, bytes(8))    # within the rate limit: nothing
        self.assertIsNone(self.d.probe)
        self.d.controller_hint("test")                        # nor deferred: keys ask again
        self.assertEqual(self.glib.find("_on_probe_due"), [])
        self.now += daemon.PROBE_MIN_INTERVAL
        self.d.send_report(hidp.REPORT_KEYBOARD, bytes(8))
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
        self.assertEqual(self.d.status()["features"], ["type"])
        client = self.add_client()
        self.assertEqual(self.statuses(client)[0]["features"], ["type"])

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


if __name__ == "__main__":
    unittest.main()
