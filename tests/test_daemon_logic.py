"""Connection/pairing logic of airkeysd, run against stand-ins for dbus and
GLib (no Bluetooth, no D-Bus, no main loop): sources are only recorded, and
the tests fire them by hand."""

import errno
import importlib
import os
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


def load_daemon():
    """Import airkeys.daemon with stand-in dbus/gi modules, then put
    sys.modules back so nothing else sees them."""
    dbus = types.ModuleType("dbus")
    dbus.DBusException = type("DBusException", (Exception,), {})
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
    try:
        import grp  # noqa: F401
    except ImportError:                 # Windows
        stubs["grp"] = types.ModuleType("grp")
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


class FakeServer:
    def __init__(self):
        self.queue = []

    def accept(self):
        return self.queue.pop(0)


class DaemonTest(unittest.TestCase):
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
        d = self.d = daemon.Daemon()
        d.adapter_path = "/org/bluez/hci0"
        d.set_adapter = self.set_adapter
        d.adapter_get = self.adapter.get
        d.device_prop = lambda addr, name: self.props.get((addr, name))
        d.device_alias = lambda addr: addr
        d.register_agent = self.agent.append
        d.set_device_class = lambda: None
        d.trust = lambda addr: self.props.__setitem__((addr, "Trusted"), True)
        d._remove_device = lambda addr: self.removed.append(addr) or False
        d.l2cap_socket = self.new_socket
        d.last_reconnect = -1000.0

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
        self.d.setup_bluez()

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


if __name__ == "__main__":
    unittest.main()
