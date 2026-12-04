"""Stand-in for airkeysd used by the on-device smoke test: serves the app socket,
reports a fake connected PC and throws every HID report away, so injected test
keys (and dictated text) never reach a real computer.

It also answers voice dictation's typing batches (T messages) as airkeysd
does: "done" once the batch would have been typed at airkeysd's pace (12 ms
per report), or "cancelled" when the app sends type_stop or any other key or
mouse report first. Its status says it can type ("features": ["type"]).

python3 scripts/fake_daemon.py /tmp/airkeys-test.sock [seconds]
"""

import json
import os
import select
import socket
import struct
import sys
import time

path = sys.argv[1]
seconds = float(sys.argv[2]) if len(sys.argv) > 2 else 60
STATUS = {"state": "connected", "host": "DESKTOP-PC", "addr": "00:11:22:33:44:55",
          "last_host": "DESKTOP-PC", "leds": 0, "passkey": None, "error": None,
          "system": "windows", "pcs": 1, "features": ["type"]}
REPORT = 8                  # bytes per keyboard report in a T message
MAX_REPORTS = 500           # per T message (ipc.MAX_TYPE_REPORTS)
PACE = 0.012                # s per report, airkeysd's base pace
try:
    os.unlink(path)
except FileNotFoundError:
    pass
server = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
server.bind(path)
server.listen(2)
clients = []
end = time.time() + seconds
pairing = False
typing = []                 # [client, batch id, reports, when it is "typed"], in order


def send_status():
    st = dict(STATUS)
    if pairing:
        st["state"] = "pairing"
    for c in clients:
        try:
            c.send(b"J" + json.dumps(st).encode())
        except OSError:
            pass


def typed(client, batch, result, sent):
    try:
        client.send(b"J" + json.dumps({"ev": "typed", "id": batch, "result": result,
                                       "sent": sent}).encode())
    except OSError:
        pass


def type_batch(client, msg):
    """A T message: queued behind the batches already typing. A malformed
    one is dropped without an answer, as airkeysd does."""
    count, rest = divmod(len(msg) - 3, REPORT)
    if len(msg) < 3 or rest or not 1 <= count <= MAX_REPORTS:
        return
    batch, = struct.unpack_from("<H", msg, 1)
    start = typing[-1][3] if typing else time.monotonic()
    typing.append([client, batch, count, start + count * PACE])


def cancel_typing(result="cancelled"):
    """Everything still typing stops; the first batch counts what it sent."""
    now = time.monotonic()
    for k, (client, batch, count, done_at) in enumerate(typing):
        sent = 0
        if k == 0:
            sent = max(0, min(count, count - int((done_at - now) / PACE)))
        typed(client, batch, result, sent)
    del typing[:]


def typing_tick():
    now = time.monotonic()
    while typing and typing[0][3] <= now:
        client, batch, count, _ = typing.pop(0)
        typed(client, batch, "done", count)


while time.time() < end:
    wait = 0.5
    if typing:
        wait = max(0.0, min(wait, typing[0][3] - time.monotonic()))
    ready, _, _ = select.select([server] + clients, [], [], wait)
    for s in ready:
        if s is server:
            c, _ = server.accept()
            clients.append(c)
            send_status()
            continue
        msg = s.recv(4096)
        if not msg:
            clients.remove(s)
            if any(t[0] is s for t in typing):
                cancel_typing()
            continue
        kind = msg[:1]
        if kind == b"T":
            type_batch(s, msg)
        elif kind in (b"K", b"M", b"C"):
            cancel_typing()         # any other report stops typing in flight
        elif kind == b"J":
            cmd = json.loads(msg[1:])
            if cmd.get("cmd") == "type_stop":
                cancel_typing()
                continue
            if cmd.get("cmd") == "pair":
                pairing = bool(cmd.get("on"))
                if pairing:
                    cancel_typing("lost")   # pairing mode drops the PC's link
            elif cmd.get("cmd") == "system" and cmd.get("value") in ("windows", "linux"):
                STATUS["system"] = cmd["value"]
            send_status()
    typing_tick()
os.unlink(path)
