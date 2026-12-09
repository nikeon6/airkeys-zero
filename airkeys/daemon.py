"""airkeysd: the Bluetooth HID service (systemd, unprivileged "airkeys-zero" user).

Registers a Bluetooth Classic HID (keyboard + mouse + media keys) SDP record
with BlueZ, a pairing agent, and listens on the HID L2CAP channels. The screen
app sends ready-made HID reports over a Unix socket (see ipc.py); this daemon
forwards them to the connected PC.

bluetoothd has its own "input" plugin for the same HID UUID and L2CAP PSMs. A
PC gets to airkeysd all the same if airkeysd opened its channels first, which
its unit sees to (see "our channels first" below). Where that is not so, the
plugin has to be turned off: the app asks the user first and applies it with
airkeys-zero-bluetooth (see btsetup.py). Until then, and whenever bluetoothd is
missing or restarting, or Bluetooth is turned off, airkeysd keeps running and
serving the app: it reports why PCs cannot connect and sets itself up again
when Bluetooth comes back.

It also notices when the Bluetooth controller itself stops answering (a raw
HCI probe, see probe_controller), also while a PC is connected: it then drops
that PC's dead link, stops paging PCs and reports it, and the app restarts the
chip (airkeys-zero-bluetooth reset-controller), by itself or when the user
asks.
"""

import collections
import errno
import fcntl
import grp
import json
import math
import os
import re
import signal
import socket
import subprocess
import sys
import time

import dbus
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

from . import APP_NAME, __version__, btcoex, hidp, ipc
from .keymap import DEFAULT_SYSTEM, SYSTEMS

BLUEZ = "org.bluez"
DEVICE_IFACE = "org.bluez.Device1"
PROFILE_PATH = "/org/airkeys/hid"
# What our SDP record is registered as while bluetoothd's input plugin has the
# HID UUID. Between BlueZ and airkeysd only: the record itself is the same.
PRIVATE_UUID = "6b7c1f0e-5d0a-4f7b-9c55-41697254a001"
CHANNELS = (hidp.PSM_CONTROL, hidp.PSM_INTERRUPT)
AGENT_PATH = "/org/airkeys/agent"
STATE_FILE = os.environ.get("AIRKEYS_STATE", "/var/lib/airkeys-zero/state.json")
PAIRING_SECONDS = 180
CONNECT_TIMEOUT = 8
RECONNECT_MIN_INTERVAL = 6
PENDING_TIMEOUT = 5          # s for the host to open its second HID channel
UNPLUG_GRACE_MS = 500        # let VIRTUAL_CABLE_UNPLUG reach the PC before unpairing
RETRY_MS = 20                # retry when poll says writable but nothing fits
BLUEZ_DISCOVERABLE_TIMEOUT = 180   # BlueZ's own default
BLUEZ_SETTLE_SECONDS = 1     # after bluetoothd or an adapter appears, before setting up
BLUEZ_RETRY_SECONDS = 30     # fallback retry while Bluetooth is not usable
RECONNECT_DELAY = 2          # s after Bluetooth is ready, before paging the last PC
WANTED_SECONDS = 20          # s at most that a device the user chose keeps the others out
LET_GO_SECONDS = 20          # s that a device the user disconnected is kept out (see hang_up)
# A new device that paired but did not open its keyboard channels (see "the new
# device" below).
OPEN_WAIT = 4                # s it has to open them itself (Windows does at once)
OPEN_RETRY = 6               # s between our calls
OPEN_FAILURES = 2            # failed calls before the app is told (PAIR_NO_KEYBOARD)
OPEN_STAGES = (ipc.PAIR_PAIRED, ipc.PAIR_OPENING, ipc.PAIR_NO_KEYBOARD)
# How BlueZ's "Icon" begins for what a keyboard is not for (a TV is "audio-card"
# too). The system may pair one by itself while pairing mode is on.
ACCESSORY_ICONS = ("audio-", "input-", "camera-", "printer", "scanner")
# The "error" airkeysd reports while something else owns the HID UUID or
# channels, normally bluetoothd's input plugin before the Bluetooth setup.
# Every app version (0.1.x too) shows it translated, and the app's own probe
# of bluetoothd then says "Bluetooth setup needed".
SETUP_NEEDED = "hid_busy"
# The "error" while the HID channels cannot be opened for another reason
# (e.g. the unit's CAP_NET_BIND_SERVICE removed, or no Bluetooth sockets in
# the kernel): the setup does not fix that, but the app says why a key press
# reaches no PC instead of "press any key". 0.1.x apps show the code as is.
CHANNELS_FAILED = "hid_listen"
# The "error" while the Bluetooth controller (the chip) answers no HCI command.
# Seen on a CardputerZero (BCM4343A2 on a UART) on PC links that had been up
# for a while, at times noticed only when a package install restarted airkeysd:
# bluetoothd and airkeysd kept running, but nothing reached the PC and no PC
# could connect until the chip was reset (what the freezes had in common: see
# "is the controller alive?" below). The app does that (by itself first, see
# App.chip_tick); apps older than 0.2.1 show the code as is.
CONTROLLER_STUCK = "bt_stuck"
# The "error" while the Bluetooth radio is off: blocked (rfkill, as Gh0st OS
# boots until its Settings turn Bluetooth on) or powered down by the user.
# Everything else is set up, but no PC can see or reach us. Only the user
# turns it on again (see radio_changed); apps older than 0.3.1 show the code
# as is. After SETUP_NEEDED: with this code the Bluetooth setup is done.
RADIO_OFF = "bt_off"
# The controller probe (see probe_controller).
PROBE_AFTER_READY = 5        # s after Bluetooth is ready, before the first probe
PROBE_REPLY_MS = 3000        # how long a probe waits for the controller's answer
PROBE_MIN_INTERVAL = 10      # s between probes, the confirming second one aside
PROBE_STRIKES = 2            # probes in a row without an answer: stuck
CONNECTED_PROBE_INTERVAL = 60   # s between probes while a PC is connected (_on_link_watchdog)
ACTIVE_PROBE_AGE = 10        # s: input for the PC probes unless an answer is this recent
                             # (probe_on_input)
# D-Bus errors of a call that timed out (bluetoothd itself not answering).
TIMEOUT_ERRORS = {"org.freedesktop.DBus.Error.NoReply", "org.freedesktop.DBus.Error.Timeout",
                  "org.freedesktop.DBus.Error.TimedOut"}

# Mouse-link knobs (CONTRIBUTING.md): environment variables, e.g. from a
# systemd drop-in; 0 turns one off.
MOUSE_MIN_MS_MAX = 1000      # AIRKEYS_MOUSE_MIN_MS: ms between mouse-motion reports
QOS_US_MAX = 1000000         # AIRKEYS_QOS_US: HCI QoS latency in microseconds
# On by default since the on-device A/B test of 2026-12-03 (Windows PC, 60 s of
# 80 Hz motion per run): without QoS the PC's cursor stalled more than 50 ms
# 93 and 11 times (controller latency up to 165-252 ms); with a 10 ms latency
# target, 0 and 0 times (max 47-52 ms), at the full report rate. Merging motion
# (AIRKEYS_MOUSE_MIN_MS=25) also helped but halved the rate, so it stays off.
# The Bluetooth chip freezes without QoS too, so QoS is not their cause: in a
# 4-hour test on an idle link it froze once in the 2 h with QoS and once in
# the 2 h without (see "is the controller alive?" below).
QOS_US_DEFAULT = 10000
MOUSE_MIN_MS_DEFAULT = 0
QOS_DELAY_MS = 1000          # after a PC's HID channels are up, before asking for QoS
QOS_REPLY_MS = 3000          # how long to wait for the controller's answer

# Typing for the app (voice dictation, ipc.typing): one report at a time,
# each only once the HID outbox is empty, so a long phrase never fills it (past
# its limit the outbox keeps only the latest state and letters would be lost).
# 12 ms per report kept up on the device with the link's 10 ms QoS grant
# (about 35-40 characters a second); while the link is busy (the last report
# still waits for room) the interval doubles up to TYPE_MAX_INTERVAL_MS and
# then halves back, report by report.
TYPE_INTERVAL_MS = 12
TYPE_MAX_INTERVAL_MS = 96
TYPE_QUEUE_MAX = 4000        # reports queued at once; a batch past it is refused
FEATURES = (ipc.FEATURE_TYPE, ipc.FEATURE_DEVICES)   # the status' "features" (see ipc.py)
EVENT_RETRY_MS = 50          # an app too busy to take an event gets it again
EVENT_BACKLOG_MAX = 64       # events kept for busy apps (the oldest go first)

# Send errors that mean the HID link is gone.
DEAD_ERRNOS = {errno.ENOTCONN, errno.ECONNRESET, errno.EPIPE, errno.ETIMEDOUT,
               errno.ECONNABORTED, errno.EHOSTDOWN, errno.EHOSTUNREACH, errno.EBADF}

# Connect errors that mean nobody answered (page timeout, link lost, no route,
# adapter down). Any other one came from a device that is there.
AWAY_ERRNOS = {errno.EHOSTDOWN, errno.EHOSTUNREACH, errno.ETIMEDOUT, errno.ENETDOWN,
               errno.ENETUNREACH}
# Those that mean the two sides no longer have the same pairing: the PC has none
# (HCI "PIN or Key Missing"), or another one ("Authentication Failure"). (Not
# every system the tests run on has errno.EBADE.)
KEY_ERRNOS = {errno.EACCES, getattr(errno, "EBADE", 52)}

BDADDR_ANY = "00:00:00:00:00:00"
NOT_PERMITTED = "org.bluez.Error.NotPermitted"
NO_OWNER = "org.freedesktop.DBus.Error.NameHasNoOwner"
ALREADY_EXISTS = "org.bluez.Error.AlreadyExists"


def log(*args):
    print(*args, flush=True)


def device_path(adapter_path, addr):
    return "%s/dev_%s" % (adapter_path, addr.upper().replace(":", "_"))


def path_addr(path):
    """Bluetooth address of a BlueZ device object path (.../dev_AA_BB_...)."""
    return str(path).rsplit("dev_", 1)[-1].replace("_", ":").upper()


def is_addr(text):
    """Is it a Bluetooth address, written as BlueZ writes them?"""
    return isinstance(text, str) and bool(re.fullmatch("[0-9A-F]{2}(:[0-9A-F]{2}){5}", text))


def hci_index(adapter_path):
    """Kernel device index of a BlueZ adapter path (/org/bluez/hci0 -> 0)."""
    m = re.search(r"/hci(\d+)$", str(adapter_path or ""))
    if not m:
        raise ValueError("no Bluetooth adapter index in %r" % (adapter_path,))
    return int(m.group(1))


def dbus_error_name(exc):
    """The D-Bus error name of an exception (None if it is not one)."""
    get = getattr(exc, "get_dbus_name", None)
    return get() if callable(get) else None


def bluez_problem(exc):
    """Why setting up Bluetooth failed: (code for the app's "error" or None,
    text for the log). An owner of the HID UUID or channels has a code (the
    user must do the Bluetooth setup), and so does a HID channel that cannot
    be opened at all (an OSError: only listen() raises one here), so the app
    can say why no PC connects. bluetoothd or the adapter missing fixes
    itself, and the app has its own probe for it."""
    text = str(exc) or type(exc).__name__
    if dbus_error_name(exc) == NOT_PERMITTED or "already registered" in text:
        return SETUP_NEEDED, ("the HID profile is taken, normally by bluetoothd's input plugin "
                              "until the Bluetooth setup is done (%s)" % text)
    if isinstance(exc, OSError) and exc.errno == errno.EADDRINUSE:
        return SETUP_NEEDED, "the HID channels (L2CAP PSM 17/19) are taken (%s)" % text
    if isinstance(exc, OSError):
        return CHANNELS_FAILED, "cannot open the HID channels (L2CAP PSM 17/19): %s" % text
    return None, text


def call_timed_out(exc):
    """Did a BlueZ call fail the way it does when the controller under
    bluetoothd stops answering? A D-Bus timeout, or bluetoothd's own "Failed"
    carrying the kernel's verdict: "Timeout", or "Authentication Failed",
    which is what the stuck BCM4343A2 gave. Only a hint: a probe decides."""
    name = dbus_error_name(exc)
    if name in TIMEOUT_ERRORS:
        return True
    text = str(exc).lower()
    return name == "org.bluez.Error.Failed" and any(
        word in text for word in ("timeout", "timed out", "authentication failed"))


def notify(text, fds=()):
    """sd_notify(3): tell systemd, and give it descriptors to keep."""
    path = os.environ.get("NOTIFY_SOCKET")
    if not path:
        return                            # not started by systemd
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.connect("\0" + path[1:] if path.startswith("@") else path)
            if fds:
                socket.send_fds(s, [text.encode()], fds)
            else:
                s.send(text.encode())
    except OSError as e:
        log("telling systemd:", e)


def kept_channels(environ=None):
    """{psm: listening socket}: what systemd kept for us (see are_first)."""
    environ = os.environ if environ is None else environ
    if environ.pop("LISTEN_PID", None) != str(os.getpid()):     # (only once: then they are ours)
        return {}
    kept = {}
    for fd in range(3, 3 + env_int(environ, "LISTEN_FDS", 16)):
        s = socket.socket(fileno=fd)
        s.set_inheritable(False)          # not for the programs we run
        kept[s.getsockname()[1]] = s
    return kept


def env_int(environ, name, limit, default=0):
    """A knob from the environment: a whole number from 0 (off) to limit, or
    default when unset. Anything else is said in the log and ignored (the
    default stays), so a typo in a drop-in never changes behaviour silently."""
    raw = environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw, 10)
    except ValueError:
        value = -1
    if not 0 <= value <= limit:
        log("%s=%r ignored: it takes a whole number from 0 (off) to %d; using %d"
            % (name, raw, limit, default))
        return default
    return value


class Rejected(dbus.DBusException):
    _dbus_error_name = "org.bluez.Error.Rejected"


class Profile(dbus.service.Object):
    """org.bluez.Profile1: only here to publish the SDP record."""

    def __init__(self, bus, path, daemon=None):
        super().__init__(bus, path)
        self.daemon = daemon

    @dbus.service.method("org.bluez.Profile1", in_signature="", out_signature="")
    def Release(self):
        # bluetoothd releases every profile when it shuts down.
        log("profile released")
        if self.daemon:
            self.daemon.profile_released()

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
    """org.bluez.Agent1 that accepts pairing only while pairing mode is on (it is
    registered only then). Most devices pair without a question to it, see
    Daemon.device_seen."""

    def __init__(self, bus, path, daemon):
        super().__init__(bus, path)
        self.daemon = daemon

    def _check(self, device, what):
        if self.daemon.pairing:
            log("agent: accept", what, device)
            self.daemon.pair_accepted(path_addr(device))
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
    def __init__(self, environ=None):
        environ = os.environ if environ is None else environ
        dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
        self.bus = dbus.SystemBus()
        self.loop = GLib.MainLoop()
        self.clock = time.monotonic
        # Bluetooth comes and goes (see bring_up): what is set up for the
        # running bluetoothd.
        self.ready = False            # all of it: PCs can connect
        self.adapter_ready = False    # adapter found and set up
        self.profile_registered = False
        self.servers = {}             # psm -> listening L2CAP socket (outlives bluetoothd)
        self.first = False            # they are older than bluetoothd's own (see are_first)
        self.server_watches = []
        self.opened_under = None      # bluetoothd's bus address when they were opened
        self.beside_input = False     # registered as PRIVATE_UUID: its input plugin is there
        self.bluez_timer = None       # next set-up attempt
        self.problem = None           # why Bluetooth is not usable, as last logged
        self.profile = self.agent = None
        self.adapter_path = None
        self.radio_off = False        # Bluetooth turned off (see RADIO_OFF)
        self.radio_timer = None       # it was turned off or on: read it once that has settled
        self.radio_cut = False        # it was off since then, even if it is on again by now
        self.original_alias = None
        self.discoverable_timeout = None   # the system's own value, put back after pairing
        self.agent_registered = False
        self.pairing = False
        self.pairing_timer = None
        self.pair_system = DEFAULT_SYSTEM  # system the user chose for the new PC
        self.pair_addrs = set()           # devices that paired in pairing mode (or were let to)
        self.paired_now = set()           # every device that paired in this window (see attach)
        self.paired_known = set()         # devices whose pairing is no news in pairing mode
        self.pair_watch = None            # [hci socket, watch, timer, hidp.PairWatch] while pairing
        # The new device (see "the new device" below).
        self.pair_dropped = set()         # devices let go of when pairing mode began, and those
                                          # with no good pairing: not wanted unless they pair again
        self.pair_info = None             # {"stage", "addr"}: ipc.py's "pair_info"
        self.pair_adopted = False         # that device had paired before this window
        self.open_timer = None            # our next call to its keyboard channels
        self.open_fails = 0
        self.unopened = set()             # paired in pairing mode, keyboard channels never open yet
        # The connection that was asked for and goes on (see want):
        # [addr, timer, others are refused, the app is told if it fails]
        self.wanted = None
        self.connect_failed = None        # {"addr", "why"}: ipc.py's "connect_failed"
        # The user disconnected (see hang_up).
        self.let_go = False               # nobody is called until they ask: ipc.py's "let_go"
        self.let_go_hosts = set()         # kept out for LET_GO_SECONDS
        self.let_go_timer = None
        self.names = {}                   # addr -> BlueZ's name for it (see device_name)
        self.passkey = None
        self.error = None
        self.ctrl = None          # control channel socket
        self.intr = None          # interrupt channel socket
        self.host = None          # address of the connected PC
        self.pending = {}         # psm -> [addr, socket, hup watch, timer]: incoming
                                  # channel waiting for the host's other one
        self.connecting = None    # [addr, ctrl_sock, intr_sock, timer, {psm: watch}]
        self.last_reconnect = 0.0
        self.watches = {}         # "ctrl" / "intr" / "out" / "mouse" / "qos" / "watchdog" /
                                  # "input_check" -> GLib source of the host link
                                  # (removed with it)
        self.clients = {}         # fd -> (socket, watch)
        self.control = hidp.ControlState()
        # Mouse-link tuning: QoS on by default, motion merging off (see QOS_US_DEFAULT).
        self.mouse_min_ms = env_int(environ, "AIRKEYS_MOUSE_MIN_MS", MOUSE_MIN_MS_MAX,
                                    MOUSE_MIN_MS_DEFAULT)
        self.qos_us = env_int(environ, "AIRKEYS_QOS_US", QOS_US_MAX, QOS_US_DEFAULT)
        self.mouse = hidp.MouseCoalescer(self.mouse_min_ms / 1000.0) if self.mouse_min_ms else None
        self.outbox = hidp.Outbox(add_motion=self.mouse is not None)
        self.qos = None           # [hci socket, watch, timer, addr, handle] awaiting the answer
        self.qos_logged = set()   # QoS failures already logged
        # Is the controller alive? (see probe_controller)
        self.probe = None         # [hci socket, watch, timer, why] awaiting the answer
        self.probe_timer = None   # the probe due later: Bluetooth just ready, or a hint held back
        self.probe_last = None    # clock time of the last probe (the rate limit)
        self.probe_answer_at = None   # clock time of the last answer (see probe_on_input)
        self.input_at = None          # clock time of the last input for the PC (same)
        self.probe_misses = 0     # probes in a row the controller did not answer
        self.stuck = False        # PROBE_STRIKES of them: no paging or pairing until it answers
        self.probe_logged = set() # probe notes already logged
        # A test knob (CONTRIBUTING.md): the controller's answers are ignored,
        # so a healthy chip is taken as stuck and the app's restart can be
        # tried on a device (the real freeze cannot be caused at will).
        self.fake_stuck = env_int(environ, "AIRKEYS_FAKE_STUCK", 1)
        # Typing for the app (see TYPE_INTERVAL_MS and type_batch).
        self.typing = collections.deque()  # [batch id, reports, reports moved]
        self.type_queued = 0      # reports in self.typing not moved yet
        self.type_owner = None    # client fd whose batches these are
        self.type_host = None     # the PC they are for
        self.type_timer = None
        self.type_interval = TYPE_INTERVAL_MS
        self.type_logged = False  # a malformed T message was logged
        self.events_waiting = collections.deque()   # (fd, message) for busy apps
        self.event_timer = None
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
        current = self.host or last
        return {
            "state": self.state_name(),
            "host": self.device_name(self.host) if self.host else None,
            "addr": self.host,
            "last_host": self.device_name(last) if last else None,
            # The connected (or else last) PC's system: what the app types for.
            "system": self.pc_system(current) if current else None,
            "pcs": len(self.known_hosts()),
            "leds": self.control.leds,
            "passkey": self.passkey,
            # A stuck controller first: whatever else is wrong, nothing works
            # until the chip answers again.
            "error": (CONTROLLER_STUCK if self.stuck else self.error
                      or (RADIO_OFF if self.radio_off and self.adapter_path else None)),
            "adapter": self.adapter_alias(),
            "version": __version__,
            # What this airkeysd takes besides the 0.2.x messages (ipc.py).
            "features": list(FEATURES),
            "devices": [self.named({"addr": addr, "state": self.device_state(addr)})
                        for addr in self.listed_hosts()],
            # Not the computer we only guess (see "the new device"): it may be
            # there just for its sound, and the app would show it in the place
            # of the steps that the user needs for the device they mean.
            "pair_info": None if self.pair_adopted else self.named(self.pair_info),
            "connect_failed": self.named(self.connect_failed),
            # (Pairing mode calls nobody by itself anyway.)
            "let_go": self.let_go and not self.pairing,
        }

    def named(self, entry):
        """An entry of the status with its device's name (None stays None)."""
        return entry and dict(entry, name=self.device_name(entry["addr"])[:ipc.MAX_NAME])

    def listed_hosts(self):
        """The remembered devices in the app's order: the connected (or else
        the last) one, then the most recently used."""
        hosts = [h for h in reversed(self.known_hosts()) if is_addr(h)]
        current = self.host or self.saved.get("last_host")
        if current in hosts:
            hosts.insert(0, current)
        return list(dict.fromkeys(hosts))[:ipc.MAX_DEVICES]

    def device_state(self, addr):
        if addr == self.host:
            return ipc.DEVICE_CONNECTED
        if (self.connecting and self.connecting[0] == addr) or self.half_open(addr):
            return ipc.DEVICE_CONNECTING
        return None

    def publish(self):
        msg = ipc.fitted_status(self.status())
        for fd, (sock, _) in list(self.clients.items()):
            try:
                sock.send(msg)
            except BlockingIOError:
                pass            # the app is busy: it gets the next status
            except OSError:
                self.drop_client(fd)

    # ------------------------------------------------------------ BlueZ
    def bluez_running(self):
        """Is bluetoothd on the bus? Asked of the bus itself: a call to BlueZ
        while it is missing would have D-Bus start it, and AirKeys never
        starts Bluetooth by itself."""
        try:
            return bool(self.bus.name_has_owner(BLUEZ))
        except dbus.DBusException:
            return False

    def bluez_object(self, path):
        """A BlueZ object of the bluetoothd that runs now, by its own name on
        the bus. By the name "org.bluez", a call made as Bluetooth stops would
        have D-Bus start it again and wait for that. systemd stops Bluetooth
        before this service and starts it after it, so that start would wait
        for us in turn: 90 s, until systemd kills airkeysd. Raises
        DBusException, which every caller handles, when there is none."""
        return self.bus.get_object(self.bus.get_name_owner(BLUEZ), path)

    def find_adapter(self):
        if not self.bluez_running():
            raise RuntimeError("bluetoothd is not running")
        om = dbus.Interface(self.bluez_object("/"), "org.freedesktop.DBus.ObjectManager")
        for path, ifaces in om.GetManagedObjects().items():
            if "org.bluez.Adapter1" in ifaces:
                return str(path)
        raise RuntimeError("No Bluetooth adapter found")

    def bluez_iface(self, path, iface):
        """An interface of a BlueZ object. Raises DBusException, which every
        caller handles, while no adapter is known (bluetoothd not up yet):
        the app's status is served all the same."""
        if not self.adapter_path:
            raise dbus.DBusException("no Bluetooth adapter yet")
        return dbus.Interface(self.bluez_object(path), iface)

    def adapter_props(self):
        return self.bluez_iface(self.adapter_path, "org.freedesktop.DBus.Properties")

    def set_adapter(self, name, value):
        try:
            self.adapter_props().Set("org.bluez.Adapter1", name, value)
        except dbus.DBusException as e:
            log("adapter %s:" % name, e)
            self.bluez_call_failed(e, "adapter %s" % name)

    def adapter_get(self, name):
        try:
            return self.adapter_props().Get("org.bluez.Adapter1", name)
        except dbus.DBusException:
            return None

    def radio_is_off(self):
        """Is Bluetooth off? None while BlueZ is turning it on (at boot, or
        after the chip's restart, that takes a moment: its firmware is
        loaded), and when BlueZ does not say."""
        powered = self.adapter_get("Powered")
        if powered is None or (not powered
                               and self.adapter_get("PowerState") == "off-enabling"):
            return None
        return not powered

    def adapter_alias(self):
        alias = self.adapter_get("Alias")
        return str(alias) if alias is not None else None

    def device_prop(self, addr, name):
        try:
            props = self.bluez_iface(device_path(self.adapter_path, addr),
                                     "org.freedesktop.DBus.Properties")
            return props.Get("org.bluez.Device1", name)
        except dbus.DBusException:
            return None

    def device_alias(self, addr):
        alias = self.device_prop(addr, "Alias") if addr else None
        return str(alias) if alias else addr

    def device_name(self, addr):
        """BlueZ's name for a device, or its address. Every status has the
        name of every remembered device, so they are kept here: asked for when
        first needed, when Bluetooth gets ready and when the device connects,
        and BlueZ says when one changes (_on_device_changed). A device that
        BlueZ no longer knows keeps its last name."""
        if addr not in self.names:
            if not self.adapter_path:
                return addr               # nobody to ask yet
            self.refresh_name(addr)
        return self.names[addr]

    def refresh_name(self, addr):
        name = self.device_alias(addr)
        if name != addr or addr not in self.names:
            self.names[addr] = name

    def refresh_names(self):
        """The remembered devices' names, in one call."""
        devices = self.bluez_devices()
        for addr in self.known_hosts():
            alias = devices.get(addr, {}).get("Alias")
            if alias:
                self.names[addr] = str(alias)

    def bluez_devices(self):
        """{address: its org.bluez.Device1 properties} for the devices of our
        adapter ({} while BlueZ cannot be asked)."""
        if not self.adapter_path:
            return {}
        try:
            om = dbus.Interface(self.bluez_object("/"), "org.freedesktop.DBus.ObjectManager")
            objects = om.GetManagedObjects()
        except dbus.DBusException as e:
            log("devices:", e)
            self.bluez_call_failed(e, "listing the devices")
            return {}
        devices = {}
        for path, ifaces in objects.items():
            addr = self.our_device(path)
            if addr and DEVICE_IFACE in ifaces:
                devices[addr] = ifaces[DEVICE_IFACE]
        return devices

    def our_device(self, path):
        """The address of a BlueZ device object of our adapter (None: the path
        of anything else, e.g. of a device's audio stream)."""
        if not self.adapter_path or not str(path).startswith(self.adapter_path + "/dev_"):
            return None
        addr = path_addr(path)
        return addr if is_addr(addr) else None

    def is_paired(self, path_or_addr):
        if path_or_addr.startswith("/"):
            addr = path_addr(path_or_addr)
        else:
            addr = path_or_addr
        return bool(self.device_prop(addr, "Paired"))

    def known_hosts(self):
        """PCs that paired with AirKeys in its pairing mode, the most recently
        used last. Since 0.3.1 from the moment they pair; before, once they
        connected. (Before this list existed only the last PC was remembered.)"""
        hosts = self.saved.get("hosts")
        if not isinstance(hosts, list):         # missing (or a damaged file)
            last = self.saved.get("last_host")
            return [last] if isinstance(last, str) and last else []
        return [h for h in hosts if isinstance(h, str)]

    def is_known_host(self, addr):
        """Only PCs that paired through AirKeys' own pairing mode may open the
        keyboard channels. Paired (or even Trusted) alone is not enough: the
        system's own agent pairs headphones, phones using the speaker, etc.,
        and none of them should receive what is typed."""
        return addr in self.known_hosts() and self.is_paired(addr)

    def remembered(self, addr):
        """An address from the app: the remembered device it names, or None
        (malformed, or not remembered)."""
        addr = addr.upper() if isinstance(addr, str) else None
        return addr if is_addr(addr) and addr in self.known_hosts() else None

    def remember_host(self, addr):
        hosts = [h for h in self.known_hosts() if h != addr]
        self.saved["hosts"] = hosts + [addr]
        self.saved["last_host"] = addr

    def forget_host(self, addr):
        hosts = [h for h in self.known_hosts() if h != addr]
        self.saved["hosts"] = hosts
        pcs = self.saved.get("pcs")
        if isinstance(pcs, dict):
            pcs.pop(addr, None)
        if self.saved.get("last_host") == addr:
            # Fall back to the most recent PC still remembered, so "Reconnect"
            # and key presses keep working.
            if hosts:
                self.saved["last_host"] = hosts[-1]
            else:
                self.saved.pop("last_host", None)

    # Each PC's operating system lives in its own "pcs" entry, keyed by
    # address: "hosts" stays a plain list of addresses, so 0.1.x can still read
    # (and keeps, when it saves) this file after a downgrade. The file may be
    # old, hand-edited or from a newer version: values are checked when read,
    # and anything missing or unknown means Windows, as before 0.2.0.
    def pc_system(self, addr):
        pcs = self.saved.get("pcs")
        entry = pcs.get(addr) if isinstance(pcs, dict) and isinstance(addr, str) else None
        system = entry.get("system") if isinstance(entry, dict) else None
        return system if isinstance(system, str) and system in SYSTEMS else DEFAULT_SYSTEM

    def set_pc_system(self, addr, system):
        """Store a known PC's system. Returns True if something was stored."""
        if not (isinstance(system, str) and system in SYSTEMS) or not addr \
                or addr not in self.known_hosts():
            return False
        pcs = self.saved.get("pcs")
        if not isinstance(pcs, dict):
            pcs = self.saved["pcs"] = {}
        entry = pcs.get(addr)
        if not isinstance(entry, dict):
            entry = pcs[addr] = {}
        entry["system"] = system
        return True

    def trust(self, addr):
        try:
            props = self.bluez_iface(device_path(self.adapter_path, addr),
                                     "org.freedesktop.DBus.Properties")
            props.Set("org.bluez.Device1", "Trusted", True)
        except dbus.DBusException as e:
            log("trust:", e)
            self.bluez_call_failed(e, "trust")

    def set_device_class(self):
        """Major class Peripheral (5), minor keyboard + pointing (0xC0), keeping
        the service bits BlueZ set. (btmgmt hangs without a terminal on this
        image, so the raw HCI command via hciconfig is used.) Its Write Class
        of Device timing out is how the stuck controller first showed up at a
        daemon start ("command 0x0c24 tx timeout"): that asks for a probe."""
        try:
            current = int(self.adapter_props().Get("org.bluez.Adapter1", "Class"))
        except dbus.DBusException:
            current = 0
        cls = (current & 0xFFE000) | 0x0005C0
        if cls == current:
            return
        hci = self.adapter_path.rsplit("/", 1)[-1]
        try:
            r = self.run_hciconfig([hci, "class", "0x%06x" % cls])
        except subprocess.TimeoutExpired as e:
            log("hciconfig class:", e)
            self.controller_hint("hciconfig class did not return")
            return
        except OSError as e:
            log("hciconfig class:", e)
            return
        err = (r.stderr or b"").decode("utf-8", "replace").strip()
        if r.returncode:
            log("hciconfig class:", err or "exit status %d" % r.returncode)
            if "timed out" in err.lower():
                self.controller_hint("hciconfig class timed out")

    @staticmethod
    def run_hciconfig(args):
        return subprocess.run(["hciconfig"] + args, capture_output=True,
                              stdin=subprocess.DEVNULL, timeout=5)

    def setup_adapter(self):
        """Find the adapter and put it in AirKeys' normal state. Done again
        for every bluetoothd that starts (it resets the adapter's state)."""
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
        # (BlueZ refuses it while the radio is blocked, so this never turns on
        # what the user blocked.)
        self.set_adapter("Powered", dbus.Boolean(True))
        self.radio_off, self.radio_cut = bool(self.radio_is_off()), False
        if self.radio_off:
            log("Bluetooth is off; waiting for the user to turn it on")
        # Leave pairing mode cleanly, also when an earlier run (or bluetoothd)
        # died in the middle of it (our alias, Pairable and
        # DiscoverableTimeout go back).
        self.adapter_pairing(False)

    def profile_manager(self):
        return dbus.Interface(self.bluez_object("/org/bluez"), "org.bluez.ProfileManager1")

    def register_profile(self):
        """Publish the HID SDP record. Raises DBusException NotPermitted
        ("UUID already registered") while bluetoothd's input plugin owns the
        HID UUID, and would get the PCs that then connect."""
        self.beside_input = False
        try:
            self.register_as(hidp.HID_UUID)
        except dbus.DBusException as e:
            if dbus_error_name(e) != NOT_PERMITTED:
                raise
            if not self.are_first() or self.must_ask():
                self.close_channels()
                raise
            self.register_as(PRIVATE_UUID)
            self.beside_input = True
            log("bluetoothd's input plugin is there too; our HID channels are first")

    def register_as(self, uuid):
        try:
            self.profile_manager().RegisterProfile(PROFILE_PATH, uuid, {
                "Name": dbus.String(APP_NAME),
                "Role": dbus.String("server"),
                "ServiceRecord": dbus.String(hidp.sdp_record(APP_NAME)),
                "RequireAuthentication": dbus.Boolean(True),
                "RequireAuthorization": dbus.Boolean(False),
                "AutoConnect": dbus.Boolean(True),
            })
        except dbus.DBusException as e:
            if dbus_error_name(e) != ALREADY_EXISTS:
                raise
            # Ours, still registered with this bluetoothd: nothing to do.

    # ------------------------------------------------ Bluetooth comes and goes
    # bluetoothd may be missing when airkeysd starts, restart (the Bluetooth
    # setup restarts it), crash, or run with its input plugin, which owns the
    # HID UUID and channels until the user applies the setup. None of that
    # ends airkeysd (0.1.1 exited, and systemd restarted it every few seconds
    # until the setup was done): it keeps serving the app, reports a problem
    # the user must solve in "error", and sets itself up again when
    # bluetoothd (or an adapter) appears, or every BLUEZ_RETRY_SECONDS.

    def watch_bluez(self):
        """Follow bluetoothd on the bus, and adapters as they come and go (a
        restarted Bluetooth chip is a new adapter)."""
        self.bus.add_signal_receiver(self._on_bluez_owner, signal_name="NameOwnerChanged",
                                     dbus_interface="org.freedesktop.DBus",
                                     bus_name="org.freedesktop.DBus",
                                     path="/org/freedesktop/DBus", arg0=BLUEZ)
        self.bus.add_signal_receiver(self._on_interfaces_added, signal_name="InterfacesAdded",
                                     dbus_interface="org.freedesktop.DBus.ObjectManager",
                                     bus_name=BLUEZ, path="/")
        self.bus.add_signal_receiver(self._on_interfaces_removed, signal_name="InterfacesRemoved",
                                     dbus_interface="org.freedesktop.DBus.ObjectManager",
                                     bus_name=BLUEZ, path="/")
        # Devices: their names, and in pairing mode who paired or connected.
        self.bus.add_signal_receiver(self._on_device_changed, signal_name="PropertiesChanged",
                                     dbus_interface="org.freedesktop.DBus.Properties",
                                     bus_name=BLUEZ, arg0=DEVICE_IFACE, path_keyword="path")
        self.bus.add_signal_receiver(self._on_adapter_changed, signal_name="PropertiesChanged",
                                     dbus_interface="org.freedesktop.DBus.Properties",
                                     bus_name=BLUEZ, arg0="org.bluez.Adapter1",
                                     path_keyword="path")

    def bring_up(self):
        """Set up whatever is missing: adapter, HID profile, HID channels.
        Returns True when PCs can connect. Never raises: a failure is reported
        and retried later (see not_ready)."""
        try:
            if not self.adapter_ready:
                self.setup_adapter()
                self.adapter_ready = True
            if not self.profile_registered:
                self.register_profile()
                self.profile_registered = True
            self.open_channels()
        except (dbus.DBusException, RuntimeError, OSError) as e:
            self.not_ready(*bluez_problem(e))
            self.bluez_call_failed(e, "setting up Bluetooth")
            return False
        if self.bluez_timer:
            GLib.source_remove(self.bluez_timer)
            self.bluez_timer = None
        # After the profile: registering it makes bluetoothd write the class
        # of device again, with its own major/minor class.
        self.set_device_class()
        if not self.ready:
            self.ready = True
            self.problem = None
            self.error = None
            log("bluez ready on", self.adapter_path)
            self.refresh_names()
            self.publish()
            GLib.timeout_add_seconds(RECONNECT_DELAY, self._reconnect_when_ready)
            # Is the controller alive? The stuck chip showed up right at a
            # daemon start, so every start (and every new adapter) checks.
            self.schedule_probe(PROBE_AFTER_READY)
        return True

    def not_ready(self, code, text):
        """Bluetooth is not usable yet: log why (once, not at every retry),
        tell the app when that changes what it should show, try again later."""
        self.ready = False
        if text != self.problem:
            self.problem = text
            log("Bluetooth not ready: %s; trying again when bluetoothd or an adapter appears, "
                "and every %d s" % (text, BLUEZ_RETRY_SECONDS))
        if code != self.error:
            self.error = code
            self.publish()
        if not self.bluez_timer:
            self.retry_bluez(BLUEZ_RETRY_SECONDS)

    def retry_bluez(self, seconds):
        """(Re)arm the one set-up timer."""
        if self.bluez_timer:
            GLib.source_remove(self.bluez_timer)
        self.bluez_timer = GLib.timeout_add_seconds(seconds, self._on_bluez_timer)

    def _on_bluez_timer(self):
        self.bluez_timer = None       # this timer ends here (returns False)
        self.bring_up()
        return False

    def _reconnect_when_ready(self):
        self.reconnect()
        return False

    def _on_bluez_owner(self, name, old, new):
        if name != BLUEZ:
            return
        if old:
            self.bluez_lost()
        if new:
            # It takes its name before its adapters are on the bus.
            log("bluetoothd is on the bus")
            self.retry_bluez(BLUEZ_SETTLE_SECONDS)

    def _on_interfaces_added(self, path, interfaces):
        if DEVICE_IFACE in interfaces:
            # Normally a device just seen; it may also come already paired.
            self._on_device_changed(DEVICE_IFACE, interfaces[DEVICE_IFACE], [], path)
        if "org.bluez.Adapter1" not in interfaces:
            return
        if self.adapter_ready and str(path) != self.adapter_path:
            return                    # another adapter: ours is fine
        # The first one, or ours again (reset): set it up (again), and once
        # it is, page the last PC and probe the new controller (see bring_up).
        self.ready = self.adapter_ready = False
        self.cancel_wanted()
        changed = self.controller_changed("a Bluetooth adapter appeared")
        if self.pairing:
            self.clear_pairing()      # a new adapter object knows nothing of it
            log("pairing mode off (adapter reset)")
            changed = True
        if changed:
            self.publish()
        self.retry_bluez(BLUEZ_SETTLE_SECONDS)

    def _on_interfaces_removed(self, path, interfaces):
        """Our adapter went away: its chip was restarted (driver rebound, see
        btreset.py), unplugged or powered down for good. Set up again when an
        adapter appears (InterfacesAdded), or at the slow retry."""
        if DEVICE_IFACE in interfaces and self.our_device(path):
            self.pairing_gone(self.our_device(path))
        if "org.bluez.Adapter1" not in interfaces or str(path) != self.adapter_path:
            return
        log("Bluetooth adapter %s removed" % path)
        # No BlueZ calls to the gone adapter object (see bluez_iface). Our
        # HID channels listen on any adapter and stay; a link on this one is
        # hung up by the kernel and detached as usual.
        self.ready = self.adapter_ready = False
        self.adapter_path = None
        self.controller_changed("its adapter went away")
        if self.pairing:
            self.clear_pairing()
            log("pairing mode off (adapter removed)")
        self.cancel_wanted()
        self.cancel_connecting()
        self.publish()
        if not self.bluez_timer:
            self.retry_bluez(BLUEZ_RETRY_SECONDS)

    def _on_adapter_changed(self, interface, changed, invalidated, path=None):
        """BlueZ: properties of an adapter changed."""
        if not self.adapter_ready or str(path) != self.adapter_path:
            return                    # not ours, or about to be set up (bring_up)
        if ("Powered" in changed or "PowerState" in changed) and not self.radio_timer:
            # Not at once: a bluetoothd that stops or restarts turns its
            # adapters off first, and nobody turned Bluetooth off then.
            self.radio_timer = GLib.timeout_add_seconds(BLUEZ_SETTLE_SECONDS,
                                                        self._on_radio_settled)
        if not changed.get("Powered", True):
            self.radio_cut = True     # the link, the class of device and "discoverable" are gone
        if self.pairing and not changed.get("Pairable", True):
            # Without it the kernel refuses the new PC. Gh0st OS's Settings
            # turn it off when they open, also in the middle of our pairing.
            self.set_adapter("Pairable", dbus.Boolean(True))

    def _on_radio_settled(self):
        self.radio_timer = None       # this timer ends here (returns False)
        off = self.radio_is_off() if self.adapter_ready else None
        if off is not None and (off != self.radio_off or self.radio_cut and not off):
            self.radio_changed(off)
        return False

    def radio_changed(self, off):
        """Bluetooth was turned off or on, by the user or the system. AirKeys
        never turns it back on: it says so (RADIO_OFF) and waits."""
        self.radio_off, self.radio_cut = off, False
        if off:
            # A probe in flight says nothing now. But a chip already taken as
            # stuck stays so: it cannot be turned on again either until it is
            # restarted, and the app only offers that for "bt_stuck".
            self.cancel_probe()
            self.probe_misses = 0
            log("Bluetooth was turned off")
            if self.pairing:
                self.end_pairing()    # (bluetoothd still takes the settings back)
            self.cancel_wanted()
            self.cancel_connecting()
            self.publish()
            return
        log("Bluetooth was turned on")
        self.controller_changed("Bluetooth was turned on")      # the chip took the commands
        if self.pairing:
            # Off and on at once: visible again. (The links that the pairing
            # watch knew are gone without a word.)
            self.adapter_pairing(True)
            self.watch_pairing()
        # As when it becomes ready: the class of device (lost with the
        # power), a probe, and the last PC is paged.
        self.ready = False
        if not self.bring_up():
            self.publish()

    def bluez_lost(self):
        """bluetoothd left the bus (stopped, restarting or crashed): our
        profile, agent and pairing mode went with it. Open HID channels are
        our own kernel sockets and stay while the link lasts (a crash can
        leave the adapter up): a link that went down hangs them up as usual."""
        log("bluetoothd left the bus")
        self.ready = self.adapter_ready = self.profile_registered = False
        self.agent_registered = False
        # No BlueZ calls until it is back (see bluez_iface, bluez_running).
        self.adapter_path = None
        if self.pairing:
            self.clear_pairing()
            log("pairing mode off (bluetoothd went away)")
        self.cancel_wanted()              # the last PC is paged once it is back
        self.open_early()                 # if the one that left had them
        self.publish()
        if not self.bluez_timer:
            self.retry_bluez(BLUEZ_RETRY_SECONDS)

    def _on_device_changed(self, iface, changed, invalidated, path=None):
        """Properties of a BlueZ device changed (or it is a new object)."""
        addr = self.our_device(path)
        if iface != DEVICE_IFACE or not addr:
            return
        alias = str(changed.get("Alias") or "")
        if alias and alias != self.names.get(addr) \
                and (addr in self.names or addr in self.known_hosts()):
            self.names[addr] = alias
            self.publish()
        if "Paired" in changed and not changed["Paired"]:
            self.pairing_gone(addr)
        elif any(changed.get(name) for name in ("Paired", "Bonded", "Connected", "Icon")):
            # "Bonded" too: when the PC started the pairing, bluetoothd (5.82)
            # tells "Paired" only once it has read the PC's services, which
            # takes seconds. (Asked for, its value is right at once: see
            # device_seen.)
            self.device_seen(addr, paired=bool(changed.get("Paired") or changed.get("Bonded")),
                             connected=bool(changed.get("Connected")))

    def profile_released(self):
        """bluetoothd dropped our profile (it does when it shuts down)."""
        self.profile_registered = self.ready = False
        if not self.bluez_timer:
            self.retry_bluez(BLUEZ_RETRY_SECONDS)

    def agent_manager(self):
        return dbus.Interface(self.bluez_object("/org/bluez"), "org.bluez.AgentManager1")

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
            self.bluez_call_failed(e, "agent")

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
        # Only what this bluetoothd has from us: nothing at all while it is
        # missing or still has its input plugin.
        if self.adapter_ready:
            self.adapter_pairing(False)
        if self.profile_registered:
            self.profile_registered = False
            try:
                self.profile_manager().UnregisterProfile(PROFILE_PATH)
            except dbus.DBusException as e:
                log("teardown:", e)

    # ------------------------------------------------------------ pairing
    def set_pairing(self, on, system=None):
        if on and (not self.ready or self.stuck or self.radio_off):
            # No HID profile to offer (or no bluetoothd), a controller that
            # answers nothing, or Bluetooth off: a PC would pair with nothing
            # to connect to, or not see us at all. The app sees no "pairing"
            # and gives up; it shows why from "error" and its own probe.
            log("pairing refused: %s" % ("the Bluetooth controller is not answering"
                                         if self.stuck else "Bluetooth not ready"
                                         if not self.ready else "Bluetooth is off"))
            self.publish()
        elif on:
            self.start_pairing(system)
            self.publish()
        elif self.pairing:
            self.end_pairing()
            self.publish()
            # Gave up or timed out: get back the PC that pairing mode let go
            # of, or call the one that paired in it but has not connected yet.
            # The old one may come back by itself within a second, and must
            # not take its place. (Nobody is called if the user had
            # disconnected before, and nothing paired: see hang_up.)
            last = self.saved.get("last_host")
            if last in self.unopened and self.ready and not self.let_go:
                self.want(last, alone=True, told=False)
            # Forced: this is one deliberate event, so the anti-storm interval
            # must not delay it (the user's next key would be lost meanwhile).
            self.reconnect(force=True)
        else:
            self.publish()

    def start_pairing(self, system=None):
        if self.pairing_timer:
            GLib.source_remove(self.pairing_timer)
            self.pairing_timer = None
        if not self.pairing:
            # (Asked for again while it is on: still the ones it let go of
            # then. What connects meanwhile is a new device.)
            self.pair_dropped = (self.current_hosts() | self.let_go_hosts) - self.unopened
            self.paired_known = {addr for addr, props in self.bluez_devices().items()
                                 if props.get("Paired")}
        self.pairing = True       # first, so nothing below starts a reconnect
        self.clear_progress()
        self.passkey = None
        # An old app sends no system, a newer one may send one we don't know.
        ok = isinstance(system, str) and system in SYSTEMS
        self.pair_system = system if ok else DEFAULT_SYSTEM
        self.pair_addrs = set()
        self.paired_now = set()
        self.watch_pairing()
        # Let go of the current PC: it would refuse the new one as "busy", and
        # must not reconnect (ending pairing mode) in the middle of it (see
        # refusal).
        self.disconnect(publish=False)
        self.adapter_pairing(True)
        self.pairing_timer = GLib.timeout_add_seconds(PAIRING_SECONDS, self._pairing_expired)
        log("pairing mode on")
        self.adopt_connected()

    def end_pairing(self):
        self.clear_pairing()
        self.adapter_pairing(False)
        log("pairing mode off")

    def clear_pairing(self):
        """Pairing mode off, our side only (bluetoothd's settings untouched)."""
        if self.pairing_timer:
            GLib.source_remove(self.pairing_timer)
            self.pairing_timer = None
        self.unwatch_pairing()
        self.clear_progress()
        for psm in [p for p, entry in self.pending.items() if entry[0] not in self.known_hosts()]:
            self.drop_pending(psm)        # its other channel would be refused from now on
        self.pairing = False
        self.passkey = None
        self.pair_system = DEFAULT_SYSTEM
        self.pair_addrs = set()
        self.paired_now = set()
        self.pair_dropped = set()
        self.paired_known = set()

    def _pairing_expired(self):
        self.pairing_timer = None     # this timer ends here (returns False)
        log("pairing mode timed out")
        self.set_pairing(False)
        return False

    def show_passkey(self, passkey):
        self.passkey = passkey
        self.publish()

    # ------------------------------------------------------- the new device
    # A PC that pairs normally opens its keyboard channels at once, attach()
    # ends pairing mode and all is well. But one was seen to pair, stay
    # connected for its audio and never open them (its keyboard driver failed
    # until its Bluetooth was restarted). Up to 0.3.0 a PC was remembered only
    # in attach(): the app knew nothing of that one, leaving pairing mode paged
    # the old PC, and it could not even be paired again, since bluetoothd by
    # itself refuses to pair a device that it already has as paired.
    #
    # So in pairing mode airkeysd follows the device that pairs: it is
    # remembered from that moment, the app is told each step ("pair_info"),
    # and if its channels are not open after OPEN_WAIT s airkeysd calls them
    # itself, again and again while pairing mode lasts. A computer that had
    # paired with the CardputerZero before (to use it as a speaker, or the
    # case above with 0.3.0) is called in the same way when it is connected,
    # but remembered only if its channels open. That is "adopting" it: a
    # guess, so a device that pairs, or that opens its channels itself, takes
    # its place. Anything else that is paired (phones, headphones) is never
    # called on a guess: what is typed must not reach it without the user
    # asking.
    #
    # While a device is awaited (opening_addr), something always goes on: our
    # next call is due (open_timer), it runs (connecting), or a host has one of
    # its two channels open (pending, see half_lost). clear_progress() ends it.

    def pair_accepted(self, addr):
        """The agent let addr pair: in this window it is a new PC, with the
        system chosen for it, even if it was a known one (paired again from
        the PC's side). (Usually nobody asks the agent, see device_seen.)"""
        self.pair_addrs.add(addr)
        if self.opening_addr() == addr:
            self.clear_progress()         # it starts over
        if self.is_paired(addr) and not self.is_accessory(addr):
            # Paired again over its old pairing: BlueZ will have no change to tell.
            self.device_paired(addr)

    def is_accessory(self, addr):
        """Is it something that a keyboard is not for? (ACCESSORY_ICONS)"""
        return str(self.device_prop(addr, "Icon") or "").startswith(ACCESSORY_ICONS)

    def device_seen(self, addr, paired=False, connected=False):
        """BlueZ tells that a device paired (`paired`), or connected to the
        CardputerZero for whatever it does with it (`connected`). Is it the
        new device?

        The agent does not know: it has no input and no output, so the kernel
        (seen with 6.12) lets a device without a pairing here pair by itself,
        and BlueZ asks the agent nothing. So the new device is the one that
        was not paired when pairing mode began, and now is."""
        if not self.pairing or not self.is_paired(addr):
            return
        if paired and addr not in self.paired_known:
            self.paired_known.add(addr)       # told twice: "Bonded", later "Paired"
            self.pair_dropped.discard(addr)   # it was paired again
            self.pair_addrs.add(addr)
        if self.is_accessory(addr):
            # Not remembered or called. (A TV that wants a keyboard opens the
            # channels itself, and is let in as any new device.)
            self.pair_addrs.discard(addr)
            return
        if addr in self.pair_addrs:
            self.passkey = None           # compared and done
            self.device_paired(addr)
            return
        # The last computer to connect is the better guess.
        free = self.pair_info is None or (connected and self.pair_adopted
                                          and self.opening_addr() != addr)
        if free and self.may_adopt(addr, {name: self.device_prop(addr, name)
                                          for name in ("Paired", "Connected", "Icon")}):
            self.adopt(addr)

    def device_paired(self, addr):
        """The new device paired: remember it now, whatever its keyboard
        channels do. From now on it is the one to page."""
        if self.opening_addr() == addr and not self.pair_adopted:
            return                        # "Bonded", then "Paired": known
        if self.opening_addr():
            # The last one to pair wins (the other one stays remembered
            # until one of them connects: see attach).
            self.pair_addrs.discard(self.opening_addr())
            self.pair_addrs.add(addr)
        self.paired_now.add(addr)
        self.remember_host(addr)
        self.set_pc_system(addr, self.pair_system)
        self.save_state()
        self.trust(addr)
        self.unopened.add(addr)
        self.end_let_go()                 # this is the one the user wants
        self.drop_pending_except(addr)
        self.await_channels(addr)
        log("paired with %s %s; waiting for its keyboard channels" % (addr, self.device_name(addr)))

    def is_new(self, addr):
        """Not remembered, or only because it paired: it never connected."""
        return addr in self.unopened or addr not in self.known_hosts()

    def may_adopt(self, addr, props):
        return bool(props.get("Connected") and props.get("Paired") and props.get("Icon") == "computer"
                    and self.is_new(addr) and addr not in self.pair_dropped and not self.pending)

    def adopt(self, addr):
        self.await_channels(addr, adopted=True)
        log("%s %s is connected and had paired before; waiting for its keyboard channels"
            % (addr, self.device_name(addr)))

    def adopt_connected(self):
        """Is a computer connected already, with nobody else in progress? (When
        pairing mode begins, or when another device's attempt ended.)"""
        if not self.pairing or self.pair_info:
            return
        for addr, props in self.bluez_devices().items():
            if self.may_adopt(addr, props):
                self.adopt(addr)
                return

    def pairing_gone(self, addr):
        """addr is no longer paired with the CardputerZero."""
        self.paired_known.discard(addr)       # it would be news again
        self.pair_addrs.discard(addr)
        if self.opening_addr() == addr:
            log("%s is no longer paired" % addr)
            self.clear_progress()
            self.publish()

    def set_pair_info(self, stage, addr):
        """Tell the app how far the new device got (ipc.PAIR_STAGES). Also for
        whoever finds out why a pairing fails: PAIR_STALE_PC and PAIR_RETRY
        end our calls, as that device must be added again first. Ignored
        outside pairing mode, and while another device that paired in it is
        awaited. Returns True if the app was told."""
        if not self.pairing or stage not in ipc.PAIR_STAGES:
            return False
        if stage not in OPEN_STAGES:
            if self.opening_addr() not in (None, addr) and not self.pair_adopted:
                log("pairing: %s of %s not told: %s is being paired"
                    % (stage, addr, self.opening_addr()))
                return False
            self.clear_progress()
        self.pair_info = {"stage": stage, "addr": addr}
        self.publish()
        return True

    def opening_addr(self):
        """The new device whose keyboard channels are awaited (None: none)."""
        info = self.pair_info
        return info["addr"] if info and info["stage"] in OPEN_STAGES else None

    def await_channels(self, addr, adopted=False):
        self.clear_progress()
        self.pair_adopted = adopted
        self.refresh_name(addr)
        self.arm_open(OPEN_WAIT)
        self.set_pair_info(ipc.PAIR_PAIRED, addr)

    def clear_progress(self):
        """No new device any more: nothing of its attempts may go on. (In
        pairing mode every call of ours is to the new device.)"""
        if self.open_timer:
            GLib.source_remove(self.open_timer)
            self.open_timer = None
        self.cancel_connecting()
        self.pair_info = None
        self.pair_adopted = False
        self.open_fails = 0

    def arm_open(self, seconds):
        """(Re)arm the one timer of our calls to the new device."""
        if self.open_timer:
            GLib.source_remove(self.open_timer)
        self.open_timer = GLib.timeout_add_seconds(seconds, self._on_open_due)

    def keep_opening(self):
        """Something else ended our call to the new device: go on later."""
        if self.opening_addr() and not (self.open_timer or self.connecting or self.pending):
            self.arm_open(OPEN_RETRY)

    def _on_open_due(self):
        self.open_timer = None        # this timer ends here (returns False)
        addr = self.opening_addr()
        if not addr or self.connecting or self.pending:
            return False              # (if that channel is lost, half_lost goes on)
        paired = self.device_prop(addr, "Paired") if self.ready else None
        if paired is None:
            self.arm_open(OPEN_RETRY)     # BlueZ did not say
        elif not paired:
            self.pairing_gone(addr)
        else:
            if self.pair_info["stage"] == ipc.PAIR_PAIRED:
                self.pair_info["stage"] = ipc.PAIR_OPENING
            log("calling the keyboard channels of", addr)
            self.call_pc(addr)
        return False

    def open_failed(self, addr, why):
        """The new device's keyboard channels did not open this time (our call
        failed, or it opened only one of them)."""
        if self.pair_adopted and why == ipc.FAILED_AWAY and not self.device_prop(addr, "Connected"):
            # A computer we only guessed, and it left: not the one the user
            # wants. (Paging it on and on would also make it hard for the right
            # one to find the CardputerZero.)
            log("%s went away" % addr)
            self.clear_progress()
            self.adopt_connected()
            return
        if why == ipc.FAILED_UNPAIRED:
            # It was removed there, as the app asks for when its keyboard does
            # not open. No call can work until it pairs again, and one at the
            # wrong moment ends its new pairing. The app shows the steps again.
            log("%s no longer has this pairing: not called until it pairs again" % addr)
            self.pair_addrs.discard(addr)
            self.pair_dropped.add(addr)
            self.clear_progress()
            self.adopt_connected()
            return
        self.open_fails += 1
        if self.open_fails == OPEN_FAILURES:
            log("%s is paired, but its keyboard channels did not open (%s); trying again every %d s "
                "while pairing mode is on" % (addr, why, OPEN_RETRY))
        if self.open_fails >= OPEN_FAILURES:
            self.pair_info["stage"] = ipc.PAIR_NO_KEYBOARD
        self.arm_open(OPEN_RETRY)

    # ------------------------------------ why a pairing fails (hidp.PairWatch)
    # Only in pairing mode, airkeysd reads the controller's own events on a raw
    # HCI socket (CAP_NET_RAW, as for the probe), and learns what BlueZ 5.82
    # tells nobody:
    # - that a PC still has a pairing of this CardputerZero that we don't have
    #   (another microSD card, a reinstalled system): it tries its old key and
    #   gives up, and neither side says why. PAIR_STALE_PC.
    # - that a device pairs anew but bluetoothd refused it, because the old
    #   pairing is still here (or our own call to it got in the way). It has
    #   almost certainly lost its own: it would have used it. So ours is
    #   removed, and adding the device again works. PAIR_RETRY. (A device with
    #   a good key that wants a better one looks the same if bluetoothd is the
    #   one that refuses: then it has to be added again. Not seen outside a
    #   test.) This gives nobody anything new: in pairing mode whoever asks may
    #   pair anyway. No other pairing is ever removed by itself.
    # Not of headphones and the like: they come back by themselves, with an old
    # key too, and nobody is adding them. If the socket cannot be had, all this
    # is just not known.

    def watch_pairing(self):
        self.unwatch_pairing()
        sock = None
        try:
            sock = self.hci_socket(hci_index(self.adapter_path))
            sock.setsockopt(hidp.SOL_HCI, hidp.HCI_FILTER, hidp.hci_event_filter(hidp.PAIR_EVENTS))
            sock.setblocking(False)
        except (OSError, ValueError) as e:
            if sock:
                sock.close()
            log("pairing: the controller's events cannot be read: %s" % e)
            return
        watch = GLib.io_add_watch(sock.fileno(), GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR,
                                  self._on_pair_event, sock)
        self.pair_watch = [sock, watch, None, hidp.PairWatch()]

    def unwatch_pairing(self):
        if not self.pair_watch:
            return
        sock, watch, timer, _ = self.pair_watch
        self.pair_watch = None
        for source in (watch, timer):
            if source:
                GLib.source_remove(source)
        sock.close()

    def _on_pair_event(self, fd, cond, sock):
        if not self.pair_watch or self.pair_watch[0] is not sock:
            return False
        if not self.read_pair_events():
            self.pair_watch[1] = None     # this watch ends here (returns False)
            self.unwatch_pairing()
            return False
        return True

    def _on_pair_due(self, sock):
        if self.pair_watch and self.pair_watch[0] is sock:
            self.pair_watch[2] = None     # this timer ends here (returns False)
            if not self.read_pair_events():
                self.unwatch_pairing()
        return False

    def read_pair_events(self):
        """Read all that the controller told, and only then see what it means:
        while a slow BlueZ call kept us, a device may have failed to pair and
        paired after all. Returns False when the socket is gone (e.g. with its
        adapter)."""
        sock, state = self.pair_watch[0], self.pair_watch[3]
        while True:
            try:
                packet = sock.recv(260)
            except BlockingIOError:
                break
            except OSError as e:
                log("pairing: the controller's events ended: %s" % e)
                return False
            if not packet:
                return False
            state.feed(packet, self.clock())
        for what, addr in state.news(self.clock()):
            self.pair_news(what, addr)
        if state.no_key and not self.pair_watch[2]:
            self.pair_watch[2] = GLib.timeout_add(hidp.OLD_KEY_WAIT * 1000, self._on_pair_due, sock)
        return True

    def pair_news(self, what, addr):
        stale = {"stage": ipc.PAIR_STALE_PC, "addr": addr}
        if what == hidp.PairWatch.ANEW:
            if self.pair_info == stale:
                self.clear_progress()     # removed there, as the app said: the steps again
                self.publish()
            return
        # A failure matters only if bluetoothd still has the old pairing, and an
        # old key there only if it has none.
        failed = what == hidp.PairWatch.FAILED
        if (not self.device_prop(addr, "Icon") or self.is_accessory(addr)
                or self.is_paired(addr) != failed):
            return
        self.refresh_name(addr)
        if failed:
            log("%s %s pairs again, but its old pairing is still here: removing it, so that it "
                "works the next time" % (addr, self.device_name(addr)))
            self._remove_device(addr)
            if not self.is_paired(addr):
                self.set_pair_info(ipc.PAIR_RETRY, addr)
        elif self.pair_info != stale and not self.opening_addr():
            # (Once for all its tries. And never over another device, also one we
            # only guess: an old phone nearby must not end our calls to it.)
            log("%s %s only has an old pairing of this CardputerZero" % (addr, self.device_name(addr)))
            self.set_pair_info(ipc.PAIR_STALE_PC, addr)

    # ------------------------------------------------------------ L2CAP
    def l2cap_socket(self):
        return socket.socket(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET, socket.BTPROTO_L2CAP)

    # ---- our channels first
    # bluetoothd's input plugin listens on the same two PSMs, for the
    # keyboards, mice and gamepads of the CardputerZero itself. It binds them
    # to the adapter's address and we bind ours to any, so both can be there,
    # and the kernel (l2cap_global_chan_by_psm, the same in 6.12 and 6.18)
    # gives an incoming connection to the listener that was opened first. So
    # ours must be older:
    # - the unit starts airkeysd before bluetoothd (Before=, Type=notify);
    # - systemd keeps them open while airkeysd restarts (an update, a crash);
    # - and if bluetoothd was there before them, its plugin gets the PCs. It
    #   tells an unknown one that its "virtual cable" was unplugged, and a PC
    #   may then delete its pairing. So no PC is to find us then: our record
    #   is not published, our channels are closed, and the app says that the
    #   setup is needed. They are opened again when that bluetoothd is gone.
    def open_early(self):
        """Open them while bluetoothd is not there."""
        try:
            self.open_channels()
        except (OSError, dbus.DBusException):
            pass                          # bring_up tries again, and says why

    def open_channels(self):
        """Listen on both HID channels. Raises OSError (see listen)."""
        if len(self.servers) == len(CHANNELS):
            return
        kept = kept_channels() if not self.servers else {}
        for psm in CHANNELS:
            if psm not in self.servers:
                self.servers[psm] = self.listen(psm, kept.get(psm))
        self.first = all(psm in kept for psm in CHANNELS)
        self.are_first()

    def close_channels(self):
        for watch in self.server_watches:
            GLib.source_remove(watch)
        for s in self.servers.values():
            s.close()
        self.servers, self.server_watches = {}, []
        self.first, self.opened_under = False, None
        notify("FDSTOREREMOVE=1\nFDNAME=hid")

    def bluez_owner(self):
        """bluetoothd's own address on the bus (each one has another), ""
        while it is missing."""
        try:
            return str(self.bus.get_name_owner(BLUEZ))
        except dbus.DBusException as e:
            if dbus_error_name(e) != NO_OWNER:
                raise
            return ""

    def are_first(self):
        """Are our channels older than those of the running bluetoothd, and
        of every later one? They are unless it was there already when they
        had been opened (it takes its name before it opens its own). Then
        systemd keeps them: what it gives back is always first."""
        if not self.first and len(self.servers) == len(CHANNELS):
            owner = self.bluez_owner()
            if self.opened_under is None:
                self.opened_under = owner
            if not owner or owner != self.opened_under:
                self.first = True
                notify("FDSTORE=1\nFDNAME=hid", [self.servers[psm].fileno() for psm in CHANNELS])
        return self.first

    def listen(self, psm, s=None):
        """A listening HID channel (s: it is open already). Raises OSError
        (EADDRINUSE: another program has it; see bring_up)."""
        if s is None:
            s = self.open_channel(psm)
        self.server_watches.append(GLib.io_add_watch(s.fileno(), GLib.IO_IN, self._on_accept, s, psm))
        return s

    def open_channel(self, psm):
        s = self.l2cap_socket()
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind((BDADDR_ANY, psm))
            s.listen(1)
            s.setblocking(False)          # see _on_accept
        except OSError:
            s.close()
            raise
        return s

    def _on_accept(self, fd, cond, server, psm):
        try:
            sock, (addr, _) = server.accept()
        except BlockingIOError:
            # It is gone already: a host whose first channel was refused takes
            # the other one back. (Waiting here for the next host, airkeysd
            # answered nobody meanwhile: seen for 30 s.)
            return True
        except OSError as e:
            log("accept:", e)
            return True
        addr = addr.upper()
        log("incoming psm 0x%02x from %s" % (psm, addr))
        if self.beside_input and self.is_input_device(addr):
            sock.close()
            if psm == hidp.PSM_CONTROL:       # a device opens this one first
                self.pass_on(addr)
            return True
        why = self.refusal(addr)
        if why:
            log("refusing %s: %s" % (addr, why))
            sock.close()
            return True
        # A host that connects by itself wins over our own call.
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

    # ---- the keyboards, mice and gamepads of the CardputerZero itself
    # (Bluetooth Classic ones: the BLE ones use no such channels.) With our
    # channels first, they come to us when they reconnect by themselves. Asked
    # to, bluetoothd calls them back (pass_on), but not all of them can be
    # called. So AirKeys takes the channels of one that was there before any
    # PC only if the user says so: that is the Bluetooth setup.
    def must_ask(self):
        if self.known_hosts() or not any(map(self.is_input_device, self.bluez_devices())):
            return False
        log("an input device is paired with this CardputerZero, and no PC with AirKeys yet: "
            "the HID channels are left to it until the Bluetooth setup is done")
        return True

    def is_input_device(self, addr):
        """(By its major class: a keyboard with a touchpad has no "Icon".)"""
        return (addr not in self.known_hosts() and self.is_paired(addr)
                and int(self.device_prop(addr, "Class") or 0) >> 8 & 0x1F == 0x05
                and hidp.HID_UUID in (self.device_prop(addr, "UUIDs") or ()))

    def pass_on(self, addr):
        """It came to us, but it is for bluetoothd's input plugin."""
        log("%s %s is an input device: bluetoothd is asked to connect it"
            % (addr, self.device_name(addr)))
        try:
            self.bluez_iface(device_path(self.adapter_path, addr), DEVICE_IFACE).ConnectProfile(
                hidp.HID_UUID, reply_handler=lambda: log("%s: bluetoothd has it" % addr),
                error_handler=lambda e: log("%s: bluetoothd did not connect it: %s" % (addr, e)))
        except dbus.DBusException as e:
            log("%s: %s" % (addr, e))

    def refusal(self, addr):
        """Why addr may not open the keyboard channels now (None: it may).
        Whoever has them gets what is typed."""
        if self.host and addr != self.host:
            return "busy with %s" % self.host
        if not self.pairing:
            if self.wanted and self.wanted[2] and addr != self.wanted[0]:
                # (A phone comes back within a second of being let go of.)
                return "connecting to %s" % self.wanted[0]
            if addr in self.let_go_hosts:
                return "the user disconnected it"
            return None if self.is_known_host(addr) else "unknown"
        new = self.pair_info["addr"] if self.pair_info else None
        if addr in self.pair_addrs or addr == new:
            return None                   # it paired in this window (or it did, after PAIR_RETRY,
                                          # and BlueZ has not told yet)
        if addr in self.pair_dropped:
            return "let go of for pairing"
        if not self.is_new(addr):
            # A remembered one would end pairing mode, also under a device
            # that is pairing right now (the agent let it, BlueZ has not told).
            return "another device is being paired" if new or self.pair_addrs else None
        if self.opening_addr() and not self.pair_adopted:
            return "%s is being paired" % new
        return None

    def current_hosts(self):
        """The hosts that are connected, being called, or half connected."""
        hosts = {entry[0] for entry in self.pending.values()}
        if self.host:
            hosts.add(self.host)
        if self.connecting:
            hosts.add(self.connecting[0])
        return hosts

    def half_open(self, addr):
        return any(entry[0] == addr for entry in self.pending.values())

    def add_pending(self, psm, addr, sock):
        """Hold an incoming channel until the host opens the other one. One
        left alone (the link dropped, or the host gave up after colliding
        with our own connect) is closed when it hangs up or after
        PENDING_TIMEOUT, so it can't block reconnects for good."""
        self.drop_pending(psm)
        self.drop_pending_except(addr)    # another host's half: the newest wins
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

    def drop_pending_except(self, addr):
        for psm in [p for p, entry in self.pending.items() if entry[0] != addr]:
            self.drop_pending(psm)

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
            self.half_lost(entry[0])
            self.publish()
        return False

    def half_lost(self, addr):
        """addr opened one of its channels (which ended our own call), but not
        the other one. If a device is awaited, go on with it."""
        if self.pairing:
            if self.opening_addr() == addr:
                self.open_failed(addr, ipc.FAILED_REFUSED)
            self.keep_opening()
            self.adopt_connected()
        elif self.wanted and not (self.host or self.connecting or self.pending):
            if self.wanted[1]:
                self.reconnect(force=True)
            else:                         # WANTED_SECONDS are over
                self.connection_failed(self.wanted[0], ipc.FAILED_REFUSED)

    def attach(self, addr, ctrl, intr):
        self.detach(publish=False)
        self.ctrl, self.intr, self.host = ctrl, intr, addr
        for s in (ctrl, intr):
            # Never block the main loop on a stalled link: reports that don't
            # fit wait in self.outbox (see send_report).
            s.setblocking(False)
        self.control = hidp.ControlState()
        self.outbox.clear()
        if self.mouse:
            self.mouse.reset()
        self.watches["ctrl"] = GLib.io_add_watch(ctrl.fileno(), GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR,
                                                 self._on_ctrl)
        self.watches["intr"] = GLib.io_add_watch(intr.fileno(), GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR,
                                                 self._on_intr)
        if self.qos_us:
            # Once the PC has finished setting up the link.
            self.watches["qos"] = GLib.timeout_add(QOS_DELAY_MS, self._on_qos_due)
        # Is the controller still alive while this link is up? (On an idle
        # link nothing else would tell, see _on_link_watchdog.)
        self.watches["watchdog"] = GLib.timeout_add_seconds(CONNECTED_PROBE_INTERVAL,
                                                            self._on_link_watchdog)
        self.trust(addr)
        self.refresh_name(addr)
        self.cancel_wanted()
        self.end_let_go()
        self.connect_failed = None
        # The new PC gets the system chosen for it. A known PC that merely
        # reconnects during the pairing window keeps its own.
        new = self.pairing and (self.is_new(addr) or addr in self.pair_addrs
                                or (self.pair_info is not None and self.pair_info["addr"] == addr))
        self.unopened.discard(addr)
        if new:
            # Another device that paired in this window and never opened its
            # keyboard is not the one the user was adding, perhaps not even
            # theirs: it is not remembered, or it could take the keyboard once
            # this PC is away.
            for other in self.paired_now & self.unopened:
                log("%s paired in the same window but never connected: not kept" % other)
                self.unopened.discard(other)
                self.forget_host(other)
        self.remember_host(addr)
        if new:
            self.set_pc_system(addr, self.pair_system)
        self.save_state()
        if self.pairing:
            self.end_pairing()        # this is the new PC
        # A PC got through: the controller works after all. Probes it missed
        # before no longer count (two more misses in a row drop this link).
        self.probe_misses = 0
        if self.stuck:
            self.stuck = False
            log("a PC connected: the Bluetooth controller is no longer taken as stuck")
        # (With the WiFi/BT coexistence state, for reading the logs of a freeze.)
        log("connected to %s %s; WiFi/BT coexistence: %s"
            % (addr, self.device_name(addr), btcoex.describe()))
        self.publish()

    def detach(self, publish=True):
        if self.typing:
            # Before the outbox is cleared: a report still waiting in it never
            # reached the PC, so it is not counted as sent.
            self.cancel_typing(ipc.TYPED_LOST)
        for key in ("ctrl", "intr", "out", "mouse", "qos", "watchdog", "input_check"):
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
        if self.mouse:
            self.mouse.reset()
        self.control.clear_reports()      # the PC let go of everything with the link
        if was:
            log("disconnected from", was)
        if publish:
            self.publish()

    def disconnect(self, publish=True):
        """Drop the PC and any connection being set up, in either direction."""
        self.cancel_wanted()
        self.cancel_connecting()
        self.clear_pending()
        self.keep_opening()               # in pairing mode, which goes on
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
        # Not before Bluetooth is ready, or while it is off: it pages the PC
        # once it is. Not after the user disconnected, until they ask for it.
        if (not addr or not self.ready or self.radio_off or self.pairing or self.host
                or self.connecting or self.pending or self.let_go):
            return
        if self.stuck:
            # Paging would only queue more commands for a controller that
            # answers none. The key press (or "Reconnect") asks it again
            # instead, at most every PROBE_MIN_INTERVAL s: if it answers,
            # the page follows (probe_answered). A restarted chip is a new
            # adapter: bring_up pages the last PC then.
            self.probe_controller("a reconnect was asked for")
            return
        now = time.monotonic()
        if not force and now - self.last_reconnect < RECONNECT_MIN_INTERVAL:
            return
        self.last_reconnect = now
        if not self.is_paired(addr):
            log("last host", addr, "is no longer paired")
            if self.connection_failed(addr, ipc.FAILED_UNPAIRED):
                self.publish()
            return
        log("reconnecting to", addr)
        self.call_pc(addr)

    def connect_last(self):
        """The app's "connect" without an address."""
        addr = self.saved.get("last_host")
        if self.end_let_go():
            self.publish()
        if addr and self.ready and not self.radio_off and not self.pairing and not self.host:
            if self.connect_failed:
                self.connect_failed = None
                self.publish()            # so the app sees it if this one fails too
            if self.wanted:
                self.wanted[3] = True     # (it is always the last host's: see want)
            else:
                self.want(addr, alone=False, told=True)
        self.reconnect(force=True)

    def connect_device(self, addr):
        """The app's "connect" with an address: that remembered device and no
        other, even if another one is connected, connecting or being paired.
        From now on it is the one that is paged (by key presses too)."""
        addr = self.remembered(addr)
        if not addr:
            self.publish()
            return
        log("connecting to %s %s: the user chose it" % (addr, self.device_name(addr)))
        if self.pairing:
            self.end_pairing()
        self.end_let_go()
        self.connect_failed = None
        if self.host != addr:
            # Let go of the others. Its own call, or half connection, goes on.
            if self.connecting and self.connecting[0] != addr:
                self.cancel_connecting()
            self.drop_pending_except(addr)
            self.detach(publish=False)
            self.cancel_wanted()
            if self.ready and not self.radio_off:     # else it is paged once Bluetooth is
                self.want(addr, alone=True, told=True)
        self.remember_host(addr)
        self.save_state()
        self.publish()
        self.reconnect(force=True)

    # "Disconnect" means it. A key press used to call the last PC again, so the
    # user could not leave a PC alone and go on using the CardputerZero: not even
    # the keys to leave AirKeys. So from then on airkeysd calls nobody by itself
    # (let_go), whatever is typed, dictated or turned on, until the user asks
    # for a connection, a new device pairs, a PC connects by itself, or AirKeys
    # is opened again. It is kept here, not in the app: a key already on its way
    # when the app hears of it calls nobody either. And the device that was let
    # go of is refused for a short while, as a phone comes back within a second.
    # Afterwards it may connect by itself, as any other.
    def hang_up(self):
        """The app's "disconnect"."""
        hosts = self.current_hosts() or {self.saved.get("last_host")} - {None}
        if hosts and not self.pairing:    # (there it only ends a call to the new device)
            self.let_go = True
            self.let_go_hosts |= hosts
            if self.let_go_timer:
                GLib.source_remove(self.let_go_timer)
            self.let_go_timer = GLib.timeout_add_seconds(LET_GO_SECONDS, self._on_let_go_over)
        self.disconnect()

    def _on_let_go_over(self):
        self.let_go_timer = None      # this timer ends here (returns False)
        self.let_go_hosts = set()
        return False

    def end_let_go(self):
        """Returns True if it changes what the app is told."""
        if self.let_go_timer:
            GLib.source_remove(self.let_go_timer)
            self.let_go_timer = None
        self.let_go_hosts = set()
        was, self.let_go = self.let_go, False
        return was

    # What the user chose must not lose against a device that comes back by
    # itself. self.wanted is there while a connection to the last host goes on
    # that was asked for, until a PC attaches, the attempt fails or something
    # else is asked for. After WANTED_SECONDS the others may connect again (an
    # attempt still running then ends by itself).
    def want(self, addr, alone, told):
        """alone: other hosts are refused meanwhile. told: the app hears about
        it if it fails ("connect_failed")."""
        self.cancel_wanted()
        self.wanted = [addr, GLib.timeout_add_seconds(WANTED_SECONDS, self._on_wanted_expired),
                       alone, told]

    def cancel_wanted(self):
        if self.wanted and self.wanted[1]:
            GLib.source_remove(self.wanted[1])
        self.wanted = None

    def _on_wanted_expired(self):
        self.wanted[1] = None         # this timer ends here (returns False)
        self.wanted[2] = False
        if not (self.connecting or self.pending):
            self.wanted = None        # nothing runs (e.g. the chip does not answer)
        return False

    def connection_failed(self, addr, why):
        """A connection to addr failed, or could not start. Returns True if
        the app is to hear it (the caller publishes)."""
        if not self.wanted or self.wanted[0] != addr:
            return False              # nobody asked for it (e.g. a key press)
        told = self.wanted[3]
        self.cancel_wanted()
        if told:
            self.connect_failed = {"addr": addr, "why": why}
        return told

    def call_pc(self, addr):
        """Open the keyboard channels of addr ourselves: the control channel,
        then the interrupt one. attach() or call_failed() follows."""
        self.connect_failed = None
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
            self.call_failed(err)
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
            self.call_failed(err)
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
            # If it took the control channel, it is there.
            self.call_failed(errno.ECONNREFUSED if self.connecting[2] else errno.ETIMEDOUT)
        # A PC that is off or away fails sooner (page timeout, ~5 s); no
        # answer at all is how a stuck controller shows. Is it alive?
        self.controller_hint("a reconnect timed out")
        return False

    def call_failed(self, err):
        """Our call (self.connecting) failed with this errno."""
        addr = self.connecting[0]
        why = (ipc.FAILED_AWAY if err in AWAY_ERRNOS else
               ipc.FAILED_UNPAIRED if err in KEY_ERRNOS else ipc.FAILED_REFUSED)
        self.cancel_connecting()
        if self.pairing:
            self.open_failed(addr, why)
        else:
            self.connection_failed(addr, why)
        self.publish()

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
        if self.pair_info and self.pair_info["addr"] == addr:
            self.clear_progress()
        if self.wanted and self.wanted[0] == addr:
            self.cancel_wanted()
        if self.connect_failed and self.connect_failed["addr"] == addr:
            self.connect_failed = None
        if self.connecting and self.connecting[0] == addr:
            self.cancel_connecting()
        for psm in [p for p, entry in self.pending.items() if entry[0] == addr]:
            self.drop_pending(psm)
        self.keep_opening()               # in pairing mode, if another device is awaited
        self.pair_addrs.discard(addr)
        self.unopened.discard(addr)
        self.names.pop(addr, None)
        self.forget_host(addr)
        self.save_state()
        self.let_go_hosts.discard(addr)
        if not self.saved.get("last_host"):
            self.end_let_go()             # nobody is left to call
        if unplugged:
            # Removing the device drops the link: give the unplug time to go out.
            GLib.timeout_add(UNPLUG_GRACE_MS, self._remove_device, addr)
        else:
            self._remove_device(addr)
        self.publish()

    def _remove_device(self, addr):
        try:
            adapter = self.bluez_iface(self.adapter_path, "org.bluez.Adapter1")
            adapter.RemoveDevice(device_path(self.adapter_path, addr))
            log("removed", addr)
        except dbus.DBusException as e:
            log("remove device:", e)
            self.bluez_call_failed(e, "remove device")
        return False

    # ------------------------------------------------------------ reports
    @staticmethod
    def calls_pc(report_id, payload):
        """Does this input bring back a PC that is not connected? A key press
        does, not a release or modifier keys alone: the app's own shortcuts
        begin with those. Ctrl+Alt+Esc to choose a device in the menu would
        call the last one, and Enter on it then hang up instead of connecting."""
        return any(payload[2:] if report_id == hidp.REPORT_KEYBOARD else payload)

    def send_report(self, report_id, payload):
        if not self.intr:
            if self.calls_pc(report_id, payload):
                self.reconnect()
            return
        if not self.mouse:
            reports = [(report_id, payload)]
        elif report_id == hidp.REPORT_MOUSE:
            reports = [(report_id, p) for p in self.mouse.add(payload, self.clock())]
        else:
            # Mouse coalescing on: motion held back goes first, so reports
            # are only ever merged, never reordered.
            held = self.mouse.take(self.clock())
            reports = [(hidp.REPORT_MOUSE, p) for p in held] + [(report_id, payload)]
        self.queue_reports(reports)
        if self.mouse:
            self.arm_mouse_timer()
        self.probe_on_input()

    def queue_reports(self, reports):
        """Hand [(report_id, payload)] to the outbox, in order, and send."""
        for rid, payload in reports:
            self.control.current[rid] = bytes(payload)
            self.outbox.put(rid, payload)
        if reports and "out" not in self.watches:     # else already waiting for room
            self.flush_reports()

    def arm_mouse_timer(self):
        """Send held mouse motion when it is due (one timer at a time)."""
        due = self.mouse.deadline()
        if due is None or not self.intr or "mouse" in self.watches:
            return
        ms = max(1, int(math.ceil((due - self.clock()) * 1000)))
        self.watches["mouse"] = GLib.timeout_add(ms, self._on_mouse_due)

    def _on_mouse_due(self):
        self.watches.pop("mouse", None)   # this timer ends here (returns False)
        if self.intr:
            self.queue_reports([(hidp.REPORT_MOUSE, p) for p in self.mouse.due(self.clock())])
            self.arm_mouse_timer()        # still held: a button change moved the deadline
        return False

    # ------------------------------------------- QoS on the PC's link (knob)
    def _on_qos_due(self):
        self.watches.pop("qos", None)     # this timer ends here (returns False)
        if self.host:
            self.request_qos(self.host)
        return False

    def request_qos(self, addr):
        """Ask the controller for QoS on the PC's link (HCI QoS_Setup, see
        hidp.qos_setup_command) with latency AIRKEYS_QOS_US (10 ms by
        default), so the PC polls it more often and mouse reports no longer
        queue up in the controller. BlueZ has no API for it: a raw HCI socket,
        which needs CAP_NET_RAW (the unit grants it for this, the class of
        device and the controller probe). Never fatal: on any failure the
        link works as without it, and each kind of failure is logged once."""
        self.cancel_qos()
        sock = handle = None
        try:
            sock = self.hci_socket(hci_index(self.adapter_path))
            buf = self.hci_ioctl(sock, hidp.HCIGETCONNINFO, hidp.conn_info_request(addr))
            handle = hidp.conn_info_handle(buf)
            sock.setsockopt(hidp.SOL_HCI, hidp.HCI_FILTER, hidp.hci_event_filter(
                (hidp.EVT_CMD_STATUS, hidp.EVT_QOS_SETUP_COMPLETE), hidp.OP_QOS_SETUP))
            sock.setblocking(False)
            sock.send(hidp.qos_setup_command(handle, self.qos_us))
        except (OSError, ValueError) as e:
            if sock:
                sock.close()
            self.qos_note("QoS not requested: %s" % e)
            return
        log("QoS requested for %s: handle 0x%03x, latency %d us" % (addr, handle, self.qos_us))
        watch = GLib.io_add_watch(sock.fileno(), GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR,
                                  self._on_qos_event, sock)
        timer = GLib.timeout_add(QOS_REPLY_MS, self._on_qos_timeout, sock)
        self.qos = [sock, watch, timer, addr, handle]

    def hci_socket(self, dev):
        """A raw HCI socket on adapter number dev."""
        s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI)
        try:
            s.bind((dev,))
        except OSError:
            s.close()
            raise
        return s

    @staticmethod
    def hci_ioctl(sock, request, buf):
        fcntl.ioctl(sock.fileno(), request, buf, True)
        return buf

    def _on_qos_event(self, fd, cond, sock):
        if not self.qos or self.qos[0] is not sock:
            return False
        addr, handle = self.qos[3], self.qos[4]
        while True:
            try:
                packet = sock.recv(260)
            except BlockingIOError:
                return True
            except OSError as e:
                packet, why = b"", str(e)
            else:
                why = "socket closed"
            if not packet:
                self.qos[1] = None        # this watch ends here (returns False)
                self.qos_note("QoS answer not read: %s" % why)
                self.cancel_qos()
                return False
            reply = hidp.qos_reply(packet, handle)
            if reply is None or reply == ("status", 0):
                continue                  # not ours, or accepted: the result follows
            self.qos[1] = None            # this watch ends here (returns False)
            kind, value = reply
            if kind == "status":
                self.qos_note("QoS refused by the controller: status 0x%02x" % value)
            elif value["status"]:
                self.qos_note("QoS not granted: status 0x%02x" % value["status"])
            else:
                log("QoS for %s granted: latency %d us, token rate %d, peak bandwidth %d, "
                    "delay variation 0x%x" % (addr, value["latency"], value["token_rate"],
                                              value["peak_bandwidth"], value["delay_variation"]))
            self.cancel_qos()
            return False

    def _on_qos_timeout(self, sock):
        if self.qos and self.qos[0] is sock:
            self.qos[2] = None            # this timer ends here (returns False)
            self.qos_note("QoS: no answer from the controller")
            self.cancel_qos()
            self.controller_hint("no answer to QoS")
        return False

    def cancel_qos(self):
        if not self.qos:
            return
        sock, watch, timer = self.qos[:3]
        self.qos = None
        for source in (watch, timer):
            if source:
                GLib.source_remove(source)
        sock.close()

    def qos_note(self, text):
        """A QoS failure: harmless, so each kind is logged once, not at
        every reconnect."""
        if text not in self.qos_logged:
            self.qos_logged.add(text)
            log(text + " (the link works as without it)")

    # ------------------------------------------ is the controller alive?
    # On a CardputerZero the Bluetooth chip stopped answering HCI commands
    # (nothing, not even Read Local Version) on PC links that had been up for a
    # while. At times it was noticed only when airkeysd restarted during a
    # package install (the kernel: "command 0x0c24 tx timeout", the Write Class
    # of Device of set_device_class); where the logs show when, it had stopped
    # minutes earlier, about a minute after a bluetoothd avdtp error (see
    # below). In a later 4-hour test it froze twice on an idle link. bluetoothd
    # and airkeysd kept running, the reconnects timed out forever, and the app
    # said "press any key". A link that was up looked connected all along: on
    # an idle one the kernel sees nothing stalled, and with reports waiting it
    # drops it only after about 45 s.
    #
    # The cause is not proven. It is not the QoS request (QOS_US_DEFAULT): in
    # a 4-hour test on an idle link the chip froze once in the 2 h with it and
    # once in the 2 h without. Each freeze with a known time came within
    # about a minute of a bluetoothd "avdtp ... Transaction label doesn't
    # match" error, while the PC was streaming audio (A2DP) to the
    # CardputerZero (its default speaker) and the CardputerZero's WiFi ran on
    # 2.4 GHz on the same chip (a CYW43439: one radio and antenna for WiFi and
    # Bluetooth). On the first test day, with its WiFi on a 5 GHz USB adapter
    # (the chip doing Bluetooth only), it did not freeze. Likely cause:
    # WiFi/Bluetooth coexistence was off in the chip's NVRAM (btc_mode=0),
    # so Bluetooth frames got corrupted while the 2.4 GHz WiFi was busy; the
    # chip froze with it off while the PC played audio through the
    # CardputerZero, and with it on it did not in our tests (airkeys/btcoex.py
    # and its service now keep it on). Whatever the cause, airkeysd notices
    # a freeze and the app restarts the chip.
    #
    # So airkeysd probes the controller: PROBE_AFTER_READY s after Bluetooth
    # is ready; when a reconnect, a QoS request or a BlueZ call times out
    # (controller_hint); every CONNECTED_PROBE_INTERVAL s while a PC is
    # connected (_on_link_watchdog); and when the app's input goes to the PC
    # and no probe was answered in the last ACTIVE_PROBE_AGE s
    # (probe_on_input). PROBE_STRIKES probes in a row without an answer within
    # PROBE_REPLY_MS each make it "stuck": a connected PC's link is dropped
    # (nothing reaches it any more), the app is told (CONTROLLER_STUCK) and
    # restarts the chip, by itself or when the user asks, and no PC is paged
    # and pairing is refused meanwhile. A probe that answers, a PC that
    # connects, or our adapter going away or coming back (the chip restarted,
    # after which bring_up pages the last PC) ends it. So a freeze is noticed
    # at most ACTIVE_PROBE_AGE s plus PROBE_STRIKES probes after the first
    # input that follows it, and within about a minute on an idle link.

    def bluez_call_failed(self, exc, what):
        """A BlueZ call failed: if it timed out, the controller may be the cause."""
        if call_timed_out(exc):
            self.controller_hint("%s timed out" % what)

    def controller_hint(self, why):
        """Something suggests the controller stopped answering: probe it (at
        most every PROBE_MIN_INTERVAL s). A hint inside that interval is not
        dropped: one probe follows when the interval ends. The chip can
        freeze right after a probe answered (e.g. on the first page after
        Bluetooth became ready), and the next hint may only come with the
        user's next key press."""
        if not self.adapter_path:
            return
        wait = self.probe_wait()
        if wait <= 0:
            self.probe_controller(why)
        elif not (self.probe or self.probe_timer or self.stuck):
            # (One in flight, or one already due, will tell; while stuck,
            # every key press asks again by itself, see reconnect.)
            self.schedule_probe(wait, why)

    def probe_wait(self):
        """Seconds until the rate limit lets a probe go out (0: now)."""
        if self.probe_last is None:
            return 0
        return max(0, self.probe_last + PROBE_MIN_INTERVAL - self.clock())

    def schedule_probe(self, seconds, why="Bluetooth just became ready"):
        """(Re)arm the one delayed probe."""
        if self.probe_timer:
            GLib.source_remove(self.probe_timer)
        self.probe_timer = GLib.timeout_add_seconds(max(1, int(math.ceil(seconds))),
                                                    self._on_probe_due, why)

    def _on_probe_due(self, why):
        self.probe_timer = None       # this timer ends here (returns False)
        # Through the hint: a whole-second GLib timer may fire a little before
        # the rate limit ends, and then it is simply armed again.
        self.controller_hint(why)
        return False

    def _on_link_watchdog(self):
        """Every CONNECTED_PROBE_INTERVAL s while a PC is connected (armed in
        attach, removed in detach). On an idle link this is the only way to
        notice a frozen controller before the user types again; the app then
        restarts the chip in the background. A probe in flight, or one sent
        within PROBE_MIN_INTERVAL s, already tells."""
        if not self.host:
            self.watches.pop("watchdog", None)    # (detach removes it first)
            return False
        self.probe_controller("a PC is connected (checked every %d s)" % CONNECTED_PROBE_INTERVAL)
        return True

    def probe_age(self):
        """Seconds since the controller last answered a probe (inf: never)."""
        if self.probe_answer_at is None:
            return float("inf")
        return self.clock() - self.probe_answer_at

    def probe_on_input(self):
        """The app's input went to the connected PC: is the controller still
        alive? If no probe was answered in the last ACTIVE_PROBE_AGE s, probe
        now, or, if the rate limit holds it back, once that ends (through
        controller_hint: e.g. a PC got through right after a probe that went
        unanswered, and this is the user's only key press). If one was, check
        once that answer is ACTIVE_PROBE_AGE s old, unless another one comes
        first: the chip may have frozen right after it. So continuous typing
        costs at most one probe every ACTIVE_PROBE_AGE s, and a freeze is
        noticed at most ACTIVE_PROBE_AGE s plus PROBE_STRIKES probes after
        the input. Cheap: it runs for every report (mouse motion too)."""
        self.input_at = self.clock()
        self._check_after_input()

    def _check_after_input(self):
        """probe_on_input's check, also re-armed by _on_input_check."""
        if not self.host or self.stuck or self.probe or "input_check" in self.watches:
            return
        age = self.probe_age()
        if age >= ACTIVE_PROBE_AGE:
            self.controller_hint("the app sent input to the PC")
            return
        ms = int(math.ceil((ACTIVE_PROBE_AGE - age) * 1000))
        self.watches["input_check"] = GLib.timeout_add(max(1, ms), self._on_input_check,
                                                       self.probe_answer_at)

    def _on_input_check(self, answered_at):
        self.watches.pop("input_check", None)     # this timer ends here (returns False)
        if not self.host:
            return False
        if self.probe_answer_at == answered_at:
            # No answer since that input. Through the hint, so a timer that
            # fires a hair before the rate limit ends defers the probe instead
            # of dropping it.
            self.controller_hint("the app sent input to the PC")
        elif (self.input_at is not None and self.probe_answer_at is not None
              and self.input_at > self.probe_answer_at):
            # A newer answer came (e.g. the watchdog's), but input followed
            # it while this check was pending: the chip may have frozen after
            # that answer too, so check that one in turn.
            self._check_after_input()
        return False

    def probe_controller(self, why, confirm=False):
        """Ask the controller for its version (HCI Read Local Version
        Information, see hidp.read_local_version_command) over a raw HCI
        socket, without blocking: _on_probe_event or _on_probe_timeout
        follows. One probe at a time, and at most one every
        PROBE_MIN_INTERVAL s besides the confirming one (`confirm`), so a
        hint that repeats (every key press while stuck) costs nothing.
        Returns True if a probe went out. One that cannot go out (adapter
        down or gone, no CAP_NET_RAW) says nothing either way: it is noted
        in the log once, and the misses counted so far are forgotten."""
        if self.probe or not self.adapter_path:
            return False
        now = self.clock()
        if not confirm:
            if self.probe_last is not None and now - self.probe_last < PROBE_MIN_INTERVAL:
                return False
            self.probe_last = now
        sock = None
        try:
            sock = self.hci_socket(hci_index(self.adapter_path))
            sock.setsockopt(hidp.SOL_HCI, hidp.HCI_FILTER, hidp.hci_event_filter(
                hidp.PROBE_EVENTS, hidp.OP_READ_LOCAL_VERSION))
            sock.setblocking(False)
            sock.send(hidp.read_local_version_command())
        except (OSError, ValueError) as e:
            if sock:
                sock.close()
            self.probe_misses = 0
            self.probe_note("controller probe not sent: %s" % e)
            return False
        watch = GLib.io_add_watch(sock.fileno(), GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR,
                                  self._on_probe_event, sock)
        timer = GLib.timeout_add(PROBE_REPLY_MS, self._on_probe_timeout, sock)
        self.probe = [sock, watch, timer, why]
        if self.probe_timer and not confirm:
            # A probe due later (after Bluetooth became ready, or a deferred
            # hint) would only ask again what this one asks now.
            GLib.source_remove(self.probe_timer)
            self.probe_timer = None
        return True

    def _on_probe_event(self, fd, cond, sock):
        if not self.probe or self.probe[0] is not sock:
            return False
        while True:
            try:
                packet = sock.recv(260)
            except BlockingIOError:
                return True
            except OSError as e:
                packet, why = b"", str(e)
            else:
                why = "socket closed"
            if not packet:
                # E.g. the adapter went away meanwhile: no answer either way.
                self.probe[1] = None      # this watch ends here (returns False)
                self.probe_misses = 0
                self.probe_note("controller probe not read: %s" % why)
                self.cancel_probe()
                return False
            reply = hidp.local_version_reply(packet)
            if reply is None:
                continue                  # not ours (another program's command)
            if self.fake_stuck:
                self.probe_note("AIRKEYS_FAKE_STUCK: the controller's answer is ignored")
                continue                  # as if it never came: the timeout follows
            self.probe[1] = None          # this watch ends here (returns False)
            self.cancel_probe()
            self.probe_answered(reply)
            return False

    def _on_probe_timeout(self, sock):
        if self.probe and self.probe[0] is sock:
            self.probe[2] = None          # this timer ends here (returns False)
            why = self.probe[3]
            self.cancel_probe()
            self.probe_missed(why)
        return False

    def cancel_probe(self):
        if not self.probe:
            return
        sock, watch, timer = self.probe[:3]
        self.probe = None
        for source in (watch, timer):
            if source:
                GLib.source_remove(source)
        sock.close()

    def probe_answered(self, reply):
        self.probe_misses = 0
        self.probe_answer_at = self.clock()
        if "manufacturer" in reply:
            self.probe_note("Bluetooth controller answers: HCI version %d, manufacturer 0x%04x"
                            % (reply["hci_version"], reply["manufacturer"]))
        if self.stuck:
            self.stuck = False
            log("the Bluetooth controller answers again")
            self.publish()
            # What the key press (or the user's "connect") that asked was for.
            self.reconnect(force=bool(self.wanted))

    def probe_missed(self, why):
        self.probe_misses += 1
        if self.stuck:
            return                    # already said, once
        if self.probe_misses < PROBE_STRIKES:
            # Maybe just busy: it must miss PROBE_STRIKES in a row.
            log("the Bluetooth controller did not answer within %d ms (probe: %s); asking again"
                % (PROBE_REPLY_MS, why))
            self.probe_controller(why, confirm=True)
            return
        self.stuck = True
        log("the Bluetooth controller answers no HCI command (%d probes, %d ms each): no PC is "
            "paged and pairing is refused until it answers again or its adapter is reset; the app "
            "restarts the chip (airkeys-zero-bluetooth reset-controller), and restarting the "
            "CardputerZero also fixes it; WiFi/BT coexistence: %s"
            % (PROBE_STRIKES, PROBE_REPLY_MS, btcoex.describe()))
        if self.host:
            # Nothing reaches that PC any more, yet its link would look up
            # for a long time (idle: forever; with reports waiting, until the
            # kernel gives up after about 45 s). Drop it now, so the app sees
            # no PC connected and restarts the chip; the last PC is paged
            # again once the controller answers or its adapter comes back.
            log("dropping the link to %s: the Bluetooth controller is not answering, so nothing "
                "reaches that PC; it is paged again once the chip answers or has been restarted"
                % self.host)
            self.detach(publish=False)
        # A page in progress would never end well; pairing mode is over on
        # our side (bluetoothd's settings are put back when the adapter is set
        # up again: no calls now that would only time out).
        self.cancel_wanted()
        self.cancel_connecting()
        if self.pairing:
            self.clear_pairing()
            log("pairing mode off (the controller is not answering)")
        self.publish()

    def controller_changed(self, why):
        """A new controller: our adapter went away, or one appeared. What the
        probes found out about the old one no longer holds, and the next probe
        is not held back by the rate limit. Returns True if it was taken as
        stuck until now (the app must hear the change)."""
        self.cancel_probe()
        if self.probe_timer:
            GLib.source_remove(self.probe_timer)
            self.probe_timer = None
        self.probe_misses = 0
        self.probe_last = self.probe_answer_at = None
        if not self.stuck:
            return False
        self.stuck = False
        log("the Bluetooth controller is no longer taken as stuck (%s)" % why)
        return True

    def probe_note(self, text):
        """Each kind of probe note is logged once, not at every probe."""
        if text not in self.probe_logged:
            self.probe_logged.add(text)
            log(text)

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

    # ------------------------------------------------- typing for the app
    def type_message(self, msg, fd):
        """A T message (ipc.typing): queue its reports for typing, or answer
        at once why not. Its reports are the typed text: never logged."""
        parsed = ipc.decode_typing(msg)
        if parsed is None:
            if not self.type_logged:
                self.type_logged = True
                log("typing message of %d bytes ignored: it takes 3 + 8 x 1..%d bytes "
                    "(logged once)" % (len(msg), ipc.MAX_TYPE_REPORTS))
            return
        batch_id, reports = parsed
        if not self.intr:
            # Unlike a key press, typing never pages the PC: the text was meant
            # for a PC that was there, and is no use typed seconds later.
            self.send_event(fd, ipc.typed(batch_id, ipc.TYPED_NOLINK, 0))
            return
        if self.typing and fd != self.type_owner:
            # Another app's typing would interleave letter by letter.
            self.cancel_typing(ipc.TYPED_CANCELLED)
        if self.type_queued + len(reports) > TYPE_QUEUE_MAX:
            log("typing batch %d refused: %d reports already queued" % (batch_id, self.type_queued))
            self.send_event(fd, ipc.typed(batch_id, ipc.TYPED_CANCELLED, 0))
            return
        idle = not self.typing
        self.typing.append([batch_id, reports, 0])
        self.type_queued += len(reports)
        if idle:
            self.type_owner, self.type_host = fd, self.host
            self.type_interval = TYPE_INTERVAL_MS
            self.type_step(starting=True)

    def type_step(self, starting=False):
        """Move the next report to the PC if the link took the last one, end
        the batches that are all through, and arm the next step."""
        if not self.intr or self.host != self.type_host:
            self.cancel_typing(ipc.TYPED_LOST)
            return
        if self.outbox or "out" in self.watches:
            # The last report still waits for room (EAGAIN): the link is
            # busy, so wait longer before the next one.
            if not starting:
                self.type_interval = min(TYPE_MAX_INTERVAL_MS, self.type_interval * 2)
        else:
            self.type_interval = max(TYPE_INTERVAL_MS, self.type_interval // 2)
            self.finish_typed()
            if self.typing:
                batch = self.typing[0]
                report = batch[1][batch[2]]
                batch[2] += 1
                self.type_queued -= 1
                self.send_report(hidp.REPORT_KEYBOARD, report)
                if not self.typing:
                    return            # the link died on that send (detach ended it)
                if not (self.outbox or "out" in self.watches):
                    self.finish_typed()   # it went at once: a last report ends its batch now
        if self.typing:
            self.type_timer = GLib.timeout_add(self.type_interval, self._on_type_timer)

    def _on_type_timer(self):
        self.type_timer = None        # this timer ends here (returns False)
        if self.typing:
            self.type_step()
        return False

    def finish_typed(self):
        """Answer 'done' for the batches at the head whose reports all went."""
        while self.typing and self.typing[0][2] == len(self.typing[0][1]):
            batch_id, reports, _ = self.typing.popleft()
            self.send_event(self.type_owner, ipc.typed(batch_id, ipc.TYPED_DONE, len(reports)))
        if not self.typing:
            self.type_owner = self.type_host = None

    def cancel_typing(self, result):
        """Stop typing: every batch still queued is answered with result
        (lost or cancelled) and how much of it went, and the keys it left
        pressed on the PC are released before anything else is sent."""
        if not self.typing:
            return
        if self.type_timer:
            GLib.source_remove(self.type_timer)
            self.type_timer = None
        batches, owner = list(self.typing), self.type_owner
        # State first: whatever runs below (a send that detaches, an app that
        # is dropped) finds no typing left to stop.
        self.typing.clear()
        self.type_queued = 0
        self.type_owner = self.type_host = None
        head_sent = batches[0][2]
        if result == ipc.TYPED_LOST and head_sent and self.outbox:
            head_sent -= 1            # its last report never left the outbox
        if result == ipc.TYPED_LOST:
            log("typing batch %d lost with the link after %d of %d reports"
                % (batches[0][0], head_sent, len(batches[0][1])))
        # (Not when lost: the PC let go of every key with the link.)
        if result != ipc.TYPED_LOST and self.intr \
                and any(self.control.current.get(hidp.REPORT_KEYBOARD, b"")):
            self.send_report(hidp.REPORT_KEYBOARD, bytes(hidp.REPORT_SIZES[hidp.REPORT_KEYBOARD]))
        for i, (batch_id, _, _) in enumerate(batches):
            self.send_event(owner, ipc.typed(batch_id, result, head_sent if i == 0 else 0))

    def send_event(self, fd, msg):
        """An event for the app on client fd (None: every client). One busy
        app (EAGAIN) gets it later, in order: an app waits for each typed
        event, and unlike a status no newer one would replace it."""
        targets = list(self.clients) if fd is None else [fd]
        for target in targets:
            if target not in self.clients:
                continue              # gone: nobody to tell
            if any(waiting == target for waiting, _ in self.events_waiting):
                self.queue_event(target, msg)     # behind the ones before it
                continue
            try:
                self.clients[target][0].send(msg)
            except BlockingIOError:
                self.queue_event(target, msg)
            except OSError:
                self.drop_client(target)

    def queue_event(self, fd, msg):
        if len(self.events_waiting) >= EVENT_BACKLOG_MAX:
            self.events_waiting.popleft()     # an app this far behind is stuck anyway
        self.events_waiting.append((fd, msg))
        if not self.event_timer:
            self.event_timer = GLib.timeout_add(EVENT_RETRY_MS, self._on_event_retry)

    def _on_event_retry(self):
        self.event_timer = None       # this timer ends here (returns False)
        waiting, self.events_waiting = self.events_waiting, collections.deque()
        busy = set()
        for fd, msg in waiting:
            if fd not in self.clients:
                continue              # gone (maybe dropped just now)
            if fd in busy:
                self.events_waiting.append((fd, msg))     # still in order
                continue
            try:
                self.clients[fd][0].send(msg)
            except BlockingIOError:
                busy.add(fd)          # still busy: its later events wait too
                self.events_waiting.append((fd, msg))
            except OSError:
                self.drop_client(fd)
        if self.events_waiting and not self.event_timer:
            self.event_timer = GLib.timeout_add(EVENT_RETRY_MS, self._on_event_retry)
        return False

    def drop_events(self, fd):
        """Forget the events waiting for a client that went away."""
        kept = [(f, m) for f, m in self.events_waiting if f != fd]
        if len(kept) != len(self.events_waiting):
            self.events_waiting = collections.deque(kept)
        if not self.events_waiting and self.event_timer:
            GLib.source_remove(self.event_timer)
            self.event_timer = None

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
        if not self.clients:
            self.end_let_go()             # AirKeys was opened again: as always
        self.clients[sock.fileno()] = (sock, watch)
        try:
            sock.send(ipc.fitted_status(self.status()))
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
        self.drop_events(fd)
        if self.typing and (fd == self.type_owner or not self.clients):
            # Nobody could stop that typing or hear how it ended any more.
            self.cancel_typing(ipc.TYPED_CANCELLED)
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
            self.handle_client(msg, fd)
            if self.clients.get(fd, (None,))[0] is not sock:
                return False          # dropped meanwhile (a status send failed)

    def handle_client(self, msg, fd=None):
        """One message from the app on client fd (None: no client to answer;
        typing events then go to every client)."""
        kind = msg[:1]
        report = {(b"K", 9): hidp.REPORT_KEYBOARD, (b"M", 6): hidp.REPORT_MOUSE,
                  (b"C", 3): hidp.REPORT_CONSUMER}.get((kind, len(msg)))
        if report is not None:
            if self.typing:
                # The app's own input would mix with the typed text: the
                # typing stops (its keys released first), then this goes.
                self.cancel_typing(ipc.TYPED_CANCELLED)
            self.send_report(report, msg[1:])
        elif kind == b"T":
            self.type_message(msg, fd)
        elif kind == b"J":
            cmd = ipc.decode_json(msg)
            if not isinstance(cmd, dict):
                return
            name = cmd.get("cmd")
            if name == "pair":
                self.set_pairing(bool(cmd.get("on", True)), cmd.get("system"))
            elif name == "connect" and "addr" in cmd:
                self.connect_device(cmd["addr"])
            elif name == "connect":
                self.connect_last()
            elif name == "disconnect":
                self.hang_up()
            elif name == "forget" and "addr" in cmd:
                addr = self.remembered(cmd["addr"])
                if addr:
                    self.forget(addr)
                else:
                    self.publish()
            elif name == "forget":
                self.forget(self.host or self.saved.get("last_host"))
            elif name == "system":
                # The connected PC, or else the one a key press would page.
                if self.set_pc_system(self.host or self.saved.get("last_host"), cmd.get("value")):
                    self.save_state()
                self.publish()        # also when refused: the app undoes its guess
            elif name == "status":
                self.publish()
            elif name == ipc.TYPE_STOP:
                self.cancel_typing(ipc.TYPED_CANCELLED)

    # ------------------------------------------------------------ main
    def run(self):
        log("%s daemon %s starting" % (APP_NAME, __version__))
        if self.mouse_min_ms != MOUSE_MIN_MS_DEFAULT:
            log("AIRKEYS_MOUSE_MIN_MS: %s" % (
                "at most one mouse-motion report every %d ms" % self.mouse_min_ms
                if self.mouse_min_ms else "mouse motion is not merged"))
        if self.qos_us != QOS_US_DEFAULT:
            log("AIRKEYS_QOS_US: QoS latency %s asked for on each PC's link"
                % ("%d us" % self.qos_us if self.qos_us else "not"))
        if self.fake_stuck:
            log("AIRKEYS_FAKE_STUCK: the Bluetooth controller's answers to the probe are ignored, "
                "so it is taken as stuck (a test; remove the knob afterwards)")
        # The HID channels before anything else: bluetoothd's start waits for
        # this (see "our channels first"), whatever comes of it.
        self.open_early()
        notify("READY=1")
        # Then the app's socket: it is served whatever state Bluetooth is in.
        self.serve()
        GLib.unix_signal_add(GLib.PRIORITY_HIGH, signal.SIGTERM, self.stop)
        GLib.unix_signal_add(GLib.PRIORITY_HIGH, signal.SIGINT, self.stop)
        self.profile = Profile(self.bus, PROFILE_PATH, self)
        # The agent is only registered while pairing mode is on, so the
        # system's own agent keeps handling every other pairing.
        self.agent = Agent(self.bus, AGENT_PATH, self)
        self.watch_bluez()
        self.bring_up()               # pages the last PC once ready
        self.loop.run()

    def stop(self):
        log("stopping")
        self.cancel_typing(ipc.TYPED_CANCELLED)
        if self.event_timer:
            GLib.source_remove(self.event_timer)
            self.event_timer = None
        self.release_everything()
        self.clear_pairing()
        self.disconnect(publish=False)
        self.end_let_go()
        self.cancel_qos()
        self.cancel_probe()
        if self.probe_timer:
            GLib.source_remove(self.probe_timer)
            self.probe_timer = None
        if self.radio_timer:
            GLib.source_remove(self.radio_timer)
            self.radio_timer = None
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
