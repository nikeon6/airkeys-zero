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
"""

import collections
import errno
import json
import os
import socket
import struct
import time

SOCKET_PATH = os.environ.get("AIRKEYS_SOCKET", "/run/airkeys-zero/hid.sock")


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
