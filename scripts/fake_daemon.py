"""Stand-in for airkeysd used by the on-device smoke test: serves the app socket,
reports a fake connected PC and throws every HID report away, so injected test
keys (and dictated text) never reach a real computer.

It also answers voice dictation's typing batches (T messages) as airkeysd
does: "done" once the batch would have been typed at airkeysd's pace (12 ms
per report), or "cancelled" when the app sends type_stop or any other key or
mouse report first. Its status says it can type and has a list of devices
("features": ["type", "devices"]).

Its devices (the app's Devices page): DESKTOP-PC, connected; LAPTOP, which
connects CALL_SECONDS after the app asks for it; and PHONE, which is away (the
app gets "connect_failed"). They can be disconnected and forgotten too: after
"disconnect" no key calls a device ("let_go"), until the app asks for one or
AirKeys is opened again.
Pairing mode shows the app every stage in turn, STAGE_SECONDS each: none yet (the
instructions), then "paired", "opening", "no_keyboard", "stale_pc" and "retry";
then the new one, NEW-PC, connects. It is in the list since it paired, and
connects at once if pairing mode is left after that.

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
REPORT = 8                  # bytes per keyboard report in a T message
MAX_REPORTS = 500           # per T message (ipc.MAX_TYPE_REPORTS)
PACE = 0.012                # s per report, airkeysd's base pace
CALL_SECONDS = 2            # from "connect" until a device answers (or does not)
STAGE_SECONDS = 3           # each stage of pairing mode
STAGES = (None, "paired", "opening", "no_keyboard", "stale_pc", "retry")
SYSTEMS = ("windows", "linux", "android")
NEW_PC = "00:11:22:33:44:88"
AWAY = "00:11:22:33:44:77"
NAMES = {"00:11:22:33:44:55": "DESKTOP-PC", "00:11:22:33:44:66": "LAPTOP", AWAY: "PHONE",
         NEW_PC: "NEW-PC"}
try:
    os.unlink(path)
except FileNotFoundError:
    pass
server = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
server.bind(path)
server.listen(2)
clients = []
end = time.time() + seconds
devices = ["00:11:22:33:44:55", "00:11:22:33:44:66", AWAY]   # the last used first
systems = {}                # address -> its system (the others: Windows)
host = devices[0]           # the connected one
calling = None              # [address, when it answers]
failed = None               # "connect_failed"
let_go = False              # the user disconnected: no key calls a device
pairing = None              # [when it began, the system chosen for the new PC]
shown = None                # the stage the apps know of
typing = []                 # [client, batch id, reports, when it is "typed"], in order


def stage():
    """The stage pairing mode is at: an index in STAGES (past the last one:
    the new PC connects)."""
    return int((time.monotonic() - pairing[0]) / STAGE_SECONDS)


def status():
    def entry(addr, **more):
        return dict({"addr": addr, "name": NAMES[addr]}, **more)

    def state(addr):
        return "connected" if addr == host else "connecting" if calling and calling[0] == addr else None

    info = STAGES[min(stage(), len(STAGES) - 1)] if pairing else None
    last = devices[0] if devices else None
    return {"state": "pairing" if pairing else "connected" if host else
            "connecting" if calling else "idle",
            "host": NAMES.get(host), "addr": host, "last_host": NAMES.get(last),
            "leds": 0, "passkey": None, "error": None, "adapter": "cardputerzero",
            "version": "fake",
            "system": systems.get(last, "windows") if last else None, "pcs": len(devices),
            "features": ["type", "devices"],
            "devices": [entry(addr, state=state(addr)) for addr in devices],
            "pair_info": entry(NEW_PC, stage=info) if info else None,
            "connect_failed": failed, "let_go": let_go and not pairing}


def send_status():
    msg = b"J" + json.dumps(status()).encode()
    for c in clients:
        try:
            c.send(msg)
        except OSError:
            pass


def use(addr):
    """addr is the last used one from now on."""
    if addr in devices:
        devices.remove(addr)
    devices.insert(0, addr)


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
    if not host:
        typed(client, batch, "nolink", 0)
        return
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


def drop():
    """Let go of the connected device, and of one being called."""
    global host, calling
    cancel_typing("lost")
    host = calling = None


def call(addr):
    """Connect to addr: connection_tick() has the result."""
    global calling, failed, let_go
    if addr in devices and addr != host:
        let_go = False
        drop()
        use(addr)
        calling, failed = [addr, time.monotonic() + CALL_SECONDS], None


def connection_tick():
    """What became of a call, and pairing mode's stages."""
    global host, calling, failed, pairing, shown, let_go
    now = time.monotonic()
    if calling and now >= calling[1]:
        addr, calling = calling[0], None
        if addr == AWAY:
            failed = {"addr": addr, "name": NAMES[addr], "why": "away"}
        else:
            host = addr
        send_status()
    at = stage() if pairing else None
    if at:                          # it is remembered as soon as it pairs
        use(NEW_PC)
        systems[NEW_PC] = pairing[1]
        let_go = False
    if at is not None and at >= len(STAGES):
        host, pairing, failed = NEW_PC, None, None
    if at != shown:
        shown = at
        send_status()


def command(cmd):
    global host, pairing, failed, let_go
    name, addr = cmd.get("cmd"), cmd.get("addr")
    if name == "type_stop":
        cancel_typing()
        return
    if name == "pair" and cmd.get("on"):
        drop()                      # pairing mode lets go of the PC
        pairing = [time.monotonic(), cmd["system"] if cmd.get("system") in SYSTEMS else "windows"]
    elif name == "pair" and pairing:
        pairing = None
        host = devices[0] if devices and not let_go else None       # back at once
    elif name == "connect" and ("addr" not in cmd or addr in devices):
        if "addr" in cmd:
            pairing = None
        if not pairing and devices:
            call(addr or devices[0])
    elif name == "disconnect":
        let_go = let_go or bool(devices) and not pairing
        drop()
    elif name == "forget" and devices and ("addr" not in cmd or addr in devices):
        addr = addr or devices[0]
        if addr == host or (calling and addr == calling[0]):
            drop()
        if failed and failed["addr"] == addr:
            failed = None
        devices.remove(addr)
        let_go = let_go and bool(devices)
    elif name == "system" and cmd.get("value") in SYSTEMS and devices:
        systems[devices[0]] = cmd["value"]
    send_status()


while time.time() < end:
    wait = 0.1 if calling or pairing else 0.5
    if typing:
        wait = max(0.0, min(wait, typing[0][3] - time.monotonic()))
    ready, _, _ = select.select([server] + clients, [], [], wait)
    for s in ready:
        if s is server:
            c, _ = server.accept()
            let_go = let_go and bool(clients)       # (AirKeys opened again)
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
            pressed = any(msg[3:] if kind == b"K" else msg[1:])     # (not only Ctrl, Alt...)
            if pressed and devices and not (host or calling or pairing or let_go):
                call(devices[0])    # a key press brings the PC back
                send_status()
        elif kind == b"J":
            command(json.loads(msg[1:]))
    typing_tick()
    connection_tick()
os.unlink(path)
