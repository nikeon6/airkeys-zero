#!/usr/bin/env bash
# On-device smoke test: pauses APPLaunch, runs AirKeys Zero against a fake
# daemon (so no key ever reaches a real PC), injects key presses into the
# built-in keyboard and takes LCD screenshots. The user's settings are not
# touched (a temporary config directory is used).
# Usage (on the CardputerZero): bash scripts/device_smoke_test.sh /tmp/shots [en|es]
set -u
OUT=${1:-/tmp/airkeys-shots}
UI_LANG=${2:-en}
mkdir -p "$OUT"
HERE=$(cd "$(dirname "$0")" && pwd)
KBD=/dev/input/cardputer-zero-internal
LAUNCHER=$(pgrep -f M5CardputerZero-APPLaunch | head -1)
SOCK=/tmp/airkeys-test.sock
CONF=$(mktemp -d)
LAYOUT=$([ "$UI_LANG" = es ] && echo es || echo us)

# Safety: injected keys go to whoever owns the keyboard. If the real AirKeys
# Zero (or anything else) has it, they would be typed on the paired PC.
if pgrep -f "^/usr/bin/python3 /usr/bin/airkeys-zero" >/dev/null; then
    echo "AirKeys Zero is open on the device: close it first." >&2; exit 2
fi
if ! python3 -c "
import fcntl, os, sys
fd = os.open('$KBD', os.O_RDONLY | os.O_NONBLOCK)
try:
    fcntl.ioctl(fd, 0x40044590, 1); fcntl.ioctl(fd, 0x40044590, 0)
except OSError:
    sys.exit(1)
"; then
    echo "The keyboard is grabbed by another program: not injecting keys." >&2; exit 2
fi
echo "{\"lang\": \"$UI_LANG\", \"layout\": \"$LAYOUT\"}" > "$CONF/settings.json"

key() {  # key <code> [<code>...]: press all, then release in reverse
    python3 - "$KBD" "$@" <<'EOF'
import os, struct, sys, time
fd = os.open(sys.argv[1], os.O_WRONLY)
ev = struct.Struct("llHHi")
codes = [int(c) for c in sys.argv[2:]]
def send(code, v):
    os.write(fd, ev.pack(0, 0, 1, code, v) + ev.pack(0, 0, 0, 0, 0))
for c in codes:
    send(c, 1); time.sleep(0.03)
time.sleep(0.05)
for c in reversed(codes):
    send(c, 0); time.sleep(0.03)
EOF
}
shot() { sleep "${2:-0.6}"; python3 "$HERE/fbshot.py" "$OUT/$1.png" >/dev/null; }

python3 "$HERE/fake_daemon.py" "$SOCK" 40 &
FAKE=$!
sleep 0.5
[ -n "$LAUNCHER" ] && kill -STOP "$LAUNCHER"
# AIRKEYS_BT_STATE: the app pretends the Bluetooth setup state and never runs
# sudo, so the test can't change the system's Bluetooth.
AIRKEYS_SOCKET=$SOCK AIRKEYS_CONFIG_DIR=$CONF AIRKEYS_BT_STATE=ready airkeys-zero 2>"$OUT/app.log" &
APP=$!
sleep 2.5
key 18; key 31; key 15; key 27; key 51; key 81; key 103; shot keyboard   # e s Tab @ & ' Up
key 29 56 50; shot mouse            # Ctrl+Alt+M -> mouse mode
key 29 56 50                        # back to keyboard
key 29 56 1; shot menu-top          # Ctrl+Alt+Esc -> menu
key 108; key 108; shot menu         # down to "motion"
key 103; key 103; key 28; shot pair # Pair a new PC
key 1; sleep 0.3; key 1             # cancel pairing, close menu
key 29 56 16; sleep 1               # Ctrl+Alt+Q -> exit
kill "$APP" 2>/dev/null
wait "$APP" 2>/dev/null
echo "app exit code: $?"
# Second run: the one-time Bluetooth setup screen (Esc = "not now").
AIRKEYS_SOCKET=$SOCK AIRKEYS_CONFIG_DIR=$CONF AIRKEYS_BT_STATE=needed airkeys-zero 2>>"$OUT/app.log" &
APP=$!
sleep 2.5
shot setup
key 1; sleep 0.3; key 29 56 16; sleep 1
kill "$APP" 2>/dev/null
wait "$APP" 2>/dev/null
[ -n "$LAUNCHER" ] && kill -CONT "$LAUNCHER"
kill "$FAKE" 2>/dev/null
rm -rf "$CONF"
ls "$OUT"
