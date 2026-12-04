"""Messages between the screen app (runs as the desktop user) and the Bluetooth
daemon (runs as the "airkeys-zero" system user). One SOCK_SEQPACKET Unix socket,
one message per packet:

    b"K" + 8 bytes      keyboard report
    b"M" + 5 bytes      mouse report (buttons, dx, dy, wheel, pan; signed)
    b"C" + 2 bytes      consumer usage, little endian (0 = released)
    b"J" + JSON         command (app -> daemon) or status (daemon -> app)

Commands: {"cmd": "pair", "on": bool, "system": "windows"|"linux"},
{"cmd": "connect"}, {"cmd": "disconnect"}, {"cmd": "forget"}, {"cmd": "status"},
{"cmd": "system", "value": "windows"|"linux"} (the connected, or else the last,
PC's operating system; the daemon answers with a status either way).

Status (daemon -> app): "state", "host", "addr", "last_host", "leds", "passkey",
"error", "adapter", "version", and since 0.2.0 "system" (the connected or else
last PC's system, null without a PC) and "pcs" (how many PCs are remembered).
"error" is null or a code the app translates: "hid_busy" while something else
holds the HID profile or channels (before the Bluetooth setup, bluetoothd's
input plugin), since 0.2.0 "hid_listen" (the HID channels cannot be
opened), and since 0.2.1 "bt_stuck" (the Bluetooth chip answers no command;
older apps show the code as is). "adapter" is null while airkeysd knows no
adapter (bluetoothd away, or the chip restarting).
Both sides ignore what they don't know: an older daemon ignores "system" (its
PCs count as Windows), and a status without "system" means Windows.

Typing (since 0.3.0, for voice dictation):

    b"T" + uint16 batch id (little endian) + 1..500 keyboard reports of 8 bytes

(see typing(); at most 4003 bytes, so it fits both ends' recv(4096)). airkeysd
types the reports itself, one at a time and paced (TYPE_INTERVAL_MS in
daemon.py, slower while the link is busy), so a long phrase never overflows
its HID outbox and loses keys. Batches from one app queue up in order.
{"cmd": "type_stop"} stops it. So does any K, M or C message from any app
(the keys it sends would mix with the typed text), the app that sent the
batches going away, the PC's link dropping, or another PC taking its place.
A T message while no PC is connected is refused at once ("nolink"): it never
pages the PC (a K message does).
For every batch the daemon answers the app that sent it (and only that app:
older apps would take it for a status) with an event, a J message with "ev":

    {"ev": "typed", "id": batch id, "result": "done"|"cancelled"|"lost"|"nolink",
     "sent": reports of this batch that went to the PC, counted from its start}

A stopped batch has its keys released before the next report. Events are not
statuses: an app must not replace its status with one (see is_event).
Since 0.3.0 the status also has "features": a list of what this airkeysd can
do besides the 0.2.x messages ("type": it takes T messages). An app checks it
before sending T: an older daemon ignores T and would never answer.
"""

import collections
import errno
import json
import os
import socket
import struct
import time

SOCKET_PATH = os.environ.get("AIRKEYS_SOCKET", "/run/airkeys-zero/hid.sock")

# Typing (see the module docstring).
KEY_REPORT_SIZE = 8         # a keyboard report: modifiers, reserved, 6 key usages
MAX_TYPE_REPORTS = 500      # per T message: 3 + 500 * 8 = 4003 bytes
MAX_BATCH_ID = 0xFFFF
TYPE_STOP = "type_stop"     # command("type_stop")
FEATURE_TYPE = "type"       # in the status' "features": airkeysd takes T messages
TYPED = "typed"             # the event's "ev"
TYPED_DONE = "done"         # every report of the batch went to the PC
TYPED_CANCELLED = "cancelled"   # type_stop, a K/M/C message, or too much queued
TYPED_LOST = "lost"         # the PC's link dropped (or another PC connected)
TYPED_NOLINK = "nolink"     # no PC connected when it came: nothing typed, no paging
TYPED_RESULTS = (TYPED_DONE, TYPED_CANCELLED, TYPED_LOST, TYPED_NOLINK)


def keyboard(report):
    return b"K" + bytes(report)


def clamp8(v):
    return max(-127, min(127, int(v)))


def mouse(buttons=0, dx=0, dy=0, wheel=0, pan=0):
    return b"M" + struct.pack("<Bbbbb", buttons & 0x1F, clamp8(dx), clamp8(dy),
                              clamp8(wheel), clamp8(pan))


def consumer(usage):
    return b"C" + struct.pack("<H", usage & 0xFFFF)


def command(cmd, **kw):
    kw["cmd"] = cmd
    return b"J" + json.dumps(kw).encode()


def status(**kw):
    return b"J" + json.dumps(kw).encode()


def typing(batch_id, reports):
    """A T message: airkeysd types these keyboard reports on the PC, paced.
    Raises ValueError for an empty or too long list, a report that is not
    exactly KEY_REPORT_SIZE bytes, or a batch id outside 0..MAX_BATCH_ID
    (the message carries no text: never put the reports in the error)."""
    reports = [bytes(r) for r in reports]
    if not 1 <= len(reports) <= MAX_TYPE_REPORTS:
        raise ValueError("a typing message takes 1 to %d reports, not %d"
                         % (MAX_TYPE_REPORTS, len(reports)))
    if any(len(r) != KEY_REPORT_SIZE for r in reports):
        raise ValueError("every keyboard report is %d bytes" % KEY_REPORT_SIZE)
    if not (isinstance(batch_id, int) and 0 <= batch_id <= MAX_BATCH_ID):
        raise ValueError("a batch id is a whole number from 0 to %d" % MAX_BATCH_ID)
    return b"T" + struct.pack("<H", batch_id) + b"".join(reports)


def decode_typing(msg):
    """(batch id, [reports]) of a T message, or None if it is malformed."""
    n, rest = divmod(len(msg) - 3, KEY_REPORT_SIZE)
    if msg[:1] != b"T" or rest or not 1 <= n <= MAX_TYPE_REPORTS:
        return None
    batch_id = struct.unpack_from("<H", msg, 1)[0]
    return batch_id, [bytes(msg[i:i + KEY_REPORT_SIZE])
                      for i in range(3, len(msg), KEY_REPORT_SIZE)]


def typed(batch_id, result, sent):
    """The daemon's answer to a T message (see the module docstring)."""
    return b"J" + json.dumps({"ev": TYPED, "id": batch_id, "result": result,
                              "sent": sent}).encode()


def is_event(obj):
    """Is a decoded J message from the daemon an event (not a status)?"""
    return isinstance(obj, dict) and "ev" in obj


def decode_json(msg):
    try:
        return json.loads(msg[1:].decode())
    except (ValueError, UnicodeDecodeError):
        return None


def connect(path=SOCKET_PATH):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    # Non-blocking before connect(): if the daemon is stalled with a full
    # listen backlog, connect() fails with EAGAIN (the app retries later)
    # instead of freezing the app while it holds the keyboard.
    s.setblocking(False)
    try:
        s.connect(path)
    except OSError:
        s.close()
        raise
    return s


class Outbox:
    """Messages the (non-blocking) daemon socket could not take yet.

    EAGAIN only means the daemon is behind (a congested Bluetooth link, a slow
    D-Bus call), not that it is gone. Messages are kept in order and sent when
    the socket is writable again, so no key press or release is lost. While a
    backlog exists, pure pointer motion is dropped: late motion is useless and
    would only add lag. A backlog over LIMIT means the daemon stopped reading;
    send() then raises OSError so the caller treats the connection as dead.
    """

    LIMIT = 256

    def __init__(self):
        self.queue = collections.deque()
        self.buttons = 0        # button byte of the last mouse message taken

    def __len__(self):
        return len(self.queue)

    def clear(self):
        self.queue.clear()
        self.buttons = 0

    def send(self, sock, msg):
        """Send msg now or queue it. Raises OSError (not EAGAIN) if the socket
        is dead or the backlog is too long."""
        if msg[:1] == b"M" and len(msg) == 6:
            motion_only = (msg[2] or msg[3]) and not (msg[4] or msg[5])
            if self.queue and motion_only and msg[1] == self.buttons:
                return
            self.buttons = msg[1]
        self.queue.append(msg)
        if len(self.queue) > self.LIMIT:
            self.clear()
            raise OSError(errno.ENOBUFS, "airkeysd is not reading")
        self.flush(sock)

    def flush(self, sock, deadline=None):
        """Send queued messages until the socket is full (or the monotonic
        deadline passes). Raises OSError (not EAGAIN) if the socket is dead."""
        while self.queue and (deadline is None or time.monotonic() < deadline):
            try:
                sock.send(self.queue[0])
            except BlockingIOError:
                return
            self.queue.popleft()
