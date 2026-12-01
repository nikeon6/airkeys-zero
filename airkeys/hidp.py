"""Bluetooth HID profile pieces: report descriptor, SDP record and the HIDP
control-channel protocol. Pure Python, no BlueZ, so it can be unit tested."""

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


class Outbox:
    """Input reports waiting for room in the interrupt channel's send buffer.

    Keyboard and consumer reports are state the host must end up with (a lost
    key-up leaves the key held on the PC), so they are kept in order and a
    quick press + release is not lost either. Mouse movement is stale by the
    time there is room again: a queued mouse report is replaced by the next
    one unless its buttons differ, so clicks are kept but old movement is
    dropped. Past `limit` the queue collapses to the latest report of each
    kind, which is still the state the host must end up with.
    """

    def __init__(self, limit=32):
        self.limit = limit
        self.queue = []            # [(report_id, payload)], oldest first

    def __len__(self):
        return len(self.queue)

    def put(self, report_id, payload):
        payload = bytes(payload)
        if (report_id == REPORT_MOUSE and self.queue and self.queue[-1][0] == REPORT_MOUSE
                and self.queue[-1][1][:1] == payload[:1]):
            self.queue[-1] = (report_id, payload)
            return
        self.queue.append((report_id, payload))
        if len(self.queue) > self.limit:
            latest = {}
            for rid, data in self.queue:
                latest.pop(rid, None)          # keep the order of the last change
                latest[rid] = data
            self.queue = list(latest.items())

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
