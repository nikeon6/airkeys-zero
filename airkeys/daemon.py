"""airkeysd: the Bluetooth HID service (systemd, unprivileged "airkeys-zero" user).

Registers a Bluetooth Classic HID (keyboard + mouse + media keys) SDP record
with BlueZ, a pairing agent, and listens on the HID L2CAP channels. The screen
app sends ready-made HID reports over a Unix socket (see ipc.py); this daemon
forwards them to the connected PC.

Needs bluetoothd started without its own "input" plugin, which would
otherwise own the HID L2CAP PSMs. The package does not change that by itself:
the app asks the user first and applies it with airkeys-zero-bluetooth
(see btsetup.py).
"""

import errno
import grp
import json
import os
import signal
import socket
import subprocess
import sys
import time

import dbus
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

from . import APP_NAME, __version__, hidp, ipc

BLUEZ = "org.bluez"
PROFILE_PATH = "/org/airkeys/hid"
AGENT_PATH = "/org/airkeys/agent"
STATE_FILE = os.environ.get("AIRKEYS_STATE", "/var/lib/airkeys-zero/state.json")
PAIRING_SECONDS = 180
CONNECT_TIMEOUT = 8
RECONNECT_MIN_INTERVAL = 6
PENDING_TIMEOUT = 5          # s for the host to open its second HID channel
UNPLUG_GRACE_MS = 500        # let VIRTUAL_CABLE_UNPLUG reach the PC before unpairing
RETRY_MS = 20                # retry when poll says writable but nothing fits
BLUEZ_DISCOVERABLE_TIMEOUT = 180   # BlueZ's own default

# Send errors that mean the HID link is gone.
DEAD_ERRNOS = {errno.ENOTCONN, errno.ECONNRESET, errno.EPIPE, errno.ETIMEDOUT,
               errno.ECONNABORTED, errno.EHOSTDOWN, errno.EHOSTUNREACH, errno.EBADF}

BDADDR_ANY = "00:00:00:00:00:00"


def log(*args):
    print(*args, flush=True)


def device_path(adapter_path, addr):
    return "%s/dev_%s" % (adapter_path, addr.upper().replace(":", "_"))


class Rejected(dbus.DBusException):
    _dbus_error_name = "org.bluez.Error.Rejected"


class Profile(dbus.service.Object):
    """org.bluez.Profile1: only here to publish the SDP record."""

    @dbus.service.method("org.bluez.Profile1", in_signature="", out_signature="")
    def Release(self):
        log("profile released")

    @dbus.service.method("org.bluez.Profile1", in_signature="oha{sv}", out_signature="")
    def NewConnection(self, device, fd, properties):
        # The HID channels are L2CAP sockets we own ourselves; BlueZ may still
        # hand us an RFCOMM connection for the profile: close it.
        try:
            os.close(fd.take())
        except Exception:
            pass

    @dbus.service.method("org.bluez.Profile1", in_signature="o", out_signature="")
    def RequestDisconnection(self, device):
        pass


class Agent(dbus.service.Object):
    """org.bluez.Agent1 that accepts pairing only while pairing mode is on."""

    def __init__(self, bus, path, daemon):
        super().__init__(bus, path)
        self.daemon = daemon

    def _check(self, device, what):
        if self.daemon.pairing:
            log("agent: accept", what, device)
            return
        log("agent: reject", what, device, "(not in pairing mode)")
        raise Rejected("Not in pairing mode")

    @dbus.service.method("org.bluez.Agent1", in_signature="", out_signature="")
    def Release(self):
        pass

    @dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="s")
    def RequestPinCode(self, device):
        self._check(device, "pincode")
        return "0000"

    @dbus.service.method("org.bluez.Agent1", in_signature="os", out_signature="")
    def DisplayPinCode(self, device, pincode):
        self.daemon.show_passkey(str(pincode))

    @dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="u")
    def RequestPasskey(self, device):
        self._check(device, "passkey")
        return dbus.UInt32(0)

    @dbus.service.method("org.bluez.Agent1", in_signature="ouq", out_signature="")
    def DisplayPasskey(self, device, passkey, entered):
        self.daemon.show_passkey("%06d" % passkey)

    @dbus.service.method("org.bluez.Agent1", in_signature="ou", out_signature="")
    def RequestConfirmation(self, device, passkey):
        self.daemon.show_passkey("%06d" % passkey)
        self._check(device, "confirmation")

    @dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="")
    def RequestAuthorization(self, device):
        self._check(device, "authorization")

    @dbus.service.method("org.bluez.Agent1", in_signature="os", out_signature="")
    def AuthorizeService(self, device, uuid):
        if self.daemon.pairing or self.daemon.is_paired(str(device)):
            return
        raise Rejected("Unknown device")

    @dbus.service.method("org.bluez.Agent1", in_signature="", out_signature="")
    def Cancel(self):
        log("agent: pairing cancelled")
        self.daemon.show_passkey(None)


class Daemon:
    def __init__(self):
        dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
        self.bus = dbus.SystemBus()
        self.loop = GLib.MainLoop()
        self.adapter_path = None
        self.original_alias = None
        self.discoverable_timeout = None   # the system's own value, put back after pairing
        self.agent_registered = False
        self.pairing = False
        self.pairing_timer = None
        self.passkey = None
        self.error = None
        self.ctrl = None          # control channel socket
        self.intr = None          # interrupt channel socket
        self.host = None          # address of the connected PC
        self.pending = {}         # psm -> [addr, socket, hup watch, timer]: incoming
                                  # channel waiting for the host's other one
        self.connecting = None    # [addr, ctrl_sock, intr_sock, timer, {psm: watch}]
        self.last_reconnect = 0.0
        self.watches = {}         # "ctrl" / "intr" / "out" -> GLib source of the host link
        self.clients = {}         # fd -> (socket, watch)
        self.control = hidp.ControlState()
        self.outbox = hidp.Outbox()
        self.saved = self.load_state()

    # ------------------------------------------------------------ state
    def load_state(self):
        try:
            with open(STATE_FILE) as f:
                saved = json.load(f)
        except (OSError, ValueError):
            return {}
        return saved if isinstance(saved, dict) else {}

    def save_state(self):
        try:
            os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
            tmp = STATE_FILE + ".tmp"
            with open(tmp, "w") as f:
                json.dump(self.saved, f)
            os.replace(tmp, STATE_FILE)
        except OSError as e:
            log("state:", e)

    def state_name(self):
        # Pairing first: the app waits for "pairing" and then "connected"
        # (the new PC attaching ends pairing mode).
        if self.pairing:
            return "pairing"
        if self.intr and self.ctrl:
            return "connected"
        if self.connecting or self.pending:
            return "connecting"
        return "idle"

    def status(self):
        last = self.saved.get("last_host")
        return {
            "state": self.state_name(),
            "host": self.device_alias(self.host) if self.host else None,
            "addr": self.host,
            "last_host": self.device_alias(last) if last else None,
            "leds": self.control.leds,
            "passkey": self.passkey,
            "error": self.error,
            "adapter": self.adapter_alias(),
            "version": __version__,
        }

    def publish(self):
        msg = ipc.status(**self.status())
        for fd, (sock, _) in list(self.clients.items()):
            try:
                sock.send(msg)
            except BlockingIOError:
                pass            # the app is busy: it gets the next status
            except OSError:
                self.drop_client(fd)

    # ------------------------------------------------------------ BlueZ
    def find_adapter(self):
        om = dbus.Interface(self.bus.get_object(BLUEZ, "/"), "org.freedesktop.DBus.ObjectManager")
        for path, ifaces in om.GetManagedObjects().items():
            if "org.bluez.Adapter1" in ifaces:
                return str(path)
        raise RuntimeError("No Bluetooth adapter found")

    def adapter_props(self):
        return dbus.Interface(self.bus.get_object(BLUEZ, self.adapter_path),
                              "org.freedesktop.DBus.Properties")

    def set_adapter(self, name, value):
        try:
            self.adapter_props().Set("org.bluez.Adapter1", name, value)
        except dbus.DBusException as e:
            log("adapter %s:" % name, e)

    def adapter_get(self, name):
        try:
            return self.adapter_props().Get("org.bluez.Adapter1", name)
        except dbus.DBusException:
            return None

    def adapter_alias(self):
        alias = self.adapter_get("Alias")
        return str(alias) if alias is not None else None

    def device_prop(self, addr, name):
        try:
            props = dbus.Interface(self.bus.get_object(BLUEZ, device_path(self.adapter_path, addr)),
                                   "org.freedesktop.DBus.Properties")
            return props.Get("org.bluez.Device1", name)
        except dbus.DBusException:
            return None

    def device_alias(self, addr):
        alias = self.device_prop(addr, "Alias") if addr else None
        return str(alias) if alias else addr

    def is_paired(self, path_or_addr):
        if path_or_addr.startswith("/"):
            addr = path_or_addr.rsplit("dev_", 1)[-1].replace("_", ":")
        else:
            addr = path_or_addr
        return bool(self.device_prop(addr, "Paired"))

    def known_hosts(self):
        """PCs that paired with AirKeys in its pairing mode and connected.
        (Before this list existed only the last PC was remembered.)"""
        hosts = self.saved.get("hosts")
        if hosts is None:
            last = self.saved.get("last_host")
            hosts = [last] if last else []
        return hosts

    def is_known_host(self, addr):
        """Only PCs that paired through AirKeys' own pairing mode may open the
        keyboard channels. Paired (or even Trusted) alone is not enough: the
        system's own agent pairs headphones, phones using the speaker, etc.,
        and none of them should receive what is typed."""
        return addr in self.known_hosts() and self.is_paired(addr)

    def remember_host(self, addr):
        hosts = [h for h in self.known_hosts() if h != addr]
        self.saved["hosts"] = hosts + [addr]
        self.saved["last_host"] = addr

    def forget_host(self, addr):
        hosts = [h for h in self.known_hosts() if h != addr]
        self.saved["hosts"] = hosts
        if self.saved.get("last_host") == addr:
            # Fall back to the most recent PC still remembered, so "Reconnect"
            # and key presses keep working.
            if hosts:
                self.saved["last_host"] = hosts[-1]
            else:
                self.saved.pop("last_host", None)

    def trust(self, addr):
        try:
            props = dbus.Interface(self.bus.get_object(BLUEZ, device_path(self.adapter_path, addr)),
                                   "org.freedesktop.DBus.Properties")
            props.Set("org.bluez.Device1", "Trusted", True)
        except dbus.DBusException as e:
            log("trust:", e)

    def set_device_class(self):
        """Major class Peripheral (5), minor keyboard + pointing (0xC0), keeping
        the service bits BlueZ set. (btmgmt hangs without a terminal on this
        image, so the raw HCI command via hciconfig is used.)"""
        try:
            current = int(self.adapter_props().Get("org.bluez.Adapter1", "Class"))
        except dbus.DBusException:
            current = 0
        cls = (current & 0xFFE000) | 0x0005C0
        if cls == current:
            return
        hci = self.adapter_path.rsplit("/", 1)[-1]
        try:
            subprocess.run(["hciconfig", hci, "class", "0x%06x" % cls], capture_output=True,
                           stdin=subprocess.DEVNULL, timeout=5)
        except (OSError, subprocess.TimeoutExpired) as e:
            log("hciconfig class:", e)

    def setup_bluez(self):
        self.adapter_path = self.find_adapter()
        # 0.1.0 saved the alias but set DiscoverableTimeout to 0 (never) for
        # pairing and left it there.
        upgraded = "original_alias" in self.saved and "discoverable_timeout" not in self.saved
        alias = self.adapter_alias()
        if alias and alias != APP_NAME:
            self.saved["original_alias"] = alias      # the system's own name
        self.original_alias = self.saved.get("original_alias")
        timeout = self.adapter_get("DiscoverableTimeout")
        if timeout is not None:
            timeout = int(timeout)
            if upgraded and timeout == 0:
                timeout = BLUEZ_DISCOVERABLE_TIMEOUT
            # PAIRING_SECONDS may be our own, left by a run that died while pairing.
            if timeout != PAIRING_SECONDS or "discoverable_timeout" not in self.saved:
                self.saved["discoverable_timeout"] = timeout
        self.discoverable_timeout = self.saved.get("discoverable_timeout")
        self.save_state()
        self.set_adapter("Powered", dbus.Boolean(True))
        # Leave pairing mode cleanly, also when an earlier run died in the
        # middle of it (our alias, Pairable and DiscoverableTimeout go back).
        self.adapter_pairing(False)

        self.profile = Profile(self.bus, PROFILE_PATH)
        manager = dbus.Interface(self.bus.get_object(BLUEZ, "/org/bluez"), "org.bluez.ProfileManager1")
        manager.RegisterProfile(PROFILE_PATH, hidp.HID_UUID, {
            "Name": dbus.String(APP_NAME),
            "Role": dbus.String("server"),
            "ServiceRecord": dbus.String(hidp.sdp_record(APP_NAME)),
            "RequireAuthentication": dbus.Boolean(True),
            "RequireAuthorization": dbus.Boolean(False),
            "AutoConnect": dbus.Boolean(True),
        })

        # The agent is only registered while pairing mode is on, so the
        # system's own agent keeps handling every other pairing.
        self.agent = Agent(self.bus, AGENT_PATH, self)
        self.set_device_class()
        log("bluez ready on", self.adapter_path)

    def agent_manager(self):
        return dbus.Interface(self.bus.get_object(BLUEZ, "/org/bluez"), "org.bluez.AgentManager1")

    def register_agent(self, on):
        try:
            if on and not self.agent_registered:
                self.agent_manager().RegisterAgent(AGENT_PATH, "NoInputNoOutput")
                self.agent_manager().RequestDefaultAgent(AGENT_PATH)
                self.agent_registered = True
            elif not on and self.agent_registered:
                self.agent_registered = False
                self.agent_manager().UnregisterAgent(AGENT_PATH)
        except dbus.DBusException as e:
            log("agent:", e)

    def adapter_pairing(self, on):
        """Adapter settings (and agent) for pairing mode on or off."""
        if on:
            # The PC remembers the name it saw while pairing.
            self.set_adapter("Alias", dbus.String(APP_NAME))
            # Pairable is the system's setting (headphones, phones using the
            # speaker...): remember it, persisted in case we die, and give it
            # back when pairing ends. Who may type is decided by
            # is_known_host(), not by this flag.
            if "pairable_before" not in self.saved:
                current = self.adapter_get("Pairable")
                self.saved["pairable_before"] = True if current is None else bool(current)
                self.save_state()
            self.set_adapter("Pairable", dbus.Boolean(True))
            # A real timeout, not 0: BlueZ then ends discoverable mode itself
            # even if we die, and doesn't store it as on across restarts.
            # (Setting it again also restarts a running timeout.)
            self.set_adapter("DiscoverableTimeout", dbus.UInt32(PAIRING_SECONDS))
            self.set_adapter("Discoverable", dbus.Boolean(True))
            self.register_agent(True)
            self.set_device_class()
        else:
            self.set_adapter("Discoverable", dbus.Boolean(False))
            # Agent first: unregistering it makes bluetoothd re-derive
            # Pairable from the remaining agents; then put back the value the
            # system had before pairing mode.
            self.register_agent(False)
            if "pairable_before" in self.saved:
                self.set_adapter("Pairable", dbus.Boolean(self.saved.pop("pairable_before")))
                self.save_state()
            if self.discoverable_timeout is not None:
                self.set_adapter("DiscoverableTimeout", dbus.UInt32(self.discoverable_timeout))
            if self.original_alias and self.adapter_alias() == APP_NAME:
                self.set_adapter("Alias", dbus.String(self.original_alias))

    def teardown_bluez(self):
        self.adapter_pairing(False)
        try:
            dbus.Interface(self.bus.get_object(BLUEZ, "/org/bluez"),
                           "org.bluez.ProfileManager1").UnregisterProfile(PROFILE_PATH)
        except dbus.DBusException as e:
            log("teardown:", e)

    # ------------------------------------------------------------ pairing
    def set_pairing(self, on):
        if on:
            self.start_pairing()
            self.publish()
        elif self.pairing:
            self.end_pairing()
            self.publish()
            # Gave up or timed out: get back the PC that pairing mode let go of.
            # Forced: this is one deliberate event, so the anti-storm interval
            # must not delay it (the user's next key would be lost meanwhile).
            self.reconnect(force=True)
        else:
            self.publish()

    def start_pairing(self):
        if self.pairing_timer:
            GLib.source_remove(self.pairing_timer)
            self.pairing_timer = None
        self.pairing = True       # first, so nothing below starts a reconnect
        self.passkey = None
        # Let go of the current PC: it would refuse the new one as "busy", and
        # must not reconnect (ending pairing mode) in the middle of it.
        self.disconnect(publish=False)
        self.adapter_pairing(True)
        self.pairing_timer = GLib.timeout_add_seconds(PAIRING_SECONDS, self._pairing_expired)
        log("pairing mode on")

    def end_pairing(self):
        if self.pairing_timer:
            GLib.source_remove(self.pairing_timer)
            self.pairing_timer = None
        self.pairing = False
        self.passkey = None
        self.adapter_pairing(False)
        log("pairing mode off")

    def _pairing_expired(self):
        self.pairing_timer = None     # this timer ends here (returns False)
        log("pairing mode timed out")
        self.set_pairing(False)
        return False

    def show_passkey(self, passkey):
        self.passkey = passkey
        self.publish()

    # ------------------------------------------------------------ L2CAP
    def l2cap_socket(self):
        return socket.socket(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET, socket.BTPROTO_L2CAP)

    def listen(self, psm):
        s = self.l2cap_socket()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((BDADDR_ANY, psm))
        except OSError as e:
            if e.errno == errno.EADDRINUSE:
                self.error = "hid_busy"     # the app shows it translated
            raise
        s.listen(1)
        GLib.io_add_watch(s.fileno(), GLib.IO_IN, self._on_accept, s, psm)
        return s

    def _on_accept(self, fd, cond, server, psm):
        try:
            sock, (addr, _) = server.accept()
        except OSError as e:
            log("accept:", e)
            return True
        addr = addr.upper()
        log("incoming psm 0x%02x from %s" % (psm, addr))
        if self.host and addr != self.host:
            log("busy with", self.host, "- refusing", addr)
            sock.close()
            return True
        if not (self.pairing or self.is_known_host(addr)):
            log("refusing unknown", addr)
            sock.close()
            return True
        self.cancel_connecting()
        self.add_pending(psm, addr, sock)
        if hidp.PSM_CONTROL in self.pending and hidp.PSM_INTERRUPT in self.pending:
            # add_pending() keeps one host only, so both are from addr.
            ctrl = self.take_pending(hidp.PSM_CONTROL)
            intr = self.take_pending(hidp.PSM_INTERRUPT)
            self.attach(addr, ctrl, intr)
        else:
            self.publish()
        return True

    def add_pending(self, psm, addr, sock):
        """Hold an incoming channel until the host opens the other one. One
        left alone (the link dropped, or the host gave up after colliding
        with our own connect) is closed when it hangs up or after
        PENDING_TIMEOUT, so it can't block reconnects for good."""
        self.drop_pending(psm)
        for other in [p for p, entry in self.pending.items() if entry[0] != addr]:
            self.drop_pending(other)      # another host's half: the newest wins
        watch = GLib.io_add_watch(sock.fileno(), GLib.IO_HUP | GLib.IO_ERR,
                                  self._on_pending_lost, psm, sock)
        timer = GLib.timeout_add_seconds(PENDING_TIMEOUT, self._on_pending_timeout, psm, sock)
        self.pending[psm] = [addr, sock, watch, timer]

    def take_pending(self, psm):
        """Remove a pending channel and return its (still open) socket."""
        _, sock, watch, timer = self.pending.pop(psm)
        for source in (watch, timer):
            if source:
                GLib.source_remove(source)
        return sock

    def drop_pending(self, psm):
        if psm in self.pending:
            self.take_pending(psm).close()

    def clear_pending(self):
        for psm in list(self.pending):
            self.drop_pending(psm)

    def _on_pending_lost(self, fd, cond, psm, sock):
        return self._expire_pending(psm, sock, 2, "hung up")

    def _on_pending_timeout(self, psm, sock):
        return self._expire_pending(psm, sock, 3, "timed out")

    def _expire_pending(self, psm, sock, slot, why):
        entry = self.pending.get(psm)
        if entry and entry[1] is sock:
            entry[slot] = None            # this source ends here (returns False)
            log("incoming psm 0x%02x from %s %s" % (psm, entry[0], why))
            self.drop_pending(psm)
            self.publish()
        return False

    def attach(self, addr, ctrl, intr):
        self.detach(publish=False)
        self.ctrl, self.intr, self.host = ctrl, intr, addr
        for s in (ctrl, intr):
            # Never block the main loop on a stalled link: reports that don't
            # fit wait in self.outbox (see send_report).
            s.setblocking(False)
        self.control = hidp.ControlState()
        self.outbox.clear()
        self.watches["ctrl"] = GLib.io_add_watch(ctrl.fileno(), GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR,
                                                 self._on_ctrl)
        self.watches["intr"] = GLib.io_add_watch(intr.fileno(), GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR,
                                                 self._on_intr)
        self.trust(addr)
        self.remember_host(addr)
        self.save_state()
        self.error = None
        if self.pairing:
            self.end_pairing()        # this is the new PC
        log("connected to", addr, self.device_alias(addr))
        self.publish()

    def detach(self, publish=True):
        for key in ("ctrl", "intr", "out"):
            w = self.watches.pop(key, None)
            if w:
                GLib.source_remove(w)
        # Interrupt channel first, then control, as the HID spec orders.
        for s in (self.intr, self.ctrl):
            if s:
                try:
                    s.close()
                except OSError:
                    pass
        was = self.host
        self.ctrl = self.intr = self.host = None
        self.outbox.clear()
        self.control.clear_reports()      # the PC let go of everything with the link
        if was:
            log("disconnected from", was)
        if publish:
            self.publish()

    def disconnect(self, publish=True):
        """Drop the PC and any connection being set up, in either direction."""
        self.cancel_connecting()
        self.clear_pending()
        self.detach(publish=publish)

    @staticmethod
    def _read(sock, cond):
        """A message, b"" when the channel is gone, None when nothing to read.
        Data that came with a hang-up (e.g. an unplug) is still read first."""
        if not cond & GLib.IO_IN:
            return b""
        try:
            return sock.recv(1024)
        except BlockingIOError:
            return b"" if cond & (GLib.IO_HUP | GLib.IO_ERR) else None
        except OSError:
            return b""

    def _on_ctrl(self, fd, cond):
        msg = self._read(self.ctrl, cond)
        if msg is None:
            return True
        if not msg:
            self.watches.pop("ctrl", None)    # this watch ends here (returns False)
            self.detach()
            return False
        reply = self.control.handle_control(msg)
        if reply:
            try:
                self.ctrl.send(reply)
            except OSError as e:
                log("ctrl send:", e)
        if self.control.unplugged:
            addr = self.host
            log("virtual cable unplug from", addr)
            self.watches.pop("ctrl", None)
            self.detach()
            self.forget(addr)
            return False
        self.publish()
        return True

    def _on_intr(self, fd, cond):
        msg = self._read(self.intr, cond)
        if msg is None:
            return True
        if not msg:
            self.watches.pop("intr", None)    # this watch ends here (returns False)
            self.detach()
            return False
        if msg[0] == 0xA2 and self.control.handle_output(msg):
            self.publish()
        return True

    # ------------------------------------------------- reconnect to the PC
    def reconnect(self, force=False):
        addr = self.saved.get("last_host")
        # Not while pairing: the old PC would end pairing mode by attaching.
        if not addr or self.pairing or self.host or self.connecting or self.pending:
            return
        now = time.monotonic()
        if not force and now - self.last_reconnect < RECONNECT_MIN_INTERVAL:
            return
        self.last_reconnect = now
        if not self.is_paired(addr):
            log("last host", addr, "is no longer paired")
            return
        log("reconnecting to", addr)
        ctrl = self.l2cap_socket()
        ctrl.setblocking(False)
        timer = GLib.timeout_add_seconds(CONNECT_TIMEOUT, self._connect_timeout)
        self.connecting = [addr, ctrl, None, timer, {}]
        self._start_connect(ctrl, addr, hidp.PSM_CONTROL)
        self.publish()

    def _start_connect(self, sock, addr, psm):
        err = sock.connect_ex((addr, psm))
        if err not in (0, errno.EINPROGRESS, errno.EAGAIN):
            log("connect psm 0x%02x: %s" % (psm, os.strerror(err)))
            self.cancel_connecting()
            self.publish()
            return
        self.connecting[4][psm] = GLib.io_add_watch(sock.fileno(), GLib.IO_OUT | GLib.IO_HUP | GLib.IO_ERR,
                                                    self._on_connected, sock, psm)

    def _on_connected(self, fd, cond, sock, psm):
        if not self.connecting or sock not in self.connecting[1:3]:
            return False
        # This watch ends here (returns False): forget it, so cancel_connecting()
        # never removes a source GLib has already destroyed.
        self.connecting[4].pop(psm, None)
        err = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
        if err:
            log("connect psm 0x%02x failed: %s" % (psm, os.strerror(err)))
            self.cancel_connecting()
            self.publish()
            return False
        addr = self.connecting[0]
        if psm == hidp.PSM_CONTROL:
            intr = self.l2cap_socket()
            intr.setblocking(False)
            self.connecting[2] = intr
            self._start_connect(intr, addr, hidp.PSM_INTERRUPT)
        else:
            _, ctrl, intr, timer, _ = self.connecting
            GLib.source_remove(timer)
            self.connecting = None
            self.attach(addr, ctrl, intr)
        return False

    def _connect_timeout(self):
        log("reconnect timed out")
        if self.connecting:
            self.connecting[3] = None     # this timer ends here (returns False)
        self.cancel_connecting()
        self.publish()
        return False

    def cancel_connecting(self):
        if not self.connecting:
            return
        _, ctrl, intr, timer, watches = self.connecting
        self.connecting = None
        if timer:
            GLib.source_remove(timer)
        for w in watches.values():
            GLib.source_remove(w)
        for s in (ctrl, intr):
            if s:
                s.close()

    def forget(self, addr):
        if not addr:
            return
        unplugged = False
        if self.host == addr:
            # Virtual cable unplug (the SDP record says HIDVirtualCable): the
            # PC drops its pairing too, so pairing again later just works.
            try:
                self.ctrl.send(hidp.VIRTUAL_CABLE_UNPLUG_MSG)
                unplugged = True
            except OSError as e:
                log("unplug:", e)
            self.detach(publish=False)
        if self.connecting and self.connecting[0] == addr:
            self.cancel_connecting()
        for psm in [p for p, entry in self.pending.items() if entry[0] == addr]:
            self.drop_pending(psm)
        self.forget_host(addr)
        self.save_state()
        if unplugged:
            # Removing the device drops the link: give the unplug time to go out.
            GLib.timeout_add(UNPLUG_GRACE_MS, self._remove_device, addr)
        else:
            self._remove_device(addr)
        self.publish()

    def _remove_device(self, addr):
        try:
            adapter = dbus.Interface(self.bus.get_object(BLUEZ, self.adapter_path), "org.bluez.Adapter1")
            adapter.RemoveDevice(device_path(self.adapter_path, addr))
            log("removed", addr)
        except dbus.DBusException as e:
            log("remove device:", e)
        return False

    # ------------------------------------------------------------ reports
    def send_report(self, report_id, payload):
        if not self.intr:
            self.reconnect()          # a key press brings the PC back
            return
        self.control.current[report_id] = bytes(payload)
        self.outbox.put(report_id, payload)
        if "out" not in self.watches:     # else already waiting for room
            self.flush_reports()

    def flush_reports(self, woken=False):
        """Send queued reports without blocking. When the socket is full, wait
        until it has room (IO_OUT) and send the rest then: a stalled link never
        stalls the main loop, and no keyboard/consumer state is dropped."""
        sent = 0
        while self.intr and self.outbox:
            rid, payload = self.outbox.peek()
            try:
                self.intr.send(hidp.input_message(rid, payload))
            except BlockingIOError:
                if woken and not sent:
                    # Poll said writable but nothing fit (the link is busy,
                    # e.g. changing keys): retry shortly instead of spinning.
                    self.watches["out"] = GLib.timeout_add(RETRY_MS, self._on_retry)
                else:
                    self.watches["out"] = GLib.io_add_watch(self.intr.fileno(), GLib.IO_OUT,
                                                            self._on_writable)
                return
            except OSError as e:
                log("send:", e)
                if e.errno in DEAD_ERRNOS:
                    self.detach()
                    return
            self.outbox.pop()         # sent (or refused for good: don't retry it)
            sent += 1

    def _on_writable(self, fd, cond):
        self.watches.pop("out", None)     # this watch ends here (returns False)
        self.flush_reports(woken=True)
        return False

    def _on_retry(self):
        self.watches.pop("out", None)     # this timer ends here (returns False)
        self.flush_reports()
        return False

    def release_everything(self):
        if not self.intr:
            # The PC let go of everything when the link went: don't page it
            # (or wake it up) just to say so.
            self.control.clear_reports()
            return
        for rid, size in hidp.REPORT_SIZES.items():
            if any(self.control.current.get(rid, b"")):
                self.send_report(rid, bytes(size))

    # ------------------------------------------------------- app socket
    def serve(self):
        path = ipc.SOCKET_PATH
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        s.bind(path)
        try:
            # Only members of "input" (who can read the keyboard anyway) may
            # send keystrokes to the PC. The service user has "input" as a
            # supplementary group, so it may chgrp to it.
            gid = grp.getgrnam("input").gr_gid
            os.chown(path, -1, gid)
            os.chown(os.path.dirname(path), -1, gid)
            os.chmod(os.path.dirname(path), 0o750)
        except (KeyError, OSError) as e:
            log("socket group:", e)
        os.chmod(path, 0o660)
        s.listen(4)
        GLib.io_add_watch(s.fileno(), GLib.IO_IN, self._on_client, s)
        self.server = s

    def _on_client(self, fd, cond, server):
        try:
            sock, _ = server.accept()
        except OSError as e:
            log("accept app:", e)
            return True
        sock.setblocking(False)
        watch = GLib.io_add_watch(sock.fileno(), GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR,
                                  self._on_client_msg, sock)
        self.clients[sock.fileno()] = (sock, watch)
        try:
            sock.send(ipc.status(**self.status()))
        except OSError:
            pass
        self.reconnect()
        return True

    def drop_client(self, fd):
        entry = self.clients.pop(fd, None)
        if entry:
            sock, watch = entry
            # Remove the watch before closing: one left on a closed fd makes
            # poll() spin on POLLNVAL (and would watch a reused fd number).
            GLib.source_remove(watch)
            sock.close()
        if not self.clients:
            # The app went away (closed or crashed): never leave keys held.
            self.release_everything()

    def _on_client_msg(self, fd, cond, sock):
        entry = self.clients.get(fd)
        if not entry or entry[0] is not sock:
            return False
        while True:
            try:
                msg = sock.recv(4096)
            except BlockingIOError:
                return True
            except OSError:
                msg = b""
            if not msg:
                self.drop_client(fd)
                return False
            self.handle_client(msg)
            if self.clients.get(fd, (None,))[0] is not sock:
                return False          # dropped meanwhile (a status send failed)

    def handle_client(self, msg):
        kind = msg[:1]
        if kind == b"K" and len(msg) == 9:
            self.send_report(hidp.REPORT_KEYBOARD, msg[1:])
        elif kind == b"M" and len(msg) == 6:
            self.send_report(hidp.REPORT_MOUSE, msg[1:])
        elif kind == b"C" and len(msg) == 3:
            self.send_report(hidp.REPORT_CONSUMER, msg[1:])
        elif kind == b"J":
            cmd = ipc.decode_json(msg)
            if not isinstance(cmd, dict):
                return
            name = cmd.get("cmd")
            if name == "pair":
                self.set_pairing(bool(cmd.get("on", True)))
            elif name == "connect":
                self.reconnect(force=True)
            elif name == "disconnect":
                self.disconnect()
            elif name == "forget":
                self.forget(self.host or self.saved.get("last_host"))
            elif name == "status":
                self.publish()

    # ------------------------------------------------------------ main
    def run(self):
        log("%s daemon %s starting" % (APP_NAME, __version__))
        self.setup_bluez()
        try:
            self.listen(hidp.PSM_CONTROL)
            self.listen(hidp.PSM_INTERRUPT)
        except OSError as e:
            log("cannot listen on HID PSMs:", e)
        self.serve()
        GLib.unix_signal_add(GLib.PRIORITY_HIGH, signal.SIGTERM, self.stop)
        GLib.unix_signal_add(GLib.PRIORITY_HIGH, signal.SIGINT, self.stop)
        GLib.timeout_add_seconds(2, lambda: self.reconnect() or False)
        self.loop.run()

    def stop(self):
        log("stopping")
        self.release_everything()
        if self.pairing_timer:
            GLib.source_remove(self.pairing_timer)
            self.pairing_timer = None
        self.pairing = False
        self.disconnect(publish=False)
        self.teardown_bluez()
        try:
            os.unlink(ipc.SOCKET_PATH)
        except OSError:
            pass
        self.loop.quit()
        return False


def main():
    try:
        Daemon().run()
    except dbus.DBusException as e:
        log("D-Bus error:", e)
        sys.exit(1)


if __name__ == "__main__":
    main()
