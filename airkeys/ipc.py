"""Messages between the screen app (runs as the desktop user) and the Bluetooth
daemon (runs as the "airkeys-zero" system user). One SOCK_SEQPACKET Unix socket,
one message per packet:

    b"K" + 8 bytes      keyboard report
    b"M" + 5 bytes      mouse report (buttons, dx, dy, wheel, pan; signed)
    b"C" + 2 bytes      consumer usage, little endian (0 = released)
    b"J" + JSON         command (app -> daemon) or status (daemon -> app)

Commands: {"cmd": "pair", "on": bool, "system": "windows"|"linux"|"android"},
{"cmd": "connect"} (the last PC), {"cmd": "disconnect"} (and since 0.3.1 stay so,
see "let_go"), {"cmd": "forget"} (the connected, or else the last, PC),
{"cmd": "status"},
{"cmd": "system", "value": "windows"|"linux"|"android"} (the connected, or else
the last, PC's operating system, "android" since 0.3.1; the daemon answers with a
status either way).

Status (daemon -> app): "state", "host", "addr", "last_host", "leds", "passkey",
"error", "adapter", "version", and since 0.2.0 "system" (the connected or else
last PC's system, null without a PC) and "pcs" (how many PCs are remembered).
"error" is null or a code the app translates: "hid_busy" while something else
holds the HID profile or channels (before the Bluetooth setup, bluetoothd's
input plugin), since 0.2.0 "hid_listen" (the HID channels cannot be
opened), since 0.2.1 "bt_stuck" (the Bluetooth chip answers no command), and
since 0.3.1 "bt_off" (Bluetooth is turned off: nobody can connect or pair until
the user turns it on; everything else is set up, or another code would be
there). Older apps show a code they don't know as is. "adapter" is null while
airkeysd knows no adapter (bluetoothd away, or the chip restarting).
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
pages the PC (a K message with a key pressed does; modifiers alone do not, and
nothing does while "let_go" is true, see below).
For every batch the daemon answers the app that sent it (and only that app:
older apps would take it for a status) with an event, a J message with "ev":

    {"ev": "typed", "id": batch id, "result": "done"|"cancelled"|"lost"|"nolink",
     "sent": reports of this batch that went to the PC, counted from its start}

A stopped batch has its keys released before the next report. Events are not
statuses: an app must not replace its status with one (see is_event).
Since 0.3.0 the status also has "features": a list of what this airkeysd can
do besides the 0.2.x messages ("type": it takes T messages). An app checks it
before sending T: an older daemon ignores T and would never answer.

Devices (since 0.3.1, "devices" in "features"; before, the app knew only the
connected PC and the last one, and nothing of a PC that paired but did not open
its keyboard channels). Two commands take an address:

    {"cmd": "connect", "addr": A}   connect to that remembered device, letting
                                    go of the current one (and ending pairing
                                    mode); others are refused meanwhile
    {"cmd": "forget", "addr": A}    forget that one

Any other address than a remembered device's changes nothing; a status is sent
either way. The status has four new keys:

    "devices": the remembered devices, the connected (or else last) one first,
        then the most recently used, at most MAX_DEVICES:
        [{"addr": str, "name": str, "state": "connected"|"connecting"|null}]
    "pair_info": null, or in pairing mode what is known of the new device,
        {"stage": S, "addr": str, "name": str}. Only a device that pairs, or
        tries to, in this pairing mode: a computer that airkeysd calls on a
        guess (it had paired before, and is connected for its sound) is not
        told. It just connects, or not. The stages are PAIR_STAGES:
        "paired"       it paired; its keyboard channels are not open yet
        "opening"      airkeysd is calling its keyboard channels
        "no_keyboard"  it is paired, but they did not open at the first
                       attempts (airkeysd keeps trying in pairing mode)
        "stale_pc"     it still has an old pairing of this CardputerZero, to be
                       removed there before it is added again
        "retry"        we had an old pairing of it, removed just now: adding it
                       again on that device works
        The last two stay until a device pairs or pairing mode ends.
    "connect_failed": null, or the last connection the user asked for
        ("connect") that did not work, until the next attempt, a PC connecting
        or that device being forgotten: {"addr": str, "name": str, "why": W}:
        "away"      no answer (off, or out of range)
        "refused"   it answered, but did not take the connection
        "unpaired"  its pairing is gone, here or on that device, or the two
                    sides have a different one
    "let_go": true after {"cmd": "disconnect"}: the user wants no PC now, so
        airkeysd calls nobody, whatever it gets (K, M, C or T) and also when
        Bluetooth comes back. The device let go of is refused for some seconds
        if it comes back by itself; later it may. It ends (false) with
        {"cmd": "connect"}, with or without an address, with a device that
        pairs, with a PC that connects, and when an app connects to airkeysd
        while no other one is (AirKeys opened again). In pairing mode it is
        false, and as it was before if that ends without a new device.
        "connect" is always taken as the user's wish: an app must not send it
        for a key press or for dictation while this is true.

A name there has at most MAX_NAME characters, and less when the status would
not fit in one message of MAX_STATUS bytes (see fitted_status).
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

# Devices (see the module docstring).
FEATURE_DEVICES = "devices"     # in the status' "features": the four keys, "addr" in commands
MAX_DEVICES = 12                # in the status' "devices"
MAX_NAME = 48                   # characters of a device's name there
DEVICE_CONNECTED = "connected"  # a device's "state" (or null)
DEVICE_CONNECTING = "connecting"
PAIR_PAIRED = "paired"          # the stages of "pair_info"
PAIR_OPENING = "opening"
PAIR_NO_KEYBOARD = "no_keyboard"
PAIR_STALE_PC = "stale_pc"
PAIR_RETRY = "retry"
PAIR_STAGES = (PAIR_PAIRED, PAIR_OPENING, PAIR_NO_KEYBOARD, PAIR_STALE_PC, PAIR_RETRY)
FAILED_AWAY = "away"            # why, in "connect_failed"
FAILED_REFUSED = "refused"
FAILED_UNPAIRED = "unpaired"
FAILED_WHYS = (FAILED_AWAY, FAILED_REFUSED, FAILED_UNPAIRED)
MAX_STATUS = 4096               # bytes: the app's recv(), since 0.1.0
# Characters left of every name in a status that is too long, tried in turn.
# JSON writes a character as up to 12 bytes ("\ud83d\ude00"); at 12 characters
# the MAX_DEVICES names and the 5 others of a status always fit.
NAME_CUTS = (MAX_NAME, 32, 24, 16, 12)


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


def fitted_status(st):
    """The message for a status (a dict) in at most MAX_STATUS bytes, whatever
    the devices are called: what does not fit is cut from the end of every
    name in it. (An app's recv() would cut the message itself, and a cut JSON
    text is no status at all.)"""
    msg = status(**st)
    for chars in NAME_CUTS:
        if len(msg) <= MAX_STATUS:
            break
        msg = status(**cut_names(st, chars))
    return msg


def cut_names(st, chars):
    """A copy of a status whose names have at most `chars` characters."""
    def cut(entry):
        return dict(entry, name=entry["name"][:chars]) if entry else entry

    short = dict(st)
    for key in ("host", "last_host", "adapter"):
        if isinstance(st.get(key), str):
            short[key] = st[key][:chars]
    for key in ("pair_info", "connect_failed"):
        if key in st:
            short[key] = cut(st[key])
    if "devices" in st:
        short["devices"] = [cut(d) for d in st["devices"]]
    return short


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
