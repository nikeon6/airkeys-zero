"""Stand-in for airkeysd used by the on-device smoke test: serves the app socket,
reports a fake connected PC and throws every HID report away, so injected test
keys never reach a real computer.

python3 scripts/fake_daemon.py /tmp/airkeys-test.sock [seconds]
"""

import json
import os
import select
import socket
import sys
import time

path = sys.argv[1]
seconds = float(sys.argv[2]) if len(sys.argv) > 2 else 60
STATUS = {"state": "connected", "host": "DESKTOP-PC", "addr": "00:11:22:33:44:55",
          "last_host": "DESKTOP-PC", "leds": 0, "passkey": None, "error": None,
          "system": "windows", "pcs": 1}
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


def send_status():
    st = dict(STATUS)
    if pairing:
        st["state"] = "pairing"
    for c in clients:
        try:
            c.send(b"J" + json.dumps(st).encode())
        except OSError:
            pass


while time.time() < end:
    ready, _, _ = select.select([server] + clients, [], [], 0.5)
    for s in ready:
        if s is server:
            c, _ = server.accept()
            clients.append(c)
            send_status()
            continue
        msg = s.recv(4096)
        if not msg:
            clients.remove(s)
            continue
        if msg[:1] == b"J":
            cmd = json.loads(msg[1:])
            if cmd.get("cmd") == "pair":
                pairing = bool(cmd.get("on"))
            elif cmd.get("cmd") == "system" and cmd.get("value") in ("windows", "linux"):
                STATUS["system"] = cmd["value"]
            send_status()
os.unlink(path)
