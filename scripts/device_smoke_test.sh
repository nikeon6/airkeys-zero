#!/usr/bin/env bash
# On-device smoke test: pauses APPLaunch, runs AirKeys Zero against a fake
# daemon (so no key ever reaches a real PC), injects key presses into the
# built-in keyboard and takes LCD screenshots. The user's settings are not
# touched (a temporary config directory is used). Updates are always the fake
# backend (AIRKEYS_UPDATE_TEST): no network, no sudo, nothing installed. Voice
# dictation is always pretend too (AIRKEYS_VOICE_TEST: no microphone, no
# speech model, no download; AIRKEYS_DESKTOP_TEST: the HDMI desktop is never
# really paused and sudo never runs), and the fake daemon throws the
# "dictated" text away like every other key.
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
# ready [<seconds more>]: waits until the app just started has the keyboard
# (nobody else can grab it), up to 20 s. Keys sent before that are lost to the
# app and go to whatever else reads the keyboard; if it never opens, none is
# sent.
ready() {
    if ! python3 - "$KBD" <<'EOF'
import fcntl, os, sys, time
end = time.monotonic() + 20
while time.monotonic() < end:
    fd = os.open(sys.argv[1], os.O_RDONLY | os.O_NONBLOCK)
    try:
        fcntl.ioctl(fd, 0x40044590, 1)
        fcntl.ioctl(fd, 0x40044590, 0)
    except OSError:
        sys.exit(0)
    finally:
        os.close(fd)
    time.sleep(0.2)
sys.exit(1)
EOF
    then
        echo "AirKeys Zero did not open: stopping here." >&2
        kill "$APP" "$FAKE" 2>/dev/null
        [ -n "$LAUNCHER" ] && kill -CONT "$LAUNCHER"
        rm -rf "$CONF"
        exit 3
    fi
    sleep "${1:-1}"
}

python3 "$HERE/fake_daemon.py" "$SOCK" 180 &
FAKE=$!
sleep 0.5
[ -n "$LAUNCHER" ] && kill -STOP "$LAUNCHER"
# AIRKEYS_BT_STATE: the app pretends the Bluetooth setup state and never runs
# sudo, so the test can't change the system's Bluetooth. AIRKEYS_COEX_STATE
# does the same for WiFi/BT coexistence (pretend "on": its menu row shows,
# and nothing ever turns it off or on for real).
export AIRKEYS_SOCKET=$SOCK AIRKEYS_CONFIG_DIR=$CONF AIRKEYS_UPDATE_TEST=none
export AIRKEYS_COEX_STATE=on
export AIRKEYS_VOICE_TEST=fake AIRKEYS_DESKTOP_TEST=available
AIRKEYS_BT_STATE=ready airkeys-zero 2>"$OUT/app.log" &
APP=$!
ready
key 18; key 31; key 15; key 27; key 51; key 81; key 103; shot keyboard   # e s Tab @ & ' Up
key 29 56 50; shot mouse            # Ctrl+Alt+M -> mouse mode
key 29 56 50                        # back to keyboard
key 29 56 1; shot menu-top          # Ctrl+Alt+Esc -> menu
key 108; key 108; key 28; shot menu # down to "Mouse", Enter: its page
key 1; key 103; key 103; key 28; shot pair-system   # back, up to Pair a new PC: Windows or Linux?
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
ready
shot setup
key 1; sleep 0.3; key 29 56 16; sleep 1
kill "$APP" 2>/dev/null
wait "$APP" 2>/dev/null
# Third run: a (pretend) newer version on offer. The fake asks for a password
# and then calls it wrong: nothing is ever installed.
AIRKEYS_BT_STATE=ready AIRKEYS_UPDATE_TEST=available:0.3.1 airkeys-zero 2>>"$OUT/app.log" &
APP=$!
ready 3.5; shot main-update 0.2      # badge + one-time notice
key 29 56 1; shot menu-update        # menu: "Update to 0.3.1" above "Pair a new PC"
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
ready 4.5                           # (the pretend check has made its offer)
key 29 56 1; key 103; key 28; key 28; sleep 1.3; shot update-working 0.1
sleep 4; shot update-error
key 1; sleep 0.3; key 1; sleep 0.3; key 29 56 16; sleep 1
kill "$APP" 2>/dev/null
wait "$APP" 2>/dev/null
# Fifth run: WiFi/BT coexistence. The one-time info screen (not seen yet),
# then its row on the Connection page and the "turn off?" screen, cancelled
# with Esc. (The pretend update is forgotten first: its badge would stay on
# every screen from here on.)
rm -f "$CONF/update.json"
echo '{"shown": ["pc_system"]}' > "$CONF/hints.json"
AIRKEYS_BT_STATE=ready airkeys-zero 2>>"$OUT/app.log" &
APP=$!
ready; shot coex-info
key 28; sleep 0.5                   # OK: to the main screen (a PC is known)
key 29 56 1; key 108; key 28; key 103; shot menu-coex   # Connection, Enter, up from its first row: coexistence
key 28; shot coex-off               # "Turn coexistence off?"
key 1; sleep 0.3; key 1; sleep 0.3; key 1; sleep 0.3   # cancel, back to the main menu, close it
key 29 56 16; sleep 1
kill "$APP" 2>/dev/null
wait "$APP" 2>/dev/null
# Sixth run: voice dictation in the screen's language with the Accurate
# engine (its model pretend-installed: "model:<engine>:<lang>"; a bare
# "model:<lang>" is the Light engine's), with the one-time pause choice
# (what the HDMI desktop pause stops), then the other language's model: the
# download screens and the one-time help. "voice-typed" is the store
# screenshot (screenshot/<lang>/voice.png). tests/test_app.py checks that these keys
# land where the comments say.
echo "{\"lang\": \"$UI_LANG\", \"layout\": \"$LAYOUT\", \"voice\": \"$UI_LANG\", \"voice_engine\": \"moonshine\"}" > "$CONF/settings.json"
echo '{"shown": ["pc_system", "coex_info"]}' > "$CONF/hints.json"
# Down from "Dictation" (the row the voice menu opens on), past "Voice
# engine", "Spoken commands", "Pause desktop", "Also pause other apps" (and
# in Spanish this language's model) to the other language's model row.
DOWNS=$([ "$UI_LANG" = es ] && echo 6 || echo 5)
AIRKEYS_BT_STATE=ready AIRKEYS_VOICE_TEST="fake model:moonshine:$UI_LANG" airkeys-zero 2>>"$OUT/app.log" &
APP=$!
ready
key 29 56 47; shot voice-choice     # Ctrl+Alt+V: the one-time pause choice
sleep 0.5; key 28                   # Enter: pause it all (pretend), wait 2 s, load the model
sleep 3; shot voice-loading 0       # red microphone: speech is kept while it loads
sleep 2.5; shot voice 0             # listening: level meter and the words heard so far
sleep 3; shot voice-typed 0         # the first phrase typed (on the fake daemon)
key 29 56 47; shot voice-stop 0.4   # Ctrl+Alt+V again: stop
sleep 1
key 29 56 1                         # the menu, down to "Voice dictation"
for i in 1 2 3 4; do key 108; done
shot menu-voice
key 28; shot voice-menu             # its page
for i in $(seq "$DOWNS"); do key 108; done
shot voice-model                    # the other model: not downloaded
key 28; shot voice-intro            # size, source and licence
sleep 0.5; key 28; shot voice-dl 1  # Enter: the pretend download
sleep 5; shot voice-help            # done: how to dictate (shown once)
key 1; shot voice-menu-ready 0.4    # back to its page, "model ready" toast
key 1; sleep 0.3; key 1; sleep 0.3  # the main menu, then the main screen
key 29 56 16; sleep 1
kill "$APP" 2>/dev/null
wait "$APP" 2>/dev/null
[ -n "$LAUNCHER" ] && kill -CONT "$LAUNCHER"
kill "$FAKE" 2>/dev/null
rm -rf "$CONF"
ls "$OUT"
