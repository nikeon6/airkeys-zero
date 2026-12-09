"""Bluetooth HID profile pieces: report descriptor, SDP record, the HIDP
control-channel protocol, the link tuning airkeysd can be asked for
(mouse-motion coalescing, the raw HCI QoS request) and the raw HCI probe that
tells whether the Bluetooth controller still answers. Pure Python, no BlueZ,
so it can be unit tested."""

import struct

PSM_CONTROL = 0x11
PSM_INTERRUPT = 0x13

REPORT_KEYBOARD = 1
REPORT_MOUSE = 2
REPORT_CONSUMER = 3

REPORT_DESCRIPTOR = bytes([
    # Keyboard, report 1: modifiers, reserved, 6 keys; LED output report
    0x05, 0x01, 0x09, 0x06, 0xA1, 0x01, 0x85, REPORT_KEYBOARD,
    0x05, 0x07, 0x19, 0xE0, 0x29, 0xE7, 0x15, 0x00, 0x25, 0x01,
    0x75, 0x01, 0x95, 0x08, 0x81, 0x02,
    0x95, 0x01, 0x75, 0x08, 0x81, 0x01,
    0x95, 0x05, 0x75, 0x01, 0x05, 0x08, 0x19, 0x01, 0x29, 0x05, 0x91, 0x02,
    0x95, 0x01, 0x75, 0x03, 0x91, 0x01,
    0x95, 0x06, 0x75, 0x08, 0x15, 0x00, 0x26, 0xFF, 0x00,
    0x05, 0x07, 0x19, 0x00, 0x2A, 0xFF, 0x00, 0x81, 0x00,
    0xC0,
    # Mouse, report 2: 5 buttons, X, Y, wheel, horizontal pan
    0x05, 0x01, 0x09, 0x02, 0xA1, 0x01, 0x85, REPORT_MOUSE,
    0x09, 0x01, 0xA1, 0x00,
    0x05, 0x09, 0x19, 0x01, 0x29, 0x05, 0x15, 0x00, 0x25, 0x01,
    0x95, 0x05, 0x75, 0x01, 0x81, 0x02,
    0x95, 0x01, 0x75, 0x03, 0x81, 0x01,
    0x05, 0x01, 0x09, 0x30, 0x09, 0x31, 0x09, 0x38,
    0x15, 0x81, 0x25, 0x7F, 0x75, 0x08, 0x95, 0x03, 0x81, 0x06,
    0x05, 0x0C, 0x0A, 0x38, 0x02, 0x15, 0x81, 0x25, 0x7F,
    0x75, 0x08, 0x95, 0x01, 0x81, 0x06,
    0xC0, 0xC0,
    # Consumer control, report 3: one 16-bit usage (media keys)
    0x05, 0x0C, 0x09, 0x01, 0xA1, 0x01, 0x85, REPORT_CONSUMER,
    0x15, 0x00, 0x26, 0xFF, 0x03, 0x19, 0x00, 0x2A, 0xFF, 0x03,
    0x75, 0x10, 0x95, 0x01, 0x81, 0x00,
    0xC0,
])

REPORT_SIZES = {REPORT_KEYBOARD: 8, REPORT_MOUSE: 5, REPORT_CONSUMER: 2}
MOUSE_MAX = 127      # X, Y, wheel and pan are -127..127 (logical min 0x81, max 0x7F)

# HIDP message types (high nibble of the header byte)
HANDSHAKE, HID_CONTROL, GET_REPORT, SET_REPORT = 0x0, 0x1, 0x4, 0x5
GET_PROTOCOL, SET_PROTOCOL, GET_IDLE, SET_IDLE, DATA = 0x6, 0x7, 0x8, 0x9, 0xA

HS_SUCCESSFUL = 0x00
HS_ERR_INVALID_REPORT_ID = 0x02
HS_ERR_UNSUPPORTED_REQUEST = 0x03
HS_ERR_INVALID_PARAMETER = 0x04

CTRL_SUSPEND, CTRL_EXIT_SUSPEND, CTRL_VIRTUAL_CABLE_UNPLUG = 0x03, 0x04, 0x05

HID_UUID = "00001124-0000-1000-8000-00805f9b34fb"


def _text(value):
    return value.replace("&", "&amp;").replace("<", "&lt;").replace('"', "&quot;")


def sdp_record(name="AirKeys Zero", description="Keyboard and air mouse",
               provider="AirKeys Zero"):
    """SDP service record (BlueZ XML) for a combo keyboard + pointing device."""
    return f"""<?xml version="1.0" encoding="UTF-8" ?>
<record>
  <attribute id="0x0001"><sequence><uuid value="0x1124" /></sequence></attribute>
  <attribute id="0x0004">
    <sequence>
      <sequence><uuid value="0x0100" /><uint16 value="0x{PSM_CONTROL:04x}" /></sequence>
      <sequence><uuid value="0x0011" /></sequence>
    </sequence>
  </attribute>
  <attribute id="0x0005"><sequence><uuid value="0x1002" /></sequence></attribute>
  <attribute id="0x0006">
    <sequence><uint16 value="0x656e" /><uint16 value="0x006a" /><uint16 value="0x0100" /></sequence>
  </attribute>
  <attribute id="0x0009">
    <sequence><sequence><uuid value="0x1124" /><uint16 value="0x0101" /></sequence></sequence>
  </attribute>
  <attribute id="0x000d">
    <sequence>
      <sequence>
        <sequence><uuid value="0x0100" /><uint16 value="0x{PSM_INTERRUPT:04x}" /></sequence>
        <sequence><uuid value="0x0011" /></sequence>
      </sequence>
    </sequence>
  </attribute>
  <attribute id="0x0100"><text value="{_text(name)}" /></attribute>
  <attribute id="0x0101"><text value="{_text(description)}" /></attribute>
  <attribute id="0x0102"><text value="{_text(provider)}" /></attribute>
  <attribute id="0x0200"><uint16 value="0x0100" /></attribute>
  <attribute id="0x0201"><uint16 value="0x0111" /></attribute>
  <attribute id="0x0202"><uint8 value="0xc0" /></attribute>
  <attribute id="0x0203"><uint8 value="0x00" /></attribute>
  <attribute id="0x0204"><boolean value="true" /></attribute>
  <attribute id="0x0205"><boolean value="true" /></attribute>
  <attribute id="0x0206">
    <sequence>
      <sequence>
        <uint8 value="0x22" />
        <text encoding="hex" value="{REPORT_DESCRIPTOR.hex()}" />
      </sequence>
    </sequence>
  </attribute>
  <attribute id="0x0207">
    <sequence><sequence><uint16 value="0x0409" /><uint16 value="0x0100" /></sequence></sequence>
  </attribute>
  <attribute id="0x0209"><boolean value="true" /></attribute>
  <attribute id="0x020a"><boolean value="true" /></attribute>
  <attribute id="0x020b"><uint16 value="0x0100" /></attribute>
  <attribute id="0x020c"><uint16 value="0x0c80" /></attribute>
  <attribute id="0x020d"><boolean value="true" /></attribute>
  <attribute id="0x020e"><boolean value="false" /></attribute>
  <attribute id="0x020f"><uint16 value="0x0640" /></attribute>
  <attribute id="0x0210"><uint16 value="0x0320" /></attribute>
</record>
"""


def input_message(report_id, payload):
    """Interrupt-channel DATA|Input message for a report."""
    return bytes([0xA1, report_id]) + bytes(payload)


# HID_CONTROL | VIRTUAL_CABLE_UNPLUG, sent to the host when we forget it.
VIRTUAL_CABLE_UNPLUG_MSG = bytes([(HID_CONTROL << 4) | CTRL_VIRTUAL_CABLE_UNPLUG])


def mouse_fields(payload):
    """(buttons, dx, dy, wheel, pan) of a mouse report payload (5 bytes)."""
    return struct.unpack("<Bbbbb", bytes(payload))


def mouse_reports(buttons, dx, dy, wheel=0, pan=0):
    """Mouse report payloads that move by (dx, dy, wheel, pan) in all with
    these buttons. One report when it fits the report's range; else as many
    as the largest axis needs, in equal steps (the pointer keeps its path),
    adding up exactly: no movement is lost to clamping. Nothing to move: none."""
    motion = (dx, dy, wheel, pan)
    n = max((abs(v) + MOUSE_MAX - 1) // MOUSE_MAX for v in motion)
    return [struct.pack("<Bbbbb", buttons, *[(v * (i + 1)) // n - (v * i) // n for v in motion])
            for i in range(n)]


def add_mouse(first, second):
    """One report moving as far as `first` and then `second` (same buttons:
    the second's), or None when the sum does not fit the report's range."""
    a, b = mouse_fields(first), mouse_fields(second)
    total = [x + y for x, y in zip(a[1:], b[1:])]
    if any(abs(v) > MOUSE_MAX for v in total):
        return None
    return struct.pack("<Bbbbb", b[0], *total)


class MouseCoalescer:
    """At most one mouse-motion report per `interval` seconds, the movement
    of the reports in between added up. Off unless airkeysd is started with
    AIRKEYS_MOUSE_MIN_MS (a developer knob for an on-device A/B test).

    Why: while the pointer moves the app sends a report about every 12 ms,
    but a Windows PC polls the link about every 25 ms, so reports queue in
    the Bluetooth controller and arrive in bursts (micro-stutters). Fewer,
    larger reports carry the same movement.

    Nothing is lost or reordered, only merged: motion is summed and sent as
    soon as `interval` has passed since the last report (a sum beyond the
    report's range goes out as several reports). A button change is never
    delayed: the motion held so far goes first, with the old buttons, then
    the change itself. take() hands over the held motion before any other
    report (a key) is sent. Pure logic: the daemon supplies clock and timer.
    """

    SLACK = 0.001      # s: a timer that fires a hair early still counts as due

    def __init__(self, interval):
        self.interval = interval
        self.reset()

    def reset(self):
        """A new or lost link: the PC has no button held and nothing pending."""
        self.buttons = 0
        self.held = [0, 0, 0, 0]       # dx, dy, wheel, pan not sent yet
        self.last = None               # clock time of the last report sent

    def add(self, payload, now):
        """A mouse report from the app: the reports to send now (maybe none)."""
        buttons, *motion = mouse_fields(payload)
        if buttons != self.buttons:
            # The change as it came (its own motion split only if out of range).
            change = mouse_reports(buttons, *motion) or [struct.pack("<B4x", buttons)]
            out = self.take(now) + change
            self.buttons, self.last = buttons, now
            return out
        self.held = [h + m for h, m in zip(self.held, motion)]
        return self.due(now)

    def due(self, now):
        """The held motion if its interval is up (else nothing yet)."""
        if self.last is not None and now + self.SLACK < self.last + self.interval:
            return []
        return self.take(now)

    def take(self, now):
        """All the held motion, as reports to send now."""
        out = mouse_reports(self.buttons, *self.held)
        self.held = [0, 0, 0, 0]
        if out:
            self.last = now
        return out

    def deadline(self):
        """Clock time at which the held motion is due, or None if none is held.
        (Motion is only held after a report went out, so `last` is set.)"""
        if not any(self.held) or self.last is None:
            return None
        return self.last + self.interval


class Outbox:
    """Input reports waiting for room in the interrupt channel's send buffer.

    Keyboard and consumer reports are state the host must end up with (a lost
    key-up leaves the key held on the PC), so they are kept in order and a
    quick press + release is not lost either. Mouse movement is stale by the
    time there is room again: a queued mouse report is replaced by the next
    one unless its buttons differ, so clicks are kept but old movement is
    dropped. With `add_motion` (mouse coalescing on, see MouseCoalescer) the
    two are merged by adding their movement instead, so none is lost; one
    that would not fit the report's range is queued after it. Past `limit`
    (a link stalled for seconds) the queue collapses to the latest report of
    each kind, which is still the state the host must end up with; button
    changes in between are dropped. With `add_motion` the pointer's end
    position is state too: the mouse's report then carries all the queued
    movement (as several reports if it does not fit one).
    """

    def __init__(self, limit=32, add_motion=False):
        self.limit = limit
        self.add_motion = add_motion
        self.queue = []            # [(report_id, payload)], oldest first

    def __len__(self):
        return len(self.queue)

    def put(self, report_id, payload):
        payload = bytes(payload)
        if (report_id == REPORT_MOUSE and self.queue and self.queue[-1][0] == REPORT_MOUSE
                and self.queue[-1][1][:1] == payload[:1]):
            merged = add_mouse(self.queue[-1][1], payload) if self.add_motion else payload
            if merged is not None:
                self.queue[-1] = (report_id, merged)
                return
        self.queue.append((report_id, payload))
        if len(self.queue) > self.limit:
            self.queue = self.collapsed()

    def collapsed(self):
        """The queue past `limit`: the latest report of each kind, in the
        order of their last change; with `add_motion`, the mouse's moves by
        everything queued (see the class)."""
        latest = {}
        motion = [0, 0, 0, 0]
        for rid, data in self.queue:
            latest.pop(rid, None)              # keep the order of the last change
            latest[rid] = data
            if rid == REPORT_MOUSE:
                motion = [m + v for m, v in zip(motion, mouse_fields(data)[1:])]
        out = []
        for rid, data in latest.items():
            if rid == REPORT_MOUSE and self.add_motion:
                # The latest buttons; nothing to move: just them.
                out += [(rid, p) for p in mouse_reports(data[0], *motion)
                        or [bytes(data[:1]) + bytes(4)]]
            else:
                out.append((rid, data))
        return out

    def peek(self):
        return self.queue[0]

    def pop(self):
        return self.queue.pop(0)

    def clear(self):
        self.queue = []


class ControlState:
    """State the host can query or set over the control channel."""

    def __init__(self):
        self.protocol = 1          # 1 = report protocol, 0 = boot protocol
        self.idle = 0
        self.leds = 0              # bit0 NumLock, bit1 CapsLock, bit2 ScrollLock
        self.clear_reports()
        self.unplugged = False
        self.suspended = False

    def clear_reports(self):
        """All keys and buttons released: the host drops whatever was held
        when the link goes, so this is also the state after a disconnect."""
        self.current = {rid: bytes(n) for rid, n in REPORT_SIZES.items()}

    def handle_output(self, data):
        """An output report from the host (DATA|Output, 0xA2). Returns True if LEDs changed."""
        if len(data) >= 3 and data[1] == REPORT_KEYBOARD:
            old = self.leds
            self.leds = data[2]
            return old != self.leds
        return False

    def handle_control(self, msg):
        """Process one control-channel message; returns the reply bytes (or None)."""
        if not msg:
            return None
        kind, param = msg[0] >> 4, msg[0] & 0x0F
        if kind == HID_CONTROL:
            if param == CTRL_VIRTUAL_CABLE_UNPLUG:
                self.unplugged = True
            elif param == CTRL_SUSPEND:
                self.suspended = True
            elif param == CTRL_EXIT_SUSPEND:
                self.suspended = False
            return None
        if kind == SET_PROTOCOL:
            self.protocol = param & 0x01
            return bytes([HS_SUCCESSFUL])
        # GET_PROTOCOL / GET_IDLE answer with DATA of report type Other (0x0),
        # not Feature: strict hosts check the type.
        if kind == GET_PROTOCOL:
            return bytes([DATA << 4, self.protocol])
        if kind == SET_IDLE:
            self.idle = msg[1] if len(msg) > 1 else 0
            return bytes([HS_SUCCESSFUL])
        if kind == GET_IDLE:
            return bytes([DATA << 4, self.idle])
        if kind == SET_REPORT:
            report_type = param & 0x03
            if report_type == 0x02:          # output report: keyboard LEDs
                self.handle_output(bytes([0xA2]) + msg[1:])
                return bytes([HS_SUCCESSFUL])
            if report_type == 0x03:          # feature: we have none
                return bytes([HS_ERR_INVALID_REPORT_ID])
            return bytes([HS_ERR_INVALID_PARAMETER])
        if kind == GET_REPORT:
            report_type = param & 0x03
            if len(msg) < 2:
                return bytes([HS_ERR_INVALID_PARAMETER])
            rid = msg[1]
            if report_type == 0x01 and rid in self.current:
                return bytes([(DATA << 4) | 0x01, rid]) + self.current[rid]
            if report_type == 0x02 and rid == REPORT_KEYBOARD:
                return bytes([(DATA << 4) | 0x02, rid, self.leds])
            return bytes([HS_ERR_INVALID_REPORT_ID])
        if kind == DATA:
            if param == 0x02:
                self.handle_output(msg)
            return None
        return bytes([HS_ERR_UNSUPPORTED_REQUEST])


# ------------------------------------------------------------------- HCI QoS
# airkeysd asks the controller for QoS on a PC's link (AIRKEYS_QOS_US, 10 ms by
# default; see daemon.QOS_US_DEFAULT): HCI QoS_Setup with a latency target makes the PC poll the link
# more often than its default (~25 ms on Windows). BlueZ has no API for it,
# so it goes over a raw HCI socket. The packets below follow the Bluetooth
# Core spec (Vol 4 Part E 7.2.6, 7.7.13, 7.7.15) and Linux's
# <net/bluetooth/hci.h> / <net/bluetooth/hci_sock.h>.
HCI_COMMAND_PKT, HCI_EVENT_PKT = 0x01, 0x04
OP_QOS_SETUP = (0x02 << 10) | 0x0007      # OGF 0x02 link policy, OCF 0x0007: 0x0807
EVT_QOS_SETUP_COMPLETE, EVT_CMD_STATUS = 0x0D, 0x0F
QOS_BEST_EFFORT = 0x01
ACL_LINK = 0x01
SOL_HCI, HCI_FILTER = 0, 2
HCIGETCONNINFO = 0x800448D5               # _IOR('H', 213, int)


def qos_setup_command(handle, latency_us, service_type=QOS_BEST_EFFORT, token_rate=0,
                      peak_bandwidth=0, delay_variation=0xFFFFFFFF):
    """The QoS_Setup command packet for a raw HCI socket (packet type, opcode,
    length, then handle, flags, service type, token rate, peak bandwidth,
    latency in us, delay variation). The defaults are what was tested by
    hand on the device ("hcitool cmd 0x02 0x0007 ..."): best effort, no
    token rate or bandwidth asked, any delay variation."""
    params = struct.pack("<HBBIIII", handle & 0x0FFF, 0, service_type, token_rate,
                         peak_bandwidth, latency_us, delay_variation)
    return struct.pack("<BHB", HCI_COMMAND_PKT, OP_QOS_SETUP, len(params)) + params


def conn_info_request(addr):
    """Buffer for the HCIGETCONNINFO ioctl on the PC's address: struct
    hci_conn_info_req (address in Bluetooth byte order, link type ACL, padded
    to 8 bytes), then room for the struct hci_conn_info the kernel fills in."""
    parts = addr.split(":")
    if len(parts) != 6:
        raise ValueError("not a Bluetooth address: %r" % addr)
    bdaddr = bytes(int(p, 16) for p in reversed(parts))
    return bytearray(struct.pack("<6sBx", bdaddr, ACL_LINK) + bytes(16))


def conn_info_handle(buf):
    """The connection handle in a buffer HCIGETCONNINFO filled in."""
    return struct.unpack_from("<H", buf, 8)[0] & 0x0FFF


def hci_event_filter(events, opcode=0):
    """struct hci_ufilter for setsockopt(SOL_HCI, HCI_FILTER): HCI events only,
    only these event codes, and Command Status/Complete only for `opcode`."""
    mask = 0
    for code in events:
        mask |= 1 << code
    return struct.pack("<IIIH2x", 1 << HCI_EVENT_PKT, mask & 0xFFFFFFFF, mask >> 32, opcode)


def qos_reply(packet, handle):
    """What a packet read from the raw HCI socket says about our QoS_Setup on
    `handle`: ("status", code) for its Command Status (0 = accepted, the
    result follows), ("done", fields) for its QoS Setup Complete, else None."""
    packet = bytes(packet)
    if len(packet) < 3 or packet[0] != HCI_EVENT_PKT or len(packet) < 3 + packet[2]:
        return None
    code, params = packet[1], packet[3:3 + packet[2]]
    if (code == EVT_CMD_STATUS and len(params) >= 4
            and struct.unpack_from("<H", params, 2)[0] == OP_QOS_SETUP):
        return "status", params[0]
    if code == EVT_QOS_SETUP_COMPLETE and len(params) >= 21:
        status, h, _, service, token, peak, latency, delay = struct.unpack_from("<BHBBIIII", params)
        if h & 0x0FFF == handle:
            return "done", {"status": status, "service_type": service, "token_rate": token,
                            "peak_bandwidth": peak, "latency": latency, "delay_variation": delay}
    return None


# ------------------------------------------------------- is the controller alive?
# On a CardputerZero the Bluetooth controller (a BCM4343A2 on a UART) stopped
# answering HCI commands on PC links that had been up for a while, at times
# noticed only when a package install restarted airkeysd (see the "is the
# controller alive?" notes in daemon.py): the kernel logged "command 0x0c24 tx
# timeout" and every later command went unanswered, while bluetoothd and
# airkeysd kept running. The probe is the most harmless command there is, HCI
# Read Local Version Information (Core spec Vol 4 Part E 7.4.1): any answer to
# it, even an error status, means the controller is alive. airkeysd sends it
# without blocking (daemon.probe_controller), the root helper with a timeout
# (btreset.probe).
OP_READ_LOCAL_VERSION = (0x04 << 10) | 0x0001   # OGF 0x04 informational, OCF 0x0001: 0x1001
EVT_CMD_COMPLETE = 0x0E
PROBE_EVENTS = (EVT_CMD_COMPLETE, EVT_CMD_STATUS)   # for hci_event_filter(..., OP_READ_LOCAL_VERSION)


def read_local_version_command():
    """The Read Local Version Information command packet for a raw HCI
    socket: packet type, opcode, no parameters."""
    return struct.pack("<BHB", HCI_COMMAND_PKT, OP_READ_LOCAL_VERSION, 0)


def local_version_reply(packet):
    """What a packet read from the raw HCI socket says about our Read Local
    Version Information: None if it is not an answer to it, else a dict with
    the "status" (0 = success) and, for a successful Command Complete, the
    version fields ("hci_version", "hci_revision", "lmp_version",
    "manufacturer", "lmp_subversion"). Any answer means the controller is
    alive."""
    packet = bytes(packet)
    if len(packet) < 3 or packet[0] != HCI_EVENT_PKT or len(packet) < 3 + packet[2]:
        return None
    code, params = packet[1], packet[3:3 + packet[2]]
    # Command Complete: number of commands, opcode, then the return parameters.
    if (code == EVT_CMD_COMPLETE and len(params) >= 4
            and struct.unpack_from("<H", params, 1)[0] == OP_READ_LOCAL_VERSION):
        reply = {"status": params[3]}
        if params[3] == 0 and len(params) >= 12:
            hci_version, hci_revision, lmp_version, manufacturer, lmp_subversion = \
                struct.unpack_from("<BHBHH", params, 4)
            reply.update(hci_version=hci_version, hci_revision=hci_revision,
                         lmp_version=lmp_version, manufacturer=manufacturer,
                         lmp_subversion=lmp_subversion)
        return reply
    # Command Status (a controller that refuses the command): status first.
    if (code == EVT_CMD_STATUS and len(params) >= 4
            and struct.unpack_from("<H", params, 2)[0] == OP_READ_LOCAL_VERSION):
        return {"status": params[0]}
    return None


# ---------------------------------------------------- pairing, as the chip sees it
# BlueZ tells on D-Bus that a device paired, but not that or why it could not.
# The controller's own events do (Core spec Vol 4 Part E 7.7). From a device X:
#
#   it pairs anew       IO Capability Response(X), then IO Capability Request(X),
#                       ..., Simple Pairing Complete(X, 0)
#   the same, but we    bluetoothd refuses to replace a pairing it has
#   still have a key    (JustWorksRepairing = never): ..., Command Complete of User
#                       Confirmation Request Negative Reply, Simple Pairing
#                       Complete(X, error)
#   the same, but X     Simple Pairing Complete(X, error) alone: it says nothing
#   refuses             about our key
#   the same, but we    Connection Request(X), and before X could begin, our own
#   called X just then  try with our key gets Authentication Complete(key missing)
#   it uses an old key  the controller asks the kernel for X's key, the kernel has
#   that we don't have  none (Command Complete of Link Key Request Negative Reply),
#                       and nothing else comes: X gives up
#   we pair with X      the kernel has no key either, but IO Capability Request(X)
#                       follows at once, before anything goes to X
#   it uses a good key  Encryption Change(X's link, on), and none of the above
#
# The key itself is in another event (Link Key Notification, 0x18), which is
# never asked for.
EVT_CONNECTION_COMPLETE, EVT_CONNECTION_REQUEST, EVT_DISCONNECTION_COMPLETE = 0x03, 0x04, 0x05
EVT_AUTHENTICATION_COMPLETE, EVT_ENCRYPTION_CHANGE = 0x06, 0x08
EVT_PIN_CODE_REQUEST = 0x16
EVT_IO_CAPABILITY_REQUEST, EVT_IO_CAPABILITY_RESPONSE = 0x31, 0x32
EVT_SIMPLE_PAIRING_COMPLETE = 0x36
OP_LINK_KEY_NEG_REPLY = (0x01 << 10) | 0x000C       # OGF 0x01 link control, OCF 0x000C: 0x040C
OP_CONFIRM_NEG_REPLY = (0x01 << 10) | 0x002D        # ... User Confirmation Request: 0x042D
KEY_MISSING = 0x06          # an HCI error: the other side has no key
PAIR_EVENTS = (EVT_CONNECTION_COMPLETE, EVT_CONNECTION_REQUEST, EVT_DISCONNECTION_COMPLETE,
               EVT_AUTHENTICATION_COMPLETE, EVT_ENCRYPTION_CHANGE, EVT_CMD_COMPLETE,
               EVT_PIN_CODE_REQUEST, EVT_IO_CAPABILITY_REQUEST, EVT_IO_CAPABILITY_RESPONSE,
               EVT_SIMPLE_PAIRING_COMPLETE)     # for hci_event_filter() (it can tell the answers
                                                # to one command, not to the two we need)
OLD_KEY_WAIT = 2            # s without a new pairing after "no key": X only has its old one


class PairLink:
    """One device's link, as PairWatch sees it."""

    def __init__(self, handle, called_us):
        self.handle = handle
        self.called_us = called_us      # it opened the link
        self.used_key = False           # it is encrypted: both sides have the same key
        self.theirs = None              # did it start the pairing that goes on, or we? (None: none)
        self.refused = False            # this side refused that one


class PairWatch:
    """Follows the pairings other devices start, from HCI events: feed() takes
    each one, and news() gives what they mean once all of them were fed. Only
    links that came up while it watches count: of an older one it would not know
    how it began."""
    ANEW = "anew"           # it began to pair anew: it has no old key (any more)
    FAILED = "failed"       # it tried to pair anew, and the key we have was in the way
    OLD_KEY = "old_key"     # it only has the key of an old pairing, which we don't have

    def __init__(self):
        self.calls = set()      # addresses that are calling us
        self.links = {}         # address -> PairLink
        self.anew = set()       # addresses that began to pair anew
        self.failed = set()     # those whose last try failed, because of us
        self.no_key = {}        # address -> when the kernel first had no key for it

    def feed(self, packet, now):
        packet = bytes(packet)
        if len(packet) < 3 or packet[0] != HCI_EVENT_PKT or len(packet) < 3 + packet[2]:
            return
        code, params = packet[1], packet[3:3 + packet[2]]
        if code == EVT_CONNECTION_REQUEST and len(params) >= 10:
            if params[9] == ACL_LINK:
                self.calls.add(event_addr(params, 0))
        elif code == EVT_CONNECTION_COMPLETE and len(params) >= 10:
            addr = event_addr(params, 3)
            if params[9] == ACL_LINK:
                if params[0] == 0:
                    # (Its handle was another link's whose end was not read:
                    # what happens on it must never be told of that device.)
                    self.links.pop(self.addr_of(event_handle(params)), None)
                    self.links[addr] = PairLink(event_handle(params), addr in self.calls)
                self.calls.discard(addr)
        elif code == EVT_DISCONNECTION_COMPLETE and len(params) >= 3 and params[0] == 0:
            addr = self.addr_of(event_handle(params))
            if addr:
                link = self.links.pop(addr)
                if link.theirs and link.refused:
                    self.failed.add(addr)
        elif code == EVT_AUTHENTICATION_COMPLETE and len(params) >= 3 and params[0] == KEY_MISSING:
            # (We began this one.) A device that calls us in pairing mode, and
            # has no key to do anything else with, wants to pair.
            addr = self.addr_of(event_handle(params))
            if addr and self.links[addr].called_us:
                self.failed.add(addr)
        elif code == EVT_ENCRYPTION_CHANGE and len(params) >= 4 and params[0] == 0 and params[3]:
            addr = self.addr_of(event_handle(params))
            if addr:
                self.links[addr].used_key = True
        elif code == EVT_CMD_COMPLETE and len(params) >= 10:
            opcode, addr = struct.unpack_from("<H", params, 1)[0], event_addr(params, 4)
            if params[3] or addr not in self.links:
                pass
            elif opcode == OP_LINK_KEY_NEG_REPLY:
                self.no_key.setdefault(addr, now)
                self.anew.discard(addr)
            elif opcode == OP_CONFIRM_NEG_REPLY:
                self.links[addr].refused = True
        elif code == EVT_PIN_CODE_REQUEST and len(params) >= 6:
            self.no_key.pop(event_addr(params, 0), None)
        elif code in (EVT_IO_CAPABILITY_REQUEST, EVT_IO_CAPABILITY_RESPONSE) and len(params) >= 6:
            addr = event_addr(params, 0)
            self.no_key.pop(addr, None)
            self.failed.discard(addr)     # it tries again: this time counts
            link = self.links.get(addr)
            if link and link.theirs is None:
                # The side that starts it is asked first: we only get X's answer
                # before the question to us when X did. And a device that has
                # just used its key did not lose it: whatever it wants with
                # another one, the old one is still good.
                link.theirs = code == EVT_IO_CAPABILITY_RESPONSE and not link.used_key
                if link.theirs:
                    self.anew.add(addr)
        elif code == EVT_SIMPLE_PAIRING_COMPLETE and len(params) >= 7:
            addr = event_addr(params, 1)
            link = self.links.get(addr)
            if link:
                if link.theirs and link.refused and params[0]:
                    self.failed.add(addr)
                link.theirs, link.refused = None, False

    def addr_of(self, handle):
        return next((addr for addr, link in self.links.items() if link.handle == handle), None)

    def news(self, now):
        """[(ANEW, FAILED or OLD_KEY, address)], each once, in this order. An
        old key is told only when nothing follows it: some devices then pair
        anew, on the same link or on a new one, and others keep the link open
        for a while."""
        late = [addr for addr, since in self.no_key.items() if now - since >= OLD_KEY_WAIT]
        for addr in late:
            del self.no_key[addr]
        news = [(what, addr) for what, addrs in ((self.ANEW, sorted(self.anew)),
                                                 (self.FAILED, sorted(self.failed)),
                                                 (self.OLD_KEY, late)) for addr in addrs]
        self.anew, self.failed = set(), set()
        return news


def event_addr(params, at):
    """The address at this offset of an HCI event's parameters."""
    return ":".join("%02X" % b for b in reversed(params[at:at + 6]))


def event_handle(params):
    """The connection handle of an HCI event whose parameters begin with a
    status and a handle."""
    return struct.unpack_from("<H", params, 1)[0] & 0x0FFF
