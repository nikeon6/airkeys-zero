#!/usr/bin/env bash
# On-device smoke test: pauses APPLaunch, runs AirKeys Zero against a fake
# daemon (so no key ever reaches a real PC), injects key presses into the
# built-in keyboard and takes LCD screenshots. The user's settings are not
# touched (a temporary config directory is used). Updates are always the fake
# backend (AIRKEYS_UPDATE_TEST): no network, no sudo, nothing installed.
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
# One-time hints already seen, so no hint toast covers the screenshots (and
# the WiFi/BT coexistence info screen does not open at start; the fifth run
# shows it).
echo '{"shown": ["pc_system", "coex_info"]}' > "$CONF/hints.json"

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

python3 "$HERE/fake_daemon.py" "$SOCK" 120 &
FAKE=$!
sleep 0.5
[ -n "$LAUNCHER" ] && kill -STOP "$LAUNCHER"
# AIRKEYS_BT_STATE: the app pretends the Bluetooth setup state and never runs
# sudo, so the test can't change the system's Bluetooth. AIRKEYS_COEX_STATE
# does the same for WiFi/BT coexistence (pretend "on": its menu row shows,
# and nothing ever turns it off or on for real).
export AIRKEYS_SOCKET=$SOCK AIRKEYS_CONFIG_DIR=$CONF AIRKEYS_UPDATE_TEST=none
export AIRKEYS_COEX_STATE=on
AIRKEYS_BT_STATE=ready airkeys-zero 2>"$OUT/app.log" &
APP=$!
sleep 2.5
key 18; key 31; key 15; key 27; key 51; key 81; key 103; shot keyboard   # e s Tab @ & ' Up
key 29 56 50; shot mouse            # Ctrl+Alt+M -> mouse mode
key 29 56 50                        # back to keyboard
key 29 56 1; shot menu-top          # Ctrl+Alt+Esc -> menu
key 108; key 108; shot menu         # down to "motion"
key 103; key 103; key 28; shot pair-system   # Pair a new PC: Windows or Linux?
key 28; shot pair                   # Windows: the pairing steps
key 1; sleep 0.3                    # cancel pairing (back to the menu)
key 28; key 108; key 28; shot pair-linux      # again, choosing Linux
key 1; sleep 0.3; key 1             # cancel pairing, close menu
key 29 56 16; sleep 1               # Ctrl+Alt+Q -> exit
kill "$APP" 2>/dev/null
wait "$APP" 2>/dev/null
echo "app exit code: $?"
# Second run: the one-time Bluetooth setup screen (Esc = "not now").
AIRKEYS_BT_STATE=needed airkeys-zero 2>>"$OUT/app.log" &
APP=$!
sleep 2.5
shot setup
key 1; sleep 0.3; key 29 56 16; sleep 1
kill "$APP" 2>/dev/null
wait "$APP" 2>/dev/null
# Third run: a (pretend) newer version on offer. The fake asks for a password
# and then calls it wrong: nothing is ever installed.
AIRKEYS_BT_STATE=ready AIRKEYS_UPDATE_TEST=available:0.2.1 airkeys-zero 2>>"$OUT/app.log" &
APP=$!
sleep 3.5; shot main-update 0.2      # badge + one-time notice
key 29 56 1; shot menu-update        # menu: "Update to 0.2.1" above "Pair a new PC"
key 103; key 28; shot update         # the update screen
key 28; sleep 1; shot update-password
key 30 ; key 28; sleep 1; shot update-badpass
key 1; sleep 0.3; key 1; sleep 0.3   # cancel, close the menu
key 29 56 16; sleep 1
kill "$APP" 2>/dev/null
wait "$APP" 2>/dev/null
# Fourth run: progress and an error screen (pretend download, then a failure).
rm -f "$CONF/update.json"
AIRKEYS_BT_STATE=ready AIRKEYS_UPDATE_TEST=fail:install airkeys-zero 2>>"$OUT/app.log" &
APP=$!
sleep 3.5
key 29 56 1; key 103; key 28; key 28; sleep 1.3; shot update-working 0.1
sleep 4; shot update-error
key 1; sleep 0.3; key 1; sleep 0.3; key 29 56 16; sleep 1
kill "$APP" 2>/dev/null
wait "$APP" 2>/dev/null
# Fifth run: WiFi/BT coexistence. The one-time info screen (not seen yet),
# then its menu row and the "turn off?" screen, cancelled with Esc.
echo '{"shown": ["pc_system"]}' > "$CONF/hints.json"
AIRKEYS_BT_STATE=ready airkeys-zero 2>>"$OUT/app.log" &
APP=$!
sleep 2.5; shot coex-info
key 28; sleep 0.5                   # OK: to the main screen (a PC is known)
key 29 56 1; key 103; key 103; key 103; shot menu-coex   # up from Pair: Exit, Bluetooth setup, coexistence
key 28; shot coex-off               # "Turn coexistence off?"
key 1; sleep 0.3; key 1; sleep 0.3   # cancel, close the menu
key 29 56 16; sleep 1
kill "$APP" 2>/dev/null
wait "$APP" 2>/dev/null
[ -n "$LAUNCHER" ] && kill -CONT "$LAUNCHER"
kill "$FAKE" 2>/dev/null
rm -rf "$CONF"
ls "$OUT"
