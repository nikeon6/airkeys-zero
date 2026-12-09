"""AirKeys Zero screen app (launched from APPLaunch, runs as the desktop user).

Owns the LCD and the built-in keyboard while open: keys are turned into HID
reports and sent to airkeysd, which forwards them to the paired PC.

Hotkeys (any mode):  Ctrl+Alt+M  keyboard <-> mouse
                     Ctrl+Alt+Esc  menu (pairing, settings in groups, exit)
On the menu:         Esc held 3 s  exit (a tap goes back, or closes the menu)

The first time, bluetoothd usually still has its "input" plugin, which keeps
PCs from connecting to AirKeys: the app explains this and, only if the user
agrees, applies the change through sudo (see btsetup.py). In a sandbox, where
sudo can never work (Gh0st OS: btsetup.confined), it shows the command to type
in a terminal instead, and goes on by itself once airkeysd says it is done.

WiFi/Bluetooth coexistence is on by default: a small service keeps it on
(see btcoex.py). The app says so once, and its menu row (Menu > Devices)
turns it off (and on again) through the same sudo helper.

While open it also checks, at most once a day, whether the CardputerZero
Store has a newer AirKeys, and can install it when the user asks (see
updater.py). Every airkeys module is imported at start-up: an update replaces
the files under the running app, which then re-executes itself.

Voice dictation (off until the user turns it on in the menu): Ctrl+Alt+V
dictates on the main screen. A separate worker process recognizes the speech
offline (voice.py, voice_worker.py) with the engine the menu says (Moonshine,
more accurate, by default; Vosk, lighter), the words become text
(dictation.py) and airkeysd types it on the PC, paced (its T message). The
speech models are downloaded once, only when the user asks (voicemodels.py).
From the first dictation until AirKeys closes, the CardputerZero's own HDMI
desktop can be paused for memory and CPU (desktop.py), as the "Pause desktop"
setting says, and with it, if the user asks, other apps' services ("Also
pause other apps").
"""

import array
import ctypes
import fcntl
import json
import mmap
import os
import select
import signal
import socket
import struct
import sys
import threading
import time

from PIL import Image, ImageDraw, ImageFont

from . import (APP_NAME, __version__, btcoex, btsetup, desktop, dictation, ipc, keymap, store,
               updater, voice, voicemodels)
from .i18n import tr
from .motion import Imu, Pointer, find_bmi270

CONFIG_DIR = os.environ.get("AIRKEYS_CONFIG_DIR") or os.path.join(
    os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), "airkeys-zero")
SETTINGS_FILE = os.path.join(CONFIG_DIR, "settings.json")
# One-time hints already shown (bookkeeping, not a setting).
HINTS_FILE = os.path.join(CONFIG_DIR, "hints.json")
# Update checks: last check, version on offer... (bookkeeping, not a setting).
UPDATE_FILE = os.path.join(CONFIG_DIR, "update.json")
# When AirKeys last restarted the Bluetooth chip by itself (bookkeeping, not a
# setting): the hourly limit holds across app restarts (see App.chip_tick).
CHIP_FILE = os.path.join(CONFIG_DIR, "chip.json")
# Trial settings for voice dictation, only for trying on the device (no menu
# writes them): voice.read_tuning.
VOICE_TUNING_FILE = os.path.join(CONFIG_DIR, "voice-tuning.json")
KEYBOARD_PATHS = ["/dev/input/cardputer-zero-internal"]
DEJAVU = "/usr/share/fonts/truetype/dejavu/"
TITLE_FONT = "/usr/share/APPLaunch/share/font/Montserrat-Bold.ttf"

W, H = 320, 170
BG, FG, MUTED, FAINT = (0, 0, 0), (255, 255, 255), (167, 176, 187), (100, 108, 118)
ROW, RULE = (28, 35, 43), (42, 49, 57)
BLUE, GREEN, YELLOW, RED, PURPLE = (79, 179, 255), (51, 224, 106), (255, 204, 26), (255, 90, 82), (178, 132, 255)

def system_language():
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(var, "")
        if value:
            return "es" if value.lower().startswith("es") else "en"
    return "en"


_LANG = system_language()
# First launch follows the system language; both can be changed in the menu.
# "updates": automatic update checks (a check by hand works either way).
# Voice dictation: "voice" is off or the dictation language (it can differ
# from the screen's), "voice_engine" the speech engine (VOICE_ENGINE by
# default), "voice_cmds" the spoken commands, "voice_mem" when the HDMI
# desktop is paused for dictation (until AirKeys closes): "auto" (Always,
# announced), "ask" or "never"; "voice_extra" whether other apps' services
# pause with it (on by default, but chosen on a screen of its own before the
# first pause, since they belong to other packages; no screen names them: they
# say "other apps' services" and point to the README's list).
# The speech engine by default: "moonshine" ('Preciso', more accurate, keeps
# the four cores busy). "vosk" ('Ligero') is lighter and makes more mistakes.
VOICE_ENGINE = voicemodels.MOONSHINE
DEFAULTS = {"layout": "es" if _LANG == "es" else "us", "motion": "air", "sensitivity": 5,
            "invert": "none", "lang": _LANG, "updates": "auto",
            "voice": "off", "voice_engine": VOICE_ENGINE, "voice_cmds": "on",
            "voice_mem": "auto", "voice_extra": "on"}
# Allowed values, in menu order (sensitivity is an int 1..10).
CHOICES = {"motion": ["air", "tilt", "off"], "invert": ["none", "x", "y", "xy"],
           "layout": ["es", "us"], "lang": ["es", "en"], "updates": ["auto", "off"],
           "voice": ["off", "es", "en"], "voice_engine": list(voicemodels.ENGINES),
           "voice_cmds": ["on", "off"], "voice_mem": ["auto", "ask", "never"],
           "voice_extra": ["off", "on"]}
LANG_NAMES = {"es": "Español", "en": "English"}
# The PC's operating system is not a setting: airkeysd stores it per PC (the
# menu row and the pairing chooser only send it to the daemon).
SYSTEM_CHOICES = list(keymap.SYSTEMS)

# The menu's pages and their rows, in order (see App.menu_items). The main
# menu (None) is short: pairing, a row per group of settings and Exit, so
# that nothing is more than one page away. A group row (GROUPS) opens the
# page of the same name; "voice" opens the voice dictation page, a screen of
# its own (voice_menu). Row keys are unique across pages, so the page shown
# is the selected row's (PAGE_OF) and nothing about it is ever stored.
# A row whose (label, value) is None is hidden: "update" while no new version
# is on offer, "store" unless a newer one is in the Store that only the Store
# app may install, "chip" while the Bluetooth chip responds (those three are
# alerts: they only show, on top, when something needs doing), "coex" without
# a CardputerZero's own WiFi chip. "pair" is always there, and the main menu
# always opens on it, so Ctrl+Alt+Esc, Enter still pairs; "exit" always stays
# the last row.
# The Devices page ("connection") starts with a row per remembered device, in
# place of "devices": its key is "dev:" and the device's id (App.devices), so
# the selection follows the device when the list changes. "devices" itself
# only shows without any (App.device_rows). → on a device opens its page, with
# the rows of DEVICE_ROWS ("link:" and "forget:" and the same id); that page
# goes by the device's own row key, as the groups' pages do.
MENU_PAGES = {
    None: ("update", "store", "chip", "pair", "connection", "mouse", "keyboard", "voice",
           "general", "exit"),
    "connection": ("devices", "bt", "coex"),
    "mouse": ("motion", "sensitivity", "invert"),
    "keyboard": ("layout",),
    "general": ("lang", "system", "updates", "version"),
}
PAGE_OF = {key: page for page, keys in MENU_PAGES.items() for key in keys}
DEVICE_ROWS = ("link", "forget")    # a device's page: connect or disconnect it, forget it
# The main menu's group rows: Enter (or →) opens their page, and ←→ never
# change anything there ("voice" too: its language is changed on its page).
GROUPS = ("connection", "mouse", "keyboard", "voice", "general")
CYCLABLE = ("sensitivity", "system")     # besides CHOICES: ←→ change their value
# The screens with a list of menu rows: Esc acts on its release there (a tap
# goes back, a hold exits AirKeys: App.menu_esc).
MENU_SCREENS = ("menu", "voice_menu")
# At most this many rows show at once; a longer list scrolls, with a bar.
MENU_ROWS = 5
CHECKING = "…"          # "Check for updates" value while a check by hand runs

# The launcher's settings: its "dark_time" is also our screen-off delay.
LAUNCHER_CONFIG = os.path.expanduser("~/.config/cardputerzero/config.json")
BACKLIGHT = "/sys/class/backlight/backlight/brightness"
DARK_TIME = 30          # seconds, when the launcher has no valid setting

# Gh0st OS: the number of the app's end of a socket to the shell, and what
# keeps the shell from putting the screen out (see shell_awake).
SHELL_FD_ENV = "GH0ST_SHELL_FD"
SHELL_AWAKE = b"awake\t1"
# The main loop turns at least 4 times a second. One that stood still this
# long (s) there was stopped: that shell stops an app while another is in front.
STOPPED_GAP = 3.0

EVENT = struct.Struct("llHHi")
EV_KEY = 1
EVIOCGRAB = 0x40044590

KEY_ESC, KEY_ENTER, KEY_SPACE, KEY_BACKSPACE = 1, 28, 57, 14
KEY_LEFTCTRL, KEY_LEFTALT, KEY_LEFTSHIFT, KEY_RIGHTSHIFT = 29, 56, 42, 54
KEY_LEFTMETA = 125                      # (Win, GUI)
KEY_M, KEY_Q, KEY_R, KEY_E, KEY_D, KEY_V, KEY_B = 50, 16, 19, 18, 32, 47, 48
KEY_UP, KEY_DOWN, KEY_LEFT, KEY_RIGHT = 103, 108, 105, 106
SHIFT_KEYS = (KEY_LEFTSHIFT, KEY_RIGHTSHIFT)
CTRL_KEYS = (KEY_LEFTCTRL, 97)          # (97: Right Ctrl)

MOUSE_DIRS = {KEY_UP: (0, -1), KEY_DOWN: (0, 1), KEY_LEFT: (-1, 0), KEY_RIGHT: (1, 0),
              33: (0, -1), 45: (0, 1), 44: (-1, 0), 46: (1, 0)}   # F X Z C
MOUSE_BUTTONS = {KEY_SPACE: 1, KEY_ENTER: 1, KEY_V: 2, KEY_B: 4}
BUTTON_BITS = sorted(set(MOUSE_BUTTONS.values()))
WHEEL_KEYS = {KEY_E: 1, KEY_D: -1}
# A mouse button held at least HOLD_MIN seconds (a drag, not a click) is
# released on the PC only RELEASE_DELAY seconds after its last key goes up;
# pressing it again meanwhile keeps it down (see App.mouse_button).
HOLD_MIN = 0.3
RELEASE_DELAY = 0.3

TICK = 0.01             # 100 Hz motion/mouse loop
FRAME_MIN = 0.1         # redraw at most 10 times a second
# The update screen's moving bar is redrawn this often (s): the whole frame
# costs CPU that dpkg needs. A new phase or percentage is drawn at once.
WORKING_FRAME = 0.3
PAIR_SECONDS = 180      # same as the daemon's pairing window
PAIR_GRACE = 3          # seconds for the daemon to report "pairing"
# The pairing screen once airkeysd knows something of the new device (the
# status' "pair_info"): stage -> (colour, title with its name, body line,
# small print). Any other stage shows the steps.
PAIR_STAGES = {"paired": (GREEN, "pair_ok", "pair_opening", "pair_wait"),
               "opening": (GREEN, "pair_ok", "pair_opening", "pair_wait"),
               "no_keyboard": (YELLOW, "pair_nokb", "pair_nokb_1", "pair_nokb_2"),
               "stale_pc": (YELLOW, "pair_stale", "pair_stale_1", None),
               "retry": (YELLOW, "pair_retry", "pair_retry_1", None)}
# The stages of a device that did pair: it is in the list from then on.
PAIRED_STAGES = ("paired", "opening", "no_keyboard")
# Why a connection asked for did not work (the status' "connect_failed").
CONNECT_ERRORS = {"away": "e_dev_away", "refused": "e_dev_refused", "unpaired": "e_dev_unpaired"}
LONG_TOAST = 6          # s a toast of two lines stays up
NAME_MAX = 20           # characters of a device's name where a text goes on after it
IMU_MAX_FAILS = 20      # failed reads in a row before the IMU counts as gone
IMU_RETRY = 5.0         # seconds between attempts to reopen a lost IMU
NOTICE_SECONDS = 6      # a one-time notice counts as seen after this long on screen
NOTICE_SCREENS = ("main", "menu")   # the screens that draw toasts
BATTERY_MIN = 15        # % below which Update now waits for the charger
# No automatic update check while one of these is open: the user is busy
# there (and an update must not start a second job).
# The voice dictation screens (see the "Voice dictation" part of App).
VOICE_SCREENS = ("voice_menu", "voice_intro", "voice_dl", "voice_help", "voice_ask",
                 "voice_nomem", "voice_choice", "voice_del", "voice_pw")
NO_CHECK_SCREENS = ("update", "setup", "pair", "pair_os", "pair_kb") + VOICE_SCREENS
# airkeysd's status "error" while the HID profile or channels are taken, which
# before the Bluetooth setup means bluetoothd's input plugin (daemon.py's
# SETUP_NEEDED; 0.1.x apps translate it too).
HID_BUSY = "hid_busy"
# airkeysd's status "error" while the Bluetooth controller (the chip) answers
# no HCI command (daemon.py's CONTROLLER_STUCK). The app first restarts it by
# itself; when it can't, Enter on the main screen (or the menu's "Restart
# Bluetooth chip") does, through sudo (see App.chip_tick).
BT_STUCK = "bt_stuck"
# airkeysd's status "error" while Bluetooth is turned off (daemon.py's
# RADIO_OFF), in the system's Settings or with rfkill. Only the user turns it on.
BT_OFF = "bt_off"
# Automatic chip restarts: at most CHIP_AUTO_MAX per rolling CHIP_AUTO_WINDOW
# s. A chip that keeps freezing is then left to the user, who is asked.
CHIP_AUTO_MAX = 2
CHIP_AUTO_WINDOW = 3600
# Never over the setup, pairing or update screens. The one-time coexistence
# info only explains: a stuck chip (often why AirKeys was opened) is not left
# waiting until it is read.
CHIP_AUTO_SCREENS = ("main", "menu", "coex_info")
# Failed restarts (automatic or not) after which the app only suggests
# restarting the CardputerZero, which always fixes it.
CHIP_MAX_FAILS = 2
# The chip restart's own wording for the helper's generic results (the
# Bluetooth setup's e_error and e_timeout speak of a change being applied).
CHIP_ERRORS = {"error": "e_chip_error", "timeout": "e_chip_timeout"}
# s that "Enter: restart the chip" must have been on screen, with no other
# input for the PC, before Enter acts on it (see App.chip_offer_ready): airkeysd
# reports a stuck chip seconds into a freeze, while the user may still be
# typing on the PC.
CHIP_OFFER_PAUSE = 2.0
# Esc held on the menu exits AirKeys, as the launcher's Esc hold does for other
# apps (the app grabs the keyboard, so the launcher's own one never sees it):
# the same timing, a hint from ESC_HINT_DELAY s and the exit at ESC_HOLD_EXIT s.
ESC_HINT_DELAY = 0.5
ESC_HOLD_EXIT = 3.0
# s of slack when an elapsed time is compared with a duration (the Esc hold,
# CHIP_OFFER_PAUSE, COEX_INFO_PAUSE): clock times summed tick by tick, or a
# duration added to a large clock value, come out a hair short (3.0 can be
# 2.9999999), which must not cost a whole tick, nor make a tap and a hold
# disagree on the boundary.
CLOCK_SLACK = 1e-6
# s after the app applied the setup: bluetoothd restarts and airkeysd with it
# (PartOf=), so for a moment the service is gone or still reports HID_BUSY.
# The same after restarting the chip: its adapter goes away and comes back.
BT_SETTLE = 10
# WiFi/Bluetooth coexistence (btcoex.py): what the menu row shows is read
# again this often (s) while the menu is open, never per frame (it scans
# sysfs, and asks systemctl when the service has not reported).
COEX_REFRESH = 10
# s the one-time info screen must have been up before Enter closes it: an
# Enter meant for the screen before it (a second press right after the
# Bluetooth setup) must not dismiss it unread. Esc and Backspace close it at once.
COEX_INFO_PAUSE = 1.0
# systemctl is-active answers for a coexistence service that is (re)trying by
# itself: Enter on "Pending" then only says so, never restarts it (that would
# undo its own back-off and re-apply limit).
COEX_UNIT_RUNNING = ("active", "activating", "reloading")
# The helper's results with a text of their own on a coexistence error screen.
COEX_ERRORS = {"unsupported": "e_coex_unsupported", "timeout": "e_timeout",
               "denied": "e_denied", "expired": "e_expired", "missing": "e_missing"}

# Voice dictation. Ctrl+Alt+V starts a dictation and the next Ctrl+Alt+V
# finishes it, however long either is held: a three-key chord is easily
# held for half a second, so the length of a press means nothing. V's
# release and its auto-repeat never reach the PC. A V that reads down again
# within VOICE_BOUNCE s of that release is the same press, not a second
# Ctrl+Alt+V (RELEASE_DELAY: held keys read up for up to 289 ms while the
# device is tilted), also when Ctrl and Alt read up and down with it.
VOICE_BOUNCE = RELEASE_DELAY
# A dictation stops after VOICE_SILENCE s without new words, with a
# countdown in its last VOICE_COUNTDOWN s, and after VOICE_CAP s in any
# case, with a countdown in the last VOICE_CAP_COUNTDOWN: noise or a TV
# must never keep the microphone open.
VOICE_SILENCE = 15
VOICE_COUNTDOWN = 5
VOICE_CAP = 180
VOICE_CAP_COUNTDOWN = 10
VOICE_FRAME = 0.2       # the dictation screen is redrawn at most this often (s)
VOICE_WATCH = 2.0       # s between memory checks while the worker runs
VOICE_WAIT_PC = 20      # s to wait for the PC (paged) before dictation gives up
VOICE_CONNECT_GRACE = 3     # s before an idle (not paging) daemon counts as given up
VOICE_RETYPE = 60       # s within which text the PC never got is typed again
VOICE_QUEUE_MAX = 256   # key events held while a phrase is pending
# s a voice screen that the hotkey can open (the intro, the ask, the pause
# choice, delete) must be up before Enter (or D, on the choice) acts: a key
# meant for the PC must not start a download or pause the desktop. Esc acts
# at once.
VOICE_SCREEN_PAUSE = 1.0
DESK_SETTLE = 2.0       # s after the desktop paused before the memory is read again
# The one-time hint (hints.json) that says the user chose what the desktop
# pause stops: the desktop with the other apps' services, or alone (see
# App.voice_pause). Its own name: 0.3.0 test builds that only explained the
# pause ("desk_info") never asked this, and must ask it once too.
PAUSE_CHOICE = "pause_choice"
# While our last pause is still ending (the other apps' services start again
# one after the other, then LightDM), what the memory guard and the helper
# see is neither paused nor back: a dictation asked for meanwhile waits for
# it (reading the desktop's state at most every DESK_BACK_POLL s), at most
# DESK_BACK_WAIT s from then or from the pause's end, then decides as usual.
# The same after an attempt that ended before "paused" (cancelled, timed
# out, failed): the helper may already have stopped LightDM, which systemd
# then starts again. And once at start: AirKeys opened again right after it
# closed, or executed again after an update, finds the last pause ending
# (it cannot tell that from LightDM stopped by hand: within DESK_BACK_WAIT
# of the start that waits too, except with "Pause desktop" on Never).
DESK_BACK_WAIT = 15.0
# (Each read is the helper's "status", a few systemctl calls, on the UI
# thread: keys to the PC wait for it. Calibrate on the device.)
DESK_BACK_POLL = 1.5
# The submenu's rows that ←→ change, and the setting each one changes.
VOICE_CYCLABLE = ("lang", "engine", "cmds", "mem", "extra")
VOICE_ROW_SETTING = {"lang": "voice", "engine": "voice_engine", "cmds": "voice_cmds",
                     "mem": "voice_mem", "extra": "voice_extra"}
# Spoken commands shown as examples, per dictation language.
VOICE_EXAMPLES = {"es": ("punto", "coma", "nueva línea"), "en": ("period", "comma", "new line")}
VOICE_CMD_EXAMPLES = {"es": ("punto", "coma", "borra eso"), "en": ("period", "comma", "scratch that")}
VOICE_DL_ERRORS = {"offline": "e_v_offline", "space": "e_v_space", "bad": "e_v_bad"}
# What the worker said went wrong (the log has the reason it gave, as it exits).
# "memory?" (e_v_killed) is only for one that was killed without a word.
VOICE_ERRORS = {"mic": "e_v_mic", "engine": "e_v_engine", "protocol": "e_v_engine",
                "version": "e_v_restart"}
# The toast that says it once dictation has ended (when the info line's text is too long).
VOICE_ERROR_TOASTS = {"e_v_mic": "v_mic_toast"}
# Recognition behind the voice (voice._Tracker.behind), per engine: the info
# line while it is behind, and the toast when it was stopped (only at
# voice.LAG_HARD). Moonshine needs the whole processor: behind, it catches
# up in the pauses between sentences, so its line says to pause; stopped,
# the way out is the light engine. Vosk is light already, and there it is
# memory that runs short.
VOICE_SLOW_TEXTS = {voicemodels.MOONSHINE: "v_i_behind", voicemodels.VOSK: "v_i_slow"}
VOICE_LAG_TOASTS = {voicemodels.MOONSHINE: "v_lag_toast", voicemodels.VOSK: "v_oom_toast"}


def log(*args):
    print(*args, file=sys.stderr, flush=True)


def num(value):
    """A number from the worker or /proc for the log, "?" for anything else:
    the log never gets text that came from elsewhere."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value == value:
        return "%.1f" % value
    return "?"


def fit_text(draw, text, font, width):
    """text on one line, shortened with an ellipsis to fit width pixels.
    Whitespace (even a newline in a Bluetooth name) becomes single spaces."""
    flat = " ".join(str(text).split())
    text = flat[:120]
    if len(flat) <= 120 and draw.textlength(text, font=font) <= width:
        return text
    lo, hi = 0, len(text)           # longest prefix that fits with the "…"
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if draw.textlength(text[:mid] + "…", font=font) <= width:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + "…"


def host_name(name):
    """A PC's Bluetooth name for one line of text ("PC" if it has none)."""
    return " ".join(str(name or "").split()) or "PC"


def short_name(name):
    """host_name for a text that goes on after it: a long name is shortened,
    so that what is said about the device is never what gets cut."""
    name = host_name(name)
    return name if len(name) <= NAME_MAX else name[:NAME_MAX - 1].rstrip() + "…"


def bt_changed(old, new):
    """Does airkeysd's new status say Bluetooth changed under it? Its
    "error" changed (it waits for the Bluetooth setup, or no longer does),
    or it lost or found its adapter: "adapter" is None while bluetoothd is
    away, because airkeysd keeps running and waits for it. Then the app
    probes bluetoothd again (App.refresh_bt). A new alias alone does not
    count: pairing mode changes it."""
    return (new.get("error") != old.get("error")
            or (new.get("adapter") is None) != (old.get("adapter") is None))


def user_name():
    try:
        import pwd
        return pwd.getpwuid(os.getuid()).pw_name
    except (ImportError, AttributeError, KeyError):
        return os.environ.get("USER") or "?"


# ------------------------------------------------------------------ settings
def clean_settings(raw):
    """DEFAULTS overridden by the valid entries of raw. A hand-edited or
    foreign settings.json must never crash the app, so anything that is not
    an allowed value is ignored."""
    s = dict(DEFAULTS)
    if not isinstance(raw, dict):
        return s
    for key, allowed in CHOICES.items():
        if raw.get(key) in allowed:
            s[key] = raw[key]
    sens = raw.get("sensitivity")
    if isinstance(sens, int) and not isinstance(sens, bool) and 1 <= sens <= 10:
        s["sensitivity"] = sens
    return s


def load_settings():
    try:
        with open(SETTINGS_FILE) as f:
            return clean_settings(json.load(f))
    except (OSError, ValueError):
        return dict(DEFAULTS)


def save_settings(s):
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        tmp = SETTINGS_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(s, f, indent=1)
        os.replace(tmp, SETTINGS_FILE)
    except OSError as e:
        log("settings:", e)


def load_hints(path):
    """Names of the one-time hints already shown. A missing or damaged file
    only means a hint is shown again."""
    try:
        with open(path) as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return set()
    shown = raw.get("shown") if isinstance(raw, dict) else None
    if not isinstance(shown, list):
        return set()
    return {name for name in shown if isinstance(name, str)}


def save_hints(path, shown):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"shown": sorted(shown)}, f)
        os.replace(tmp, path)
    except OSError as e:
        log("hints:", e)


def load_chip_restarts(path):
    """Wall-clock times (time.time()) of AirKeys' automatic Bluetooth chip
    restarts. A missing or damaged file only means none are counted: the
    rule it serves is a courtesy limit, not a security boundary."""
    try:
        with open(path) as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return []
    times = raw.get("auto_restarts") if isinstance(raw, dict) else None
    if not isinstance(times, list):
        return []
    return [float(t) for t in times
            if isinstance(t, (int, float)) and not isinstance(t, bool)][-10:]


def save_chip_restarts(path, times):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"auto_restarts": list(times)[-10:]}, f)
        os.replace(tmp, path)
    except OSError as e:
        log("chip:", e)


def recent_restarts(times, now):
    """The restarts that count against the hour at wall time `now`. One
    "in the future" counts too if it is less than an hour ahead (the clock
    went back a little, e.g. set from the network after boot); one further
    off in either direction is from another clock and is dropped."""
    return [t for t in times if abs(now - t) < CHIP_AUTO_WINDOW]


def wall_stamp(t):
    """A wall-clock time for the log."""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))


# ---------------------------------------------------------- screen power saving
def dark_time(path=LAUNCHER_CONFIG):
    """Seconds without input before the screen goes dark: the launcher's
    "dark_time" if it is a positive int, 0 (never) if it is 0, else DARK_TIME."""
    try:
        with open(path) as f:
            value = json.load(f).get("dark_time")
    except (OSError, ValueError, AttributeError):
        return DARK_TIME
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return DARK_TIME


class Backlight:
    """Screen power saving, as the launcher does while it is in front (it does
    not dim the screen while an app runs). After `timeout` seconds without a
    key press or pointer movement the brightness is saved and set to 0; any
    input restores it. The waking key is still handled as usual (typing must
    never be lost), the keyboard stays grabbed while dark (otherwise the
    launcher's Esc-hold watchdog would see our presses) and nothing is drawn
    while dark. If the brightness file can't be read or written the feature
    stays off and the file is never written."""

    def __init__(self, timeout, path=BACKLIGHT, now=None):
        self.path = path
        self.timeout = timeout
        self.saved = None               # brightness to restore while dark
        self.last_input = time.monotonic() if now is None else now
        self.enabled = (timeout > 0 and self._read() is not None
                        and os.access(path, os.W_OK))

    @property
    def dark(self):
        return self.saved is not None

    def _read(self):
        try:
            with open(self.path) as f:
                return int(f.read().strip())
        except (OSError, ValueError):
            return None

    def _write(self, value):
        try:
            with open(self.path, "w") as f:
                f.write("%d" % value)
            return True
        except OSError as e:
            log("backlight:", e)
            self.enabled = False
            return False

    def activity(self, now):
        """A key or pointer movement: restart the timer and light the screen
        again. Returns True if it was dark."""
        self.last_input = now
        if self.saved is None:
            return False
        self.restore()
        return True

    def check(self, now):
        """Turn the backlight off once the timeout has passed."""
        if not self.enabled or self.saved is not None or now - self.last_input < self.timeout:
            return
        level = self._read()
        if level is None:
            self.enabled = False
        elif level == 0:
            self.last_input = now       # already off (not by us): nothing to save
        elif self._write(0):
            self.saved = level

    def restore(self):
        """Put the saved brightness back (on wake and always on exit)."""
        if self.saved is not None:
            level, self.saved = self.saved, None
            self._write(level)


def shell_awake(environ=None):
    """Under Gh0st OS, ask its shell to leave the screen to AirKeys while it
    is in front. The shell puts the screen out `dark_time` s after the last
    key and stops the app (SIGSTOP) with it: the PC loses its keyboard, and
    the key that lights the screen again never gets there. Keys are all it
    counts, so the air mouse, a pairing done on the PC and a long dictation
    would be cut off too. AirKeys puts the screen out by itself (Backlight),
    as under the stock launcher, which never stops an app. Best effort, and
    nothing at all where that shell is not there. True if it was sent."""
    fd = (os.environ if environ is None else environ).get(SHELL_FD_ENV, "")
    if not fd.isdigit():
        return False
    try:
        # (Through a copy: the original stays open, or the shell would take
        # the request back, and a re-executed AirKeys finds it again.)
        with socket.socket(fileno=os.dup(int(fd))) as link:
            link.send(SHELL_AWAKE, socket.MSG_DONTWAIT | socket.MSG_NOSIGNAL)
    except OSError:
        return False
    return True


# --------------------------------------------------------------- framebuffer
class _Bitfield(ctypes.Structure):
    _fields_ = [("offset", ctypes.c_uint32), ("length", ctypes.c_uint32), ("msb_right", ctypes.c_uint32)]


class _VarInfo(ctypes.Structure):
    _fields_ =([(n, ctypes.c_uint32) for n in ("xres", "yres", "xres_virtual", "yres_virtual", "xoffset",
                                                 "yoffset", "bits_per_pixel", "grayscale")]
                + [(n, _Bitfield) for n in ("red", "green", "blue", "transp")]
                + [(n, ctypes.c_uint32) for n in ("nonstd", "activate", "height", "width", "accel_flags",
                                                   "pixclock", "left_margin", "right_margin", "upper_margin",
                                                   "lower_margin", "hsync_len", "vsync_len", "sync", "vmode",
                                                   "rotate", "colorspace")]
                + [("reserved", ctypes.c_uint32 * 4)])


class _FixInfo(ctypes.Structure):
    _fields_ = [("id", ctypes.c_char * 16), ("smem_start", ctypes.c_ulong), ("smem_len", ctypes.c_uint32),
                ("type", ctypes.c_uint32), ("type_aux", ctypes.c_uint32), ("visual", ctypes.c_uint32),
                ("xpanstep", ctypes.c_uint16), ("ypanstep", ctypes.c_uint16), ("ywrapstep", ctypes.c_uint16),
                ("line_length", ctypes.c_uint32), ("mmio_start", ctypes.c_ulong), ("mmio_len", ctypes.c_uint32),
                ("accel", ctypes.c_uint32), ("capabilities", ctypes.c_uint16), ("reserved", ctypes.c_uint16 * 2)]


class Framebuffer:
    """The 320x170 RGB565 LCD framebuffer."""

    def __init__(self):
        path = "/dev/fb_lcd" if os.path.exists("/dev/fb_lcd") else "/dev/fb0"
        self.fd = os.open(path, os.O_RDWR)
        self.var, self.fix = _VarInfo(), _FixInfo()
        fcntl.ioctl(self.fd, 0x4600, self.var)
        fcntl.ioctl(self.fd, 0x4602, self.fix)
        if (self.var.xres, self.var.yres, self.var.bits_per_pixel) != (W, H, 16):
            os.close(self.fd)
            raise RuntimeError("Unsupported LCD framebuffer format")
        self.mem = mmap.mmap(self.fd, self.fix.smem_len, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE)
        self.previous = None
        try:
            import numpy
            self.np = numpy
        except ImportError:
            self.np = None

    def _rgb565(self, image):
        if self.np is not None:
            np = self.np
            a = np.asarray(image, dtype=np.uint16)
            out = ((a[:, :, 0] >> 3) << 11) | ((a[:, :, 1] >> 2) << 5) | (a[:, :, 2] >> 3)
            return out.astype("<u2").tobytes()
        return array.array("H", (((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
                                 for r, g, b in image.getdata())).tobytes()

    def draw(self, image):
        data = image.tobytes()
        if data == self.previous:
            return
        self.previous = data
        raw = self._rgb565(image)
        row = W * 2
        for y in range(H):
            start = (y + self.var.yoffset) * self.fix.line_length + self.var.xoffset * 2
            self.mem[start:start + row] = raw[y * row:(y + 1) * row]

    def clear(self):
        self.draw(Image.new("RGB", (W, H), BG))

    def close(self):
        self.mem.close()
        os.close(self.fd)


# ------------------------------------------------------------------ keyboard
def open_keyboard():
    for path in KEYBOARD_PATHS:
        if os.path.exists(path):
            return os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    # Fallback: find the tca8418 keypad by name.
    for i in range(16):
        try:
            with open("/sys/class/input/event%d/device/name" % i) as f:
                if "tca8418" in f.read():
                    return os.open("/dev/input/event%d" % i, os.O_RDONLY | os.O_NONBLOCK)
        except OSError:
            continue
    raise RuntimeError("CardputerZero keyboard not found")


def battery_percent():
    for path in ("/sys/class/power_supply/bq27220-0/capacity",):
        try:
            with open(path) as f:
                return int(f.read().strip())
        except (OSError, ValueError):
            pass
    return None


def battery_charging(path="/sys/class/power_supply/bq27220-0/status"):
    """Plugged in (charging or full)? Unreadable counts as not."""
    try:
        with open(path) as f:
            return f.read().strip() in ("Charging", "Full")
    except OSError:
        return False


# ----------------------------------------------------------------------- app
class App:
    def __init__(self):
        # No settings file yet: the PC keyboard's layout is only a guess from
        # the system's language, so pairing asks for it once (ask_layout).
        self.layout_guessed = not os.path.exists(SETTINGS_FILE)
        self.settings = load_settings()
        self.running = True
        self.mode = "keyboard"          # keyboard | mouse
        # main | menu | pair_os | pair_kb | pair | setup | update | coex_info | VOICE_SCREENS
        self.screen = "main"
        self.menu_key = "pair"          # selected menu row, by key (see menu_index)
        self.pair_os_index = 0          # row selected on the pair_os chooser
        self.pair_kb_index = 0          # and on the pair_kb one (the PC keyboard, asked once)
        self.pair_system = keymap.DEFAULT_SYSTEM    # system of the PC being paired
        self.pair_started = 0.0
        self.pair_seen = False          # daemon reported "pairing" since the pair screen opened
        self.pair_last = None           # the last pair_info() seen there
        self.wanted = None              # address of the device asked for in the list (command)
        self.daemon = None
        self.outbox = ipc.Outbox()      # messages waiting for a busy daemon
        self.status = {}
        self.last_daemon_try = 0.0
        self.held = set()               # physical keys down
        self.kb = keymap.KeyboardState(self.settings["layout"])
        self.consumer_down = None
        self.buttons = 0                # mouse buttons down on the PC (bits)
        self.button_keys = set()        # mouse-button keys held (Space/Enter share a bit)
        self.button_since = {}          # bit -> when it went down on the PC
        self.release_due = {}           # bit -> when its delayed release goes out
        self.clock = time.monotonic     # for key and tick times (replaced in the tests)
        self.esc_down_at = None         # when Esc went down on the menu (menu_esc)
        self.move_keys = {}             # code -> press time
        self.wheel_keys = {}            # code -> next repeat time
        self.typed = ""
        self.toast, self.toast_until = "", 0.0
        self.dirty = True
        self.last_frame = 0.0
        self.battery = battery_percent()
        self.battery_time = time.monotonic()
        self.backlight = Backlight(dark_time())
        self.imu = None
        self.pointer = None
        self.imu_fails = 0
        self.imu_retry = None           # when to reopen an IMU that stopped answering
        self.confined = btsetup.confined()  # a sandbox: sudo can never work from here
        self.bt_proc = None             # btsetup.state() as /proc shows it (see bt_state)
        self.bt_probe, self.bt_helper = btsetup.state, btsetup.run_helper
        self.bt_saved = btsetup.saved   # the setup is saved (even with Bluetooth stopped)
        # Bluetooth setup screen: enable | disable, or btsetup.RESET (the chip)
        self.setup_action = "enable"
        self.setup_step = "ask"         # ask | manual | password | working | error
        self.setup_back = "main"        # screen to return to
        self.setup_msg = ""             # i18n key of the error shown
        self.bt_settle_until = 0.0      # see BT_SETTLE
        # WiFi/Bluetooth coexistence (see refresh_coex). The functions are
        # replaced in the tests, so no test reads the real sysfs or systemd.
        self.coex = "absent"            # btsetup.coex_view(): one of btcoex.VIEWS
        self.coex_view_fn, self.coex_unit_fn = btsetup.coex_view, btsetup.coex_unit
        self.coex_marked = btsetup.coex_marked      # turned off (the helper's marker)
        self.coex_describe = btcoex.describe        # one line for the log
        self.coex_unit = "unknown"      # the service's systemctl state, read while "pending"
        self.coex_checked = float("-inf")   # clock time of the last refresh_coex
        self.coex_info_back = "main"    # where the one-time info screen leads
        self.coex_info_since = 0.0      # clock time it opened (COEX_INFO_PAUSE)
        # The Bluetooth chip (see chip_tick). chip_spawn and wall_clock are
        # replaced in the tests, so no test runs sudo or waits an hour.
        self.chip_file = CHIP_FILE
        self.voice_tuning_file = VOICE_TUNING_FILE
        self.chip_restarts = load_chip_restarts(self.chip_file)    # automatic ones, wall time
        self.chip_spawn = updater.Task
        self.wall_clock = time.time
        self.chip_job = None            # the automatic restart running in the background
        self.chip_job_start = (0.0, 0.0)    # its (wall, monotonic) start, for the log
        self.chip_fails = 0             # failed restarts since the chip last worked
        self.chip_no_uart = False       # the helper found no chip it can restart
        self.chip_need_pw = False       # sudo -n wanted a password: ask the user instead
        self.chip_offer_since = None    # clock time "Enter: restart the chip" was first shown
        self.input_at = float("-inf")   # clock time of the last input for the PC (chip_offer_ready)
        self.password = ""              # typed on the password step, never kept
        self.hints_file = HINTS_FILE
        self.hints_shown = load_hints(self.hints_file)
        self.notices = []               # [(name, i18n key, args, on_seen, menu key)] waiting
        self.notice = None              # (entry, text, until) of the one on screen
        # In-app updates (updater.py). upd, upd_spawn and upd_route are
        # replaced in the tests, so no test reaches the network or sudo.
        self.upd = updater.backend()
        self.upd_spawn = updater.Task
        self.upd_route = updater.has_default_route
        self.upd_file = UPDATE_FILE
        self.upd_state = updater.load_state(self.upd_file)
        self.upd_offer = None           # the newer release on offer {"version", "url"...}
        self.upd_store = None           # a newer version only the Store app may install
        self.upd_task = None            # the one update job running: a check or the install
        self.upd_task_kind = None       # "check" | "install"
        self.upd_manual = False         # the running check was asked for by hand
        self.upd_next_check = time.monotonic() + self.upd.first_delay
        self.upd_step = "ask"           # update screen: ask | working | password | error | done
        self.upd_stage = None           # while working: "check" (catalog) | "install" (root)
        # check | auth | download | verify | preparing | install | restart
        self.upd_phase = "check"
        self.upd_pct = None             # percentage of the phase, when known
        self.upd_progress = updater.Progress()      # the one overall bar
        self.upd_started = False        # the root helper runs: nothing stops it from here
        self.upd_cancel = None          # threading.Event: stop sudo before the helper starts
        self.upd_target = None          # the version being installed
        self.upd_msg, self.upd_hint = "", None     # i18n keys of the error (or password) step
        self.upd_badpass = 0
        self.exit_after_update = False  # SIGTERM during the install: exit once it ends
        self.restart_env = None         # set: main() re-executes the new version
        self.updated = False            # say "Updated to X" once running
        # Voice dictation (see the "Voice dictation" part below). models,
        # desk, desk_view, worker_spawn and guard are replaced in the tests,
        # so no test reads the real models, runs sudo or a worker, or reads /proc.
        self.models = voicemodels.backend()
        self.desk = desktop.DesktopPause()
        # (In a sandbox no pause can start, whatever the helper's status says.)
        self.desk_view = (lambda: "unsupported") if self.confined else desktop.view
        self.worker_spawn = voice.spawn
        self.guard = voice.guard_snapshot
        self.worker = None              # voice.WorkerClient (or FakeWorker) while one runs
        self.typer = voice.Typer()      # dictated text on its way to the PC
        self.vstate = None              # in mode "voice": pausing | waitpc | active | stopping | paused_pc
        self.voice_prev = "keyboard"    # the mode a dictation returns to
        self.voice_after = None         # once it has ended: "menu" | "mouse" | "keyboard" | "quit"
        self.vfmt = None                # the dictation's dictation.Formatter
        self.voice_ctx = "start"        # what AirKeys last typed, for the next dictation
        self.vqueue = []                # keys held while text is pending, in order (voice_key)
        self.vtype_stopped = False      # type_stop sent: what is in flight is being cut
        # The words heard so far, as the worker sent them (never kept or
        # logged; shown through dictation.screen_text, brand names put right).
        self.vpartial = ""
        self.vlast = ""                 # the last phrase typed (shown)
        self.vflush = False             # "flush" sent: its final has not come yet
        self.vstop_sent = False         # "stop" sent: the dictation is ending
        self.vkey = False               # the V of Ctrl+Alt+V is down (its press was ours)
        self.vup_at = None              # when that V went up (VOICE_BOUNCE)
        # Ctrl and Alt of one of our Ctrl+Alt hotkeys, still held, whose
        # presses never reached the PC (chord_hold_back), in press order;
        # also one let go and read down again within VOICE_BOUNCE (handle_key).
        # They reach the PC with the next key (chord_mods_restore).
        self.chord_mods = []
        # Modifiers held here that stay let go on the PC: release_to_pc let
        # them go there (the Ctrl and Alt of Ctrl+Alt+M, Esc or V), or they
        # went down on a local screen. Their releases never reach it, and a
        # press read again within VOICE_BOUNCE is held back (handle_key).
        self.mods_let_go = []
        # The hotkey's modifiers down on the PC: the others held at it
        # (chord_hold_back), and those of chord_mods that went there after
        # all (chord_mods_restore). Their releases reach it as any.
        self.chord_on_pc = []
        # Those of the three lists let go since the last other press:
        # code -> (when, True if it was in chord_mods).
        self.chord_up = {}
        self.vsession_at = 0.0          # when this dictation started
        self.vheard_at = 0.0            # when new words last came (the silence stop)
        self.vhost = None               # the PC the dictation types on
        self.verror = None              # i18n key of the error on the dictation screen
        self.vnote = None               # (i18n key, until): a short note there
        self.vtight = None              # "tight" | "hdmi" | "remote": memory is short, the desktop runs
        self.vlost = False              # what was said while loading was lost
        self.vuntyped = []              # [(words, confs, text, held)] the PC never got (it went away)
        self.vuntyped_at = 0.0
        self.vcut = False               # a phrase reached the PC only in part
        self.vwait_since = self.vwait_until = 0.0   # waiting for the PC (waitpc)
        self.vresume = False            # waitpc after "Enter reconnect": retype, then listen
        self.vwait_resume = False       # a dictation waiting for the desktop is such a resume
        self.vwatch_at = 0.0            # next memory check (VOICE_WATCH)
        self.vguard_start = None        # the memory when the worker started
        self.vsnap = None               # the last memory reading (ask and nomem screens)
        self.vlevel = "ok"              # its verdict
        self.vnomem = "g"               # the nomem screen's reason: never | hdmi | remote | paused | g
        self.vask_answer = None         # the ask screen's answer, for this run of AirKeys
        self.vno_repause = False        # a pause timed out or failed: not again for this model
        # The next dictation pauses again, also with the model still loaded:
        # our pause ended without AirKeys ("ended": no sign of life, "resume"),
        # or a model loaded without it only because the desktop was not back.
        self.vrepause = False
        self.vdesk_settle = None        # when the memory is read again after pausing
        # MemAvailable plus the model's memory once our pause settled: what
        # the desktop has taken back since, when it comes back (voice_recheck).
        self.vdesk_base = None
        self.vdesk_wait = None          # a dictation waits for our pause to end until then
        self.vdesk_next = 0.0           # ... and reads the desktop's state again then
        # When our last pause ended ("resumed"), or an attempt ended before
        # "paused" (LightDM may be starting again then too). From the start:
        # the last AirKeys' pause may still be ending (it ends as that
        # process closes, also when this one is its re-execution after an
        # update), and only a dictation waits for it (voice_plan).
        self.vdesk_back_at = self.clock()
        # vdesk_back_at is still that start: with "Never" no dictation waits
        # for it (that setting never paused, and LightDM may just be off).
        self.vdesk_back_start = True
        self.vunload = False            # the model goes once its dictation has finished
        self.valt = None                # the other engine, where its model would load (nomem)
        self.vhdmi = False              # the pause ended because HDMI was plugged in
        self.vhdmi_due = False          # ... and ends once its dictation has finished
        self.vbadpass = 0
        self.vpw_msg = ""
        self.vversion_bad = False       # the installed worker is another version's
        self.vmenu_key = "lang"         # selected row of the voice submenu
        self.vscreen_since = 0.0        # when a voice screen opened (VOICE_SCREEN_PAUSE)
        self.vback = "main"             # where a voice screen goes back to
        self.vesc_engine = False        # Esc on the intro/failed download: to the engine row
        self.vlang = None               # the model a voice screen is about: its language
        self.vengine = None             # ... and its speech engine
        self.vdl = None                 # the model download shown (voicemodels.InstallJob)
        self.vdl_err = None             # its error code
        self.vjobs = []                 # every download started (cancelled on exit)
        self.vhave = {}                 # (engine, lang) -> installed (read when the menus open)
        self.vhelp_toast = False        # "Model ready" once the help screen closes
        self.upd_startup()
        self.fb = None
        self.kbd = None
        self.open_imu()
        self.load_fonts()

    def load_fonts(self):
        def font(path, size):
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                return ImageFont.truetype(DEJAVU + "DejaVuSans.ttf", size)
        self.f_title = font(TITLE_FONT, 15)
        self.f_big = font(TITLE_FONT, 30)
        self.f_text = font(DEJAVU + "DejaVuSans.ttf", 13)
        self.f_bold = font(DEJAVU + "DejaVuSans-Bold.ttf", 13)
        self.f_small = font(DEJAVU + "DejaVuSans.ttf", 11)
        self.f_mono = font(DEJAVU + "DejaVuSansMono.ttf", 13)

    def open_imu(self):
        """Open the BMI270 if there is one. Returns True on success."""
        path = find_bmi270()
        if not path:
            return False
        try:
            imu = Imu(path)
        except (OSError, ValueError) as e:
            log("imu:", e)
            return False
        self.imu, self.pointer, self.imu_fails = imu, Pointer(imu), 0
        self.apply_motion_settings()
        self.dirty = True
        return True

    def close_imu(self):
        if self.imu:
            try:
                self.imu.close()
            except OSError:
                pass
        self.imu = self.pointer = None

    def imu_failed(self, error, now):
        """A failed IMU read (EBUSY, I2C error, driver rebind...). Only the
        first one is logged. After IMU_MAX_FAILS in a row the IMU counts as
        gone (the screen says so) and is reopened every IMU_RETRY seconds,
        instead of failing and logging 100 times a second."""
        self.imu_fails += 1
        if self.imu_fails == 1:
            log("imu read:", error)
        if self.imu_fails >= IMU_MAX_FAILS:
            log("imu: %d failed reads in a row, will reopen it" % self.imu_fails)
            self.close_imu()
            self.imu_retry = now + IMU_RETRY
            self.dirty = True

    def t(self, key, *args):
        return tr(self.settings["lang"], key, *args)

    def say(self, text, seconds=3):
        self.toast, self.toast_until = text, time.monotonic() + seconds
        self.dirty = True

    # ---------------------------------------------------- one-time notices
    # A notice is a toast that must really be seen once (e.g. a hint after an
    # upgrade). It waits until it can be read: main screen or menu (the other
    # screens draw no toasts), backlight on (it never wakes the screen) and no
    # other toast. If another toast covers it, or the screen changes or goes
    # dark first, it is shown again later. on_seen() runs once it has stayed
    # up for NOTICE_SECONDS (e.g. to remember it was shown). menu_key: its
    # text when it comes up in the menu (where "see the menu" would be odd).
    def add_notice(self, name, key, *args, on_seen=None, menu_key=None):
        if not self.has_notice(name):
            self.notices.append((name, key, args, on_seen, menu_key))

    def has_notice(self, name):
        return (any(n[0] == name for n in self.notices)
                or (self.notice is not None and self.notice[0][0] == name))

    def drop_notice(self, name):
        """A notice that is no longer needed (e.g. the user found it out)."""
        self.notices = [n for n in self.notices if n[0] != name]
        if self.notice and self.notice[0][0] == name:
            if self.toast == self.notice[1]:
                self.toast = ""
                self.dirty = True
            self.notice = None

    def notice_tick(self, now):
        if self.notice:
            entry, text, until = self.notice
            if self.toast != text or self.screen not in NOTICE_SCREENS or self.backlight.dark:
                self.notice = None          # not seen to the end: show it again later
                if self.toast == text:
                    self.toast = ""
                    self.dirty = True
                self.notices.insert(0, entry)
            elif now >= until:
                self.notice = None
                if entry[3]:
                    entry[3]()
            return
        # (Not while dictating: the dictation screen's info line is there.)
        if (self.notices and not self.toast and self.screen in NOTICE_SCREENS
                and not self.backlight.dark and self.mode != "voice"):
            entry = self.notices.pop(0)
            key = entry[4] if self.screen == "menu" and entry[4] else entry[1]
            text = self.t(key, *entry[2])
            self.say(text, NOTICE_SECONDS)
            self.notice = (entry, text, now + NOTICE_SECONDS)

    def hint_done(self, name):
        """Remember for good that a one-time hint was seen (or is no longer
        needed: the user already found what it was about)."""
        self.drop_notice(name)
        if name not in self.hints_shown:
            self.hints_shown.add(name)
            save_hints(self.hints_file, self.hints_shown)

    def apply_motion_settings(self):
        if not self.pointer:
            return
        s = self.settings
        self.pointer.style = s["motion"] if s["motion"] in ("air", "tilt") else "air"
        self.pointer.sensitivity = int(s["sensitivity"])
        self.pointer.invert_x = s["invert"] in ("x", "xy")
        self.pointer.invert_y = s["invert"] in ("y", "xy")
        self.pointer.reset()

    # ------------------------------------------------------------ daemon
    def ensure_daemon(self):
        if self.daemon or time.monotonic() - self.last_daemon_try < 2:
            return
        self.last_daemon_try = time.monotonic()
        try:
            self.daemon = ipc.connect()
            self.dirty = True
        except OSError:
            self.daemon = None
            return
        self.refresh_bt()       # (re)connected: Bluetooth may have restarted

    def drop_daemon(self):
        if self.daemon:
            self.daemon.close()
        self.daemon = None
        self.outbox.clear()
        self.status = {}
        # Typing in flight is lost with the daemon (it releases every key).
        for result in self.typer.fail_all(ipc.TYPED_LOST):
            self.voice_typed(*result)
        # airkeysd releases everything on the PC when the app's connection
        # goes, so a delayed button release (mouse_button) has nothing left
        # to do: it must not reach the next connection later.
        for bit in self.release_due:
            self.buttons &= ~bit
        self.release_due.clear()
        self.dirty = True

    def send(self, msg):
        if not self.daemon:
            return
        try:
            # EAGAIN (daemon busy) queues the message; only a real error or a
            # daemon that stopped reading drops the connection.
            self.outbox.send(self.daemon, msg)
        except OSError as e:
            log("daemon:", e)
            self.drop_daemon()

    def flush_daemon(self):
        """The socket is writable again: send what was queued."""
        if not (self.daemon and self.outbox):
            return
        try:
            self.outbox.flush(self.daemon)
        except OSError as e:
            log("daemon:", e)
            self.drop_daemon()

    def close_daemon(self):
        """On exit: give queued messages (key releases, pairing off) up to a
        second to go out, then close."""
        if not self.daemon:
            return
        if self.outbox:
            try:
                self.daemon.settimeout(0.25)
                self.outbox.flush(self.daemon, deadline=time.monotonic() + 1.0)
            except OSError:
                pass
        self.daemon.close()
        self.daemon = None

    def command(self, cmd, **kw):
        if cmd in ("connect", "disconnect", "forget", "pair"):
            # Only a device asked for by its address has its failure said
            # (connect_progress), and only until something else is asked for.
            self.wanted = kw.get("addr") if cmd == "connect" else None
        self.send(ipc.command(cmd, **kw))

    def read_daemon(self):
        while self.daemon:
            try:
                msg = self.daemon.recv(4096)
            except BlockingIOError:
                return
            except OSError:
                msg = b""
            if not msg:
                self.drop_daemon()
                return
            if msg[:1] == b"J":
                st = ipc.decode_json(msg)
                if ipc.is_event(st):
                    # An answer to our typing, not a status (see ipc.py).
                    if st.get("ev") == ipc.TYPED:
                        self.voice_typed_event(st)
                    continue
                if isinstance(st, dict):
                    changed = bt_changed(self.status, st)
                    self.status = st
                    self.dirty = True
                    self.chip_seen(st)
                    if changed:
                        # E.g. airkeysd now waits for the Bluetooth setup, or
                        # no longer does, or bluetoothd went away or came
                        # back: the status line and the menu's "Bluetooth
                        # setup" row follow bluetoothd's real state, probed
                        # again.
                        self.refresh_bt()
                    # Typed for the connected (or else last) PC's system.
                    self.kb.set_system(self.current_system() or keymap.DEFAULT_SYSTEM)
                    self.check_system_hint()
                    self.connect_progress(st)
                    if self.screen == "pair":
                        self.pair_progress(st.get("state"))

    # --------------------------------------------------------- devices
    # The remembered devices come in airkeysd's status ("devices"), the
    # connected (or else last) one first, and are connected and forgotten by
    # their address. An airkeysd older than 0.3.1 lists none: then the
    # connected (or else last) one is the list, and the plain commands, which
    # act on that one, are sent.
    def devices(self):
        """[{"id", "addr", "name", "state"}] of the remembered devices. "id"
        names one in the menu's keys: its address, or without one (an old
        airkeysd) "?" and its name."""
        st = self.status
        features = st.get("features")
        if not (isinstance(features, list) and ipc.FEATURE_DEVICES in features):
            name = st.get("host") or st.get("last_host")
            if not name:
                return []
            state = st.get("state")
            return [{"id": "?" + host_name(name), "addr": None, "name": host_name(name),
                     "state": state if state in ("connected", "connecting") else None}]
        found = {}
        listed = st.get("devices")
        for dev in listed if isinstance(listed, list) else []:
            addr = dev.get("addr") if isinstance(dev, dict) else None
            if not isinstance(addr, str) or not addr or addr in found:
                continue
            state = dev.get("state")
            found[addr] = {"id": addr, "addr": addr, "name": host_name(dev.get("name")),
                           "state": state if state in ("connected", "connecting") else None}
        return list(found.values())[:ipc.MAX_DEVICES]

    def device(self, ident):
        """The remembered device with that id, or None."""
        return next((dev for dev in self.devices() if dev["id"] == ident), None)

    def device_enter(self, dev):
        """Enter on a device: connect to it, or let go of the one connected
        (or being called). Either way the main screen shows how it goes."""
        if dev["state"]:
            # (From now on no key calls it, see let_go; another device can
            # connect from its own Bluetooth settings meanwhile.)
            self.command("disconnect")
            if not dev["addr"]:
                # An airkeysd older than 0.3.1: there any key calls it again.
                self.say(self.t("disconnected"))
            self.screen = "main"
        else:
            self.device_connect(dev)

    def device_connect(self, dev):
        """Call a remembered device, with the main screen."""
        if self.bt_in_the_way():
            return
        if dev["addr"]:
            self.command("connect", addr=dev["addr"])
            if self.daemon:
                # Shown at once: "Connected to" the one it lets go of would
                # look as if nothing had happened. airkeysd answers with a
                # status either way.
                self.status.update(
                    state="connecting", host=None, last_host=dev["name"],
                    devices=[dict(other, state="connecting" if other["id"] == dev["id"] else None)
                             for other in self.devices()])
        else:
            self.command("connect")
        self.screen = "main"

    def device_forget(self, dev):
        """Forget a device, and back to the list, where it goes away. One that
        is not connected does not hear of it: it has to be removed there too,
        or that device keeps a pairing that no longer works."""
        if dev["addr"]:
            self.command("forget", addr=dev["addr"])
        else:
            self.command("forget")
        if dev["state"] == "connected":
            self.say(self.t("forgot", short_name(dev["name"])))
        else:
            self.say(self.t("forgot_there", short_name(dev["name"])), LONG_TOAST)
        self.menu_key = "dev:" + dev["id"]

    def connect_progress(self, st):
        """The device asked for in the list connected, or could not: then say
        why (the main screen would only say "Disconnected")."""
        if self.wanted is None:
            return
        failed = st.get("connect_failed")
        if st.get("state") == "connected" and st.get("addr") == self.wanted:
            self.wanted = None
        elif isinstance(failed, dict) and failed.get("addr") == self.wanted:
            self.wanted = None
            key = CONNECT_ERRORS.get(str(failed.get("why")), "e_v_nopc")
            self.say(self.t(key, short_name(failed.get("name"))), LONG_TOAST)

    def bt_in_the_way(self):
        """No device can be paired or called now: says why (or opens the
        Bluetooth setup, when that is what is missing) and returns True."""
        self.refresh_bt()
        if self.bt_state == "needed" or (self.confined and self.service_gone()):
            self.open_setup("enable", back="menu")
        elif self.service_gone() or (self.daemon and self.bt_down()):
            self.say(self.down_text())              # nobody there, or airkeysd would refuse it
        elif self.radio_off():
            self.say(self.t("err_bt_off"), 5)       # no PC would see it, none can be called
        elif self.chip_stuck():
            self.say(self.t("err_bt_stuck"))        # airkeysd refuses it until the chip answers
        else:
            return False
        return True

    # ------------------------------------------------------- PC system
    def current_system(self):
        """The connected (or else last) PC's system as airkeysd reports it, or
        None: no PC, no daemon, or a daemon older than 0.2.0."""
        system = self.status.get("system")
        return system if isinstance(system, str) and system in keymap.SYSTEMS else None

    def pc_known(self):
        """There is a PC the 'PC system' row would change: the connected one,
        or the last one (a key press pages it)."""
        st = self.status
        return bool(self.daemon and (st.get("host") or st.get("last_host")))

    def several_pcs(self):
        count = self.status.get("pcs")
        return isinstance(count, int) and count > 1

    def system_value(self):
        if not self.pc_known():
            return self.t("sys_none")
        # A daemon older than 0.2.0 sends no system: its PCs are Windows ones.
        return self.t("sys_" + (self.current_system() or keymap.DEFAULT_SYSTEM))

    def cycle_system(self, step):
        """The 'PC system' row. Not a setting: airkeysd stores it for the
        connected (or else last) PC. Shown at once; the daemon's next status
        confirms it, or puts the old value back if it refused."""
        if not self.daemon:
            self.say(self.down_text())
            return
        if not self.pc_known():
            self.say(self.t("no_pc"))
            return
        current = self.current_system() or keymap.DEFAULT_SYSTEM
        new = SYSTEM_CHOICES[(SYSTEM_CHOICES.index(current) + step) % len(SYSTEM_CHOICES)]
        self.command("system", value=new)
        self.status["system"] = new
        self.kb.set_system(new)
        self.hint_done("pc_system")
        self.dirty = True

    def check_system_hint(self):
        """PCs paired before 0.2.0 count as Windows. Tell the user once where
        to change that: with a Linux PC they would otherwise only see some
        symbols come out wrong."""
        if (self.current_system() == keymap.DEFAULT_SYSTEM and "pc_system" not in self.hints_shown
                and not self.has_notice("pc_system")):
            self.add_notice("pc_system", "sys_hint", on_seen=lambda: self.hint_done("pc_system"))

    # ----------------------------------------------------------- pairing
    # While pairing mode is on the daemon reports "pairing" (it drops the
    # current PC first), and "connected" once the new PC has connected. A
    # "connected" seen before "pairing" is the old PC (a status sent before
    # the daemon handled our command), not a success. Meanwhile "pair_info"
    # says how far the new device is (PAIR_STAGES): it can pair and never
    # open the keyboard, and the screen must say so instead of staying on the
    # steps. However it ends, a toast says it, unless the user cancelled.
    def open_pair_os(self):
        """Ask which system the new PC runs before pairing: airkeysd stores it
        for the PC that pairs. The current (or last) PC's is preselected."""
        self.release_to_pc()
        self.pair_os_index = SYSTEM_CHOICES.index(self.current_system() or keymap.DEFAULT_SYSTEM)
        self.screen = "pair_os"
        self.dirty = True

    def ask_layout(self):
        """Is the PC keyboard's layout still to be asked? Only until the user
        chooses one, here or in the menu: on a system without a language set
        it starts as English (US), whatever keyboard the PC has."""
        return self.layout_guessed and "pc_layout" not in self.hints_shown

    def pair_os_chosen(self):
        if self.ask_layout():
            self.pair_kb_index = CHOICES["layout"].index(self.settings["layout"])
            self.screen = "pair_kb"
        else:
            self.start_pair(SYSTEM_CHOICES[self.pair_os_index])

    def pair_kb_chosen(self):
        self.settings["layout"] = CHOICES["layout"][self.pair_kb_index]
        save_settings(self.settings)
        self.kb.set_layout(self.settings["layout"])
        self.hint_done("pc_layout")
        self.start_pair(SYSTEM_CHOICES[self.pair_os_index])

    def start_pair(self, system=keymap.DEFAULT_SYSTEM):
        self.pair_system = system if system in keymap.SYSTEMS else keymap.DEFAULT_SYSTEM
        self.command("pair", on=True, system=self.pair_system)
        self.screen = "pair"
        self.pair_started = time.monotonic()
        self.pair_seen = False
        self.pair_last = None
        self.hint_done("pc_system")     # they chose a system: no need to tell them
        self.dirty = True

    def pair_info(self):
        """(stage, name) of the device being paired as airkeysd reports it, or
        None: nothing is known yet (or airkeysd is older than 0.3.1). It tells
        nothing of a PC it only guesses (one already paired for its sound),
        so the steps stay until that one connects: the user may be adding
        another."""
        info = self.status.get("pair_info")
        stage = info.get("stage") if isinstance(info, dict) else None
        if not isinstance(stage, str) or stage not in PAIR_STAGES:
            return None
        return stage, short_name(info.get("name"))

    def pair_progress(self, state):
        self.pair_last = self.pair_info() or self.pair_last
        if state == "pairing":
            self.pair_seen = True
        elif state == "connected" and self.pair_seen:
            self.screen = "main"        # the new PC is connected
            self.say(self.t("connected", host_name(self.status.get("host"))), 5)

    def pair_over(self, elapsed):
        """The pairing window ended without a device connected (time is up, or
        airkeysd ended it or never began): leave the screen, saying why."""
        self.leave_pair()
        # (Just after the setup an error is only Bluetooth starting again.)
        problem = self.bt_problem() or (None if self.bt_settling() else self.error_text())
        if problem:
            text = problem
        elif elapsed < PAIR_SECONDS - PAIR_GRACE:
            text = self.t("pair_stopped")
        elif self.pair_last and self.pair_last[0] in PAIRED_STAGES:
            text = self.t("pair_time_dev", self.pair_last[1])   # (it stays in the list)
        else:
            text = self.t("pair_time")
        self.say(text, LONG_TOAST)

    def leave_pair(self):
        """Leave the pair screen without a new PC. Pairing mode is turned off
        explicitly: the daemon would otherwise stay discoverable and accept
        any pairing until its own timer ends."""
        self.command("pair", on=False)
        self.screen = "menu"
        self.dirty = True

    # ------------------------------------------------------------ updates
    # One update job at a time (upd_task): a check of the Store's catalog
    # (automatic, by hand, or the first step of Update now) or the install
    # through sudo. Jobs run in background threads and tick() picks up their
    # results, so typing and pointing never wait for the network.
    # Update screen: ask -> working (check, then the root helper; sudo may
    # ask for the password) -> restart, or error.
    def upd_startup(self, environ=None):
        """At start: the offer still worth showing (newer than this version),
        and whether to say "Updated to X" (the re-exec's marker, or an update
        that finished while AirKeys was closed)."""
        env = os.environ if environ is None else environ
        st = self.upd_state
        before = dict(st)
        old = env.pop(updater.UPDATED_ENV, None)
        self.updated = store.debian_version(old) or st["updating_to"] == __version__
        st["updating_to"] = None
        offer = self.stored_offer()
        if offer is None:
            st["offered"] = None
        elif self.settings["updates"] == "auto":    # Off: kept, but not shown
            self.show_stored_offer(offer)
        if not store.is_newer(st["store_only"], __version__):
            st["store_only"] = None                 # e.g. installed from the Store app
        elif offer is None and self.settings["updates"] == "auto":
            self.show_stored_store(st["store_only"])
        if st != before:
            updater.save_state(self.upd_file, st)

    def stored_offer(self):
        """update.json's offer if it is still worth showing: newer than this
        version and not rejected."""
        st = self.upd_state
        offer = None if self.confined else st["offered"]    # (no Update now in a sandbox)
        if (offer and store.is_newer(offer["version"], __version__)
                and offer["version"] not in st["rejected"]):
            return offer
        return None

    def show_stored_offer(self, offer):
        self.upd_offer = offer
        self.dirty = True
        if self.upd_state["notified"] != offer["version"]:
            self.queue_update_notice(offer["version"])

    def show_stored_store(self, version):
        """update.json's store_only version (newer than this one): its row,
        and its one-time notice if that was never seen."""
        self.upd_store = version
        self.dirty = True
        if self.upd_state["store_notified"] != version:
            self.queue_store_notice(version)

    def set_offer(self, offer, keep=True):
        """The release on offer (None: none). keep: remember it in update.json
        (a check by hand while automatic checks are Off is for this session)."""
        self.upd_offer = offer
        if offer is None:
            self.drop_notice("update")
            self.upd_state["offered"] = None
        elif keep:
            self.upd_state["offered"] = offer
        self.dirty = True

    def set_store_only(self, version, keep=True):
        """A newer release only the Store app may install (None: none). It
        never becomes an offer: no Update now, no badge, nothing for sudo;
        the menu shows a "store" row that points to the Store app."""
        self.upd_store = version
        if version is None:
            self.drop_notice("store")
            self.upd_state["store_only"] = None
        elif keep:
            self.upd_state["store_only"] = version
        self.dirty = True

    def queue_update_notice(self, version):
        """The one-time "New AirKeys X" toast: shown only where and when it
        can be read, and remembered only after it was (see add_notice)."""
        self.drop_notice("update")
        self.add_notice("update", "upd_toast", version, menu_key="upd_found",
                        on_seen=lambda: self.update_noticed(version))

    def queue_store_notice(self, version):
        """The one-time "AirKeys X: use the Store app" toast, like the update
        notice (remembered on its own: the same version may later be offered
        here, or turn out to be only for the Store app, and get that notice)."""
        self.drop_notice("store")
        self.add_notice("store", "upd_store_only", version,
                        on_seen=lambda: self.store_noticed(version))

    def update_noticed(self, version):
        self.upd_state["notified"] = version
        updater.save_state(self.upd_file, self.upd_state)

    def store_noticed(self, version):
        self.upd_state["store_notified"] = version
        updater.save_state(self.upd_file, self.upd_state)

    def upd_tick(self, now):
        task = self.upd_task
        if task is not None and task.done:
            kind = self.upd_task_kind
            self.upd_task = self.upd_task_kind = None
            if kind == "check":
                self.check_done(task.result)
            else:
                self.install_done(task.result)
        if self.screen == "update" and self.upd_step == "working":
            self.note_activity(now)     # keep the progress lit
            if now - self.last_frame >= WORKING_FRAME:
                self.dirty = True       # the moving bar, a few times a second
        if now >= self.upd_next_check:
            self.upd_next_check = now + self.auto_check()

    def auto_check(self):
        """Start an automatic check if it is due and nothing is in the way.
        Returns the seconds until the next look."""
        if self.upd.disabled or self.settings["updates"] != "auto":
            return updater.EVAL_EVERY
        if (self.upd_task is not None or self.mode in ("mouse", "voice")
                or self.screen in NO_CHECK_SCREENS or self.voice_mic()):
            return updater.BUSY_RETRY
        if not updater.due(self.upd_state, time.time()):
            return updater.EVAL_EVERY
        if self.upd.needs_route and not self.upd_route():
            return updater.NO_ROUTE_RETRY      # e.g. Wi-Fi not up yet after boot
        self.spawn_check(manual=False)
        return updater.EVAL_EVERY

    def spawn_check(self, manual):
        self.upd_state["last_attempt"] = time.time()
        updater.save_state(self.upd_file, self.upd_state)
        self.upd_manual = manual
        self.upd_task_kind = "check"
        self.upd_task = self.upd_spawn(self.upd.check)
        self.dirty = True

    def check_now(self):
        """Enter on "Check for updates" or "Version" (also with automatic checks Off)."""
        if self.upd_task_kind == "check":
            self.upd_manual = True          # one is running: just say its result
        elif self.upd_task is None:
            self.spawn_check(manual=True)
        else:
            return
        self.say(self.t("upd_checking"), 60)

    def check_done(self, res):
        manual, self.upd_manual = self.upd_manual, False
        res = res if isinstance(res, dict) else {"result": "error"}
        result = res.get("result")
        offer = updater.clean_offer(res.get("offer"))
        st = self.upd_state
        if result in ("available", "current", "store_only"):
            st["last_ok"] = time.time()     # only when a catalog was really read
        store_only = res.get("version")
        if result == "available" and offer is not None and (
                self.confined or offer["version"] in st["rejected"]):
            # In a sandbox only the Store app can install it (Update now
            # needs sudo). Or its download failed AirKeys' checks once (the
            # error screen said to use the Store app): never offered again,
            # but if it is newer, still not "up to date".
            result, store_only = "store_only", offer["version"]
        elif result == "available" and offer is None:
            result = "current"
        if result == "store_only" and not store.is_newer(store_only, __version__):
            result = "current"
        # Update now is waiting for this check (its first step).
        waiting = self.screen == "update" and self.upd_step == "working" and self.upd_stage == "check"
        auto = self.settings["updates"] == "auto"
        seen = manual or waiting            # the user is looking for the answer
        if result == "available":
            self.set_store_only(None)
            if seen or auto:                # (a late automatic one after "Off" is dropped)
                version = offer["version"]
                new = not self.upd_offer or self.upd_offer["version"] != version
                self.set_offer(offer, keep=auto)
                if seen:
                    self.drop_notice("update")
                    st["notified"] = version
                    if manual and not waiting:
                        self.say(self.t("upd_found", version), 5)
                        if self.screen == "menu":
                            self.menu_key = "update"
                elif st["notified"] != version and (new or not self.has_notice("update")):
                    self.queue_update_notice(version)
        elif result == "store_only":
            # Newer, but only the Store app may install it (e.g. its address
            # is not one AirKeys pins): say so, never offer Update now.
            self.set_offer(None)
            if seen or auto:
                new = self.upd_store != store_only
                self.set_store_only(store_only, keep=auto)
                if seen:
                    self.drop_notice("store")
                    st["store_notified"] = store_only
                    if manual and not waiting:
                        self.say(self.t("upd_store_only", store_only), 5)
                        if self.screen == "menu":
                            self.menu_key = "store"
                elif st["store_notified"] != store_only and (new or not self.has_notice("store")):
                    self.queue_store_notice(store_only)
        elif result == "current":
            self.set_offer(None)
            self.set_store_only(None)
            if manual and not waiting:
                self.say(self.t("upd_none", res.get("installed") or __version__), 5)
        else:
            updater.log("check:", result)
            if manual and not waiting:
                self.say(self.t("upd_offline" if result == "offline" else "upd_failed"), 5)
        updater.save_state(self.upd_file, st)
        self.dirty = True
        if waiting:
            self.update_checked(result)

    def updates_changed(self):
        """The "Check for updates" row was switched Auto/Off. Off hides the
        badge, row and notice; the offer stays in update.json, so Auto shows
        it again at once: the last successful check still counts for a day,
        and no check runs before it is due."""
        if self.settings["updates"] == "off":
            self.upd_offer = self.upd_store = None
            self.drop_notice("update")
            self.drop_notice("store")
            self.dirty = True
            self.say(self.t("upd_auto_off"))
        else:
            if self.upd_offer:              # found by hand while Off: keep it now
                self.set_offer(self.upd_offer)
                updater.save_state(self.upd_file, self.upd_state)
            elif self.upd_store:
                self.set_store_only(self.upd_store)
                updater.save_state(self.upd_file, self.upd_state)
            else:
                offer = self.stored_offer()
                if offer:
                    self.show_stored_offer(offer)
                elif store.is_newer(self.upd_state["store_only"], __version__):
                    self.show_stored_store(self.upd_state["store_only"])
            self.upd_next_check = min(self.upd_next_check,
                                      time.monotonic() + self.upd.first_delay)
            self.say(self.t("upd_auto_on"))

    def open_update(self):
        """Enter on "Update to X": the ask step (keys released on the PC).
        Not while the Bluetooth chip is being restarted: the install would
        restart airkeysd in the middle of it."""
        if not self.upd_offer:
            return
        if self.chip_job is not None:
            self.say(self.t("chip_working"))
            return
        self.voice_unload()             # the update replaces its files and restarts AirKeys
        self.release_to_pc()
        self.screen = "update"
        self.upd_step, self.upd_stage = "ask", None
        self.upd_target = self.upd_offer["version"]
        self.upd_msg, self.upd_hint, self.upd_badpass = "", None, 0
        self.password = ""
        self.dirty = True

    def set_phase(self, phase, slice_name=None):
        """The phase shown, and the bar's slice (the same name, but
        "recheck" for the helper's own check of the Store)."""
        self.upd_phase, self.upd_pct = phase, None
        self.upd_progress.enter(slice_name or phase, self.clock())
        self.dirty = True

    def start_update(self):
        """Enter on the ask step. With a low battery (and no charger) it does
        not start: a power cut while dpkg runs would leave AirKeys broken."""
        level = self.battery if self.battery is not None else battery_percent()
        if level is not None and level < BATTERY_MIN and not battery_charging():
            self.upd_fail("battery")
            return
        self.upd_step, self.upd_stage = "working", "check"
        self.upd_progress.reset(self.clock())      # a new attempt: the bar starts again
        self.set_phase("check")
        self.upd_started = False
        if self.upd_task_kind == "check":
            return                      # one is running: its answer goes on (check_done)
        if self.upd_task is not None:
            self.upd_fail("busy")
            return
        last = self.upd_state.get("last_ok")
        if self.upd_offer and last is not None and 0 <= time.time() - last < updater.FRESH:
            self.update_checked("available")    # just checked: no second download
        else:
            self.spawn_check(manual=False)

    def update_checked(self, result):
        """Update now's own check is done: install the version on offer (it
        may be newer than the one first shown), or say why not."""
        if result == "available" and self.upd_offer:
            self.upd_target = self.upd_offer["version"]
            self.start_install(None)
        else:
            self.upd_fail({"current": "gone", "offline": "offline",
                           "store_only": "store_only"}.get(result, "error"))

    def start_install(self, password):
        """Run the root helper through sudo: without a password first; with
        the one typed when sudo asked for it. The password travels only in a
        Secret, to sudo's stdin."""
        self.upd_step, self.upd_stage = "working", "install"
        self.voice_unload()
        self.set_phase("auth")
        self.upd_started = False
        self.upd_cancel = cancel = threading.Event()
        self.upd_state["updating_to"] = self.upd_target
        updater.save_state(self.upd_file, self.upd_state)
        secret = updater.Secret(password) if password else None
        password = None
        upd, version, events = self.upd, self.upd_target, self.upd_event
        self.upd_task_kind = "install"
        self.upd_task = self.upd_spawn(lambda: upd.install(version, secret, events, cancel))

    def upd_event(self, kind, value):
        """Progress from the install job's thread (plain attribute writes)."""
        if kind == "started":
            self.upd_started = True     # sudo let the helper run: no cancel any more
            self.set_phase("check", "recheck")
        elif kind == "phase":
            # (The helper's own "check" is its slice, not the app's one.)
            self.set_phase(value, "recheck" if value == "check" and self.upd_started else None)
        elif kind == "pct":
            self.upd_pct = value
            self.upd_progress.real(value, self.clock())
        elif kind == "installer":
            self.upd_progress.installer(value, self.clock())
            updater.log("installing with %s" % value)
        self.dirty = True

    def upd_cancellable(self):
        return self.upd_stage == "check" or (self.upd_stage == "install" and not self.upd_started
                                             and self.upd_cancel is not None)

    def cancel_update(self):
        """Esc while it can still be stopped: during its check (which goes on
        in the background) or while sudo has not started the helper."""
        if self.upd_stage == "check":
            self.leave_update(self.t("upd_cancelled"))
        elif self.upd_cancel is not None:
            self.upd_cancel.set()       # the job ends with "cancelled" in a moment

    def install_done(self, result):
        cancelled = self.upd_cancel is not None and self.upd_cancel.is_set()
        self.upd_cancel = None
        result = result if isinstance(result, str) else "error"
        if cancelled and result in ("password", "badpass"):
            result = "cancelled"        # Esc came while sudo was answering: no new prompt
        if result == "ok":
            self.set_offer(None)
            updater.save_state(self.upd_file, self.upd_state)
        if self.exit_after_update:      # SIGTERM meanwhile: quit, no restart
            self.password = ""
            self.running = False
        elif result == "ok":
            self.finish_update()
        elif result == "password":
            self.upd_step, self.upd_msg = "password", ""
        elif result == "badpass":
            self.upd_badpass += 1
            if self.upd_badpass >= 3:
                self.upd_fail("badpass")
            else:
                self.upd_step, self.upd_msg = "password", "e_badpass"
        elif result == "cancelled":
            self.leave_update(self.t("upd_cancelled"))
        else:
            self.upd_fail(result)
        self.dirty = True

    def upd_fail(self, code):
        self.upd_step, self.upd_stage = "error", None
        self.upd_msg = updater.ERROR_KEYS.get(code, "e_upd_error")
        self.upd_hint = updater.HINT_KEYS.get(code)
        self.password = ""
        st = self.upd_state
        if code == "verify" and self.upd_target and self.upd_target not in st["rejected"]:
            st["rejected"] = (st["rejected"] + [self.upd_target])[-10:]   # never offered again
        if (code in ("verify", "gone") and self.upd_offer
                and self.upd_offer["version"] == self.upd_target):
            self.set_offer(None)
        self.not_updating()
        updater.save_state(self.upd_file, st)
        updater.log("update to %s: %s" % (self.upd_target, code))
        self.dirty = True

    def not_updating(self):
        """No install is running or will run for this attempt: update.json's
        updating_to (which makes the next start say "Updated to X") only
        stands for an install that may still finish without us."""
        if self.upd_task_kind != "install":
            self.upd_state["updating_to"] = None

    def leave_update(self, toast=None):
        self.password = ""
        self.screen = "menu"
        self.upd_step, self.upd_stage = "ask", None
        if self.upd_state["updating_to"] and self.upd_task_kind != "install":
            self.not_updating()
            updater.save_state(self.upd_file, self.upd_state)
        if toast:
            self.say(toast)
        self.dirty = True

    def finish_update(self):
        """Installed. main() re-executes the new version once run() has
        cleaned up (backlight, keys, daemon socket, keyboard grab,
        framebuffer, IMU, lock), in the same process: APPLaunch keeps
        waiting for it."""
        self.set_phase("restart")
        self.draw_now()
        if os.access(updater.APP_BIN, os.X_OK):
            self.restart_env = updater.restart_env(__version__)
            self.running = False
        else:
            self.upd_step = "done"      # "Updated to X. Open AirKeys again."

    def on_term(self):
        """SIGTERM/SIGINT. During the install AirKeys stays until it ends (the
        install itself would go on anyway) and then exits without restarting."""
        if self.upd_task_kind == "install":
            self.exit_after_update = True
            self.password = ""
            if self.upd_cancel is not None:
                self.upd_cancel.set()   # only stops sudo before the helper starts
            self.dirty = True
        else:
            self.running = False

    def update_key(self, code):
        step = self.upd_step
        if step == "ask":
            if code in (KEY_ENTER, KEY_SPACE):
                self.start_update()
            elif code in (KEY_ESC, KEY_BACKSPACE):
                self.leave_update()
        elif step == "working":
            # Esc only while it can still be stopped; never during the
            # download and install (nothing to undo halfway).
            if code in (KEY_ESC, KEY_BACKSPACE) and self.upd_cancellable():
                self.cancel_update()
        elif step == "error":
            if code in (KEY_ENTER, KEY_ESC, KEY_BACKSPACE):
                self.leave_update()
        elif step == "done" and code in (KEY_ENTER, KEY_ESC, KEY_BACKSPACE):
            self.running = False

    # ---------------------------------------------------- Bluetooth setup
    @property
    def bt_state(self):
        """"ready", "needed" or "stopped" (btsetup.state), None before the
        first probe. /proc shows whether bluetoothd runs and has its input
        plugin, and airkeysd says itself when that plugin is in its way
        (HID_BUSY): normally it is not. A sandbox (Gh0st OS) shows only the
        app's own processes, which the probe takes for "stopped": there,
        bluetoothd runs if airkeysd knows an adapter."""
        busy = self.status.get("error") == HID_BUSY
        if (self.bt_proc == "needed" and self.daemon
                or self.bt_proc == "stopped" and self.status.get("adapter") is not None):
            return "needed" if busy else "ready"
        return self.bt_proc

    def bt_not_needed(self):
        """AirKeys works, and not because of the Bluetooth setup: there is
        nothing to do or to undo."""
        return (bool(self.daemon) and self.bt_proc != "ready" and self.bt_state == "ready"
                and not self.bt_saved())

    def refresh_bt(self):
        state = self.bt_probe()
        if state != self.bt_proc:
            self.bt_proc = state
            self.dirty = True

    def service_gone(self):
        """airkeysd cannot be reached, and it is not just starting again
        after the setup."""
        return not self.daemon and not self.bt_settling()

    def down_text(self):
        """What to say while nothing can reach a PC: Bluetooth itself is
        stopped (airkeysd says so; without it /proc, which in a sandbox
        cannot tell), or AirKeys' own service is not running."""
        bluetooth = self.daemon or (self.bt_proc == "stopped" and not self.confined)
        return self.t("no_service" if bluetooth else "no_daemon")

    def open_setup(self, action, back="main"):
        """The Bluetooth setup, undoing it, or coexistence on or off: ask
        first, then sudo. In a sandbox, at once the command to type in a
        terminal (render_manual)."""
        self.release_to_pc()
        self.screen = "setup"
        self.setup_action, self.setup_back = action, back
        self.setup_step = "manual" if self.confined else "ask"
        self.setup_msg, self.password = "", ""
        self.dirty = True

    def setup_service(self):
        """On the screen with the command: is AirKeys' service what is
        missing, the Bluetooth setup being done?"""
        return self.setup_action == "enable" and not self.daemon and self.bt_saved()

    def setup_tick(self):
        """The screen with the command goes on by itself once it was typed.
        The setup counts as done when airkeysd says so (it knows an adapter,
        and the HID channels are its own), not when its file is there: between
        the two, Bluetooth and airkeysd restart. (Coexistence leads nowhere:
        Esc is back to its row, which says how it is now.)"""
        if self.screen != "setup" or self.setup_step != "manual":
            return
        st = self.status
        if self.setup_action == "enable":
            if self.daemon and st.get("adapter") is not None and st.get("error") != HID_BUSY:
                # (With another error, e.g. Bluetooth off, its own text is
                # what comes next, not "ready".)
                self.setup_finished(None if st.get("error") else "bt_done")
        elif self.setup_action == "disable":
            if not self.bt_saved():
                self.say(self.t("bt_restored"))
                self.screen = "main"

    def setup_finished(self, done):
        """The Bluetooth setup is done, here or in a terminal: on to what
        comes next. done: the toast that says so (an i18n key), or None."""
        back = "main" if self.status.get("last_host") else "menu"
        self.refresh_coex()
        if self.coex_info_due():
            # Once; it then leads to the same place. It draws no toasts, so
            # the setup's result waits until it is closed.
            if done:
                self.add_notice(done, done)
            self.open_coex_info(back)
            return
        if done:
            self.say(self.t(done))
        if back == "main":
            self.screen = "main"
            self.dirty = True
        else:
            self.open_menu("pair")      # next step: pair a PC

    def leave_setup(self):
        self.password = ""
        self.screen = self.setup_back
        self.dirty = True

    def password_key(self, code):
        """Typing on a password step, for the Bluetooth setup, an update or
        the desktop pause (raw key codes: F/Z/X/C are letters here)."""
        self.dirty = True
        update = self.screen == "update"
        if code == KEY_ESC:
            if update:
                self.leave_update(self.t("upd_cancelled"))
            elif self.screen == "voice_pw":
                self.password = ""
                self.screen = "main"
            else:
                self.leave_setup()
        elif code == KEY_ENTER:
            if self.password:
                password, self.password = self.password, ""
                if update:
                    self.start_install(password)
                elif self.screen == "voice_pw":
                    self.screen = "main"
                    self.voice_pause(updater.Secret(password))
                else:
                    self.run_setup(password)
        elif code == KEY_BACKSPACE:
            self.password = self.password[:-1]
            self.clear_password_msg()
        elif not (KEY_LEFTCTRL in self.held or KEY_LEFTALT in self.held):
            ch = keymap.local_char(code, any(k in self.held for k in SHIFT_KEYS))
            if ch and len(self.password) < btsetup.MAX_PASSWORD:
                self.password += ch
                self.clear_password_msg()

    def clear_password_msg(self):
        if self.screen == "update":
            self.upd_msg = ""
        elif self.screen == "voice_pw":
            self.vpw_msg = ""
        else:
            self.setup_msg = ""

    def run_setup(self, password=None):
        """Apply (or undo) the Bluetooth change, or restart the chip: first
        without a password, then with the one typed. Blocks for the few
        seconds sudo and the Bluetooth restart take (up to about 20 s for the
        chip); the screen says so meanwhile."""
        if self.setup_action in btsetup.COEX_ACTIONS and self.coex_refused():
            self.leave_setup()          # the toast says why, on the menu
            return
        self.setup_step, self.setup_msg = "working", ""
        self.draw_now()
        # (A SIGTERM meanwhile only ends the main loop once this returns.)
        result = self.bt_helper(self.setup_action, password)
        password = None
        self.discard_pending_keys()
        self.dirty = True
        if self.setup_action == btsetup.RESET:
            self.chip_done(result)
            return
        if self.setup_action in btsetup.COEX_ACTIONS:
            self.coex_done(result)
            return
        # Judge by what bluetoothd really does now: a later drop-in can
        # override ours, a timed-out helper may still have finished, and a
        # failed one may have left Bluetooth down.
        # (bt_proc, the probe alone: airkeysd's last status is from before.)
        self.refresh_bt()
        if result == "ok" and self.bt_proc not in btsetup.EXPECTED[self.setup_action]:
            result = "notapplied"
        elif result == "timeout" and self.bt_proc == btsetup.EXPECTED[self.setup_action][0]:
            result = "ok"       # finished after all ("stopped" may be mid-restart)
        if result == "ok":
            if self.setup_action == "enable":
                # "stopped": saved, takes effect when Bluetooth next starts.
                if self.bt_proc == "ready":
                    self.bt_settle_until = self.clock() + BT_SETTLE
                self.setup_finished("bt_saved" if self.bt_proc == "stopped" else "bt_done")
            else:
                self.say(self.t("bt_restored_saved" if self.bt_proc == "stopped" else "bt_restored"))
                self.screen = "main"
        elif result in ("password", "badpass"):
            self.setup_step = "password"
            self.setup_msg = "e_badpass" if result == "badpass" else ""
        else:
            log("bluetooth setup:", result)
            self.setup_step, self.setup_msg = "error", "e_" + result

    # ---------------------------------------------- WiFi/BT coexistence
    # On by default: after the update a small service (airkeys-zero-coex,
    # see btcoex.py) turns it on and keeps it on, with the app closed too.
    # The app only shows it and lets the user turn it off and on again:
    # - a one-time info screen at start, once the service reports "on" (not
    #   over the Bluetooth setup, which comes first; chained after it), and
    #   never from tick(), so an Enter typed for the PC can't dismiss it;
    # - the menu row "WiFi/BT coexistence" (On / Off / Pending): Enter on On
    #   asks first, then runs "airkeys-zero-bluetooth coex-off" through sudo
    #   (the setup screen's machinery, password step included); on Off it
    #   runs coex-on at once.
    # The view is read at start, when the menu opens (and every COEX_REFRESH
    # s while it is open), after each helper run and after a chip restart.
    def refresh_coex(self):
        # systemctl is asked at most once per refresh: the view asks it when
        # the service has not reported, and "pending" needs it again.
        asked = []

        def unit():
            if not asked:
                asked.append(self.coex_unit_fn())
            return asked[0]

        try:
            view = self.coex_view_fn(unit=unit)
        except (OSError, ValueError) as e:
            log("wifi/bt coexistence:", e)
            view = "absent"
        self.coex_checked = self.clock()
        if view == "pending":
            # Is the service still trying by itself (see coex_enter)?
            self.coex_unit = unit()
        if view != self.coex:
            self.coex = view
            self.dirty = True

    def coex_running(self):
        return self.coex_unit in COEX_UNIT_RUNNING

    def coex_value(self):
        """The menu row's value: On also while it waits for the WiFi or the
        chip had it on by itself (the footer says which)."""
        if self.coex in ("on", "waiting", "system"):
            return self.t("coex_on_v")
        return self.t("off" if self.coex == "off" else "coex_pending_v")

    def coex_footer(self):
        if self.coex == "pending":
            return "coex_retry_hint" if self.coex_running() else "coex_pending_hint"
        return {"waiting": "coex_nowifi_hint",
                "system": "coex_system_hint"}.get(self.coex, "coex_row_hint")

    def coex_info_due(self):
        """Is the one-time "WiFi/BT coexistence on" screen still to be shown?
        Only once the service has really turned it on (until then, at a later
        start), and never instead of the Bluetooth setup."""
        return (self.coex == "on" and self.bt_state != "needed"
                and "coex_info" not in self.hints_shown)

    def open_coex_info(self, back="main"):
        self.release_to_pc()
        self.screen = "coex_info"
        self.coex_info_back = back
        self.coex_info_since = self.clock()
        self.dirty = True

    def coex_info_key(self, code):
        """Enter, Esc or Backspace: seen. Where the app would have gone: the
        menu on "Pair" if no PC is known yet, else the main screen."""
        if (code == KEY_ENTER
                and self.clock() - self.coex_info_since < COEX_INFO_PAUSE - CLOCK_SLACK):
            return
        if code not in (KEY_ENTER, KEY_ESC, KEY_BACKSPACE):
            return
        self.hint_done("coex_info")
        st = self.status
        # (At start, airkeysd's first status may have come while this was up,
        # too late for run() to open the menu by itself.)
        if self.coex_info_back == "menu" or (st and not st.get("last_host")
                                             and st.get("state") != "connected"):
            self.open_menu("pair")
        else:
            self.screen = "main"
        self.dirty = True

    def coex_still_trying(self):
        """Is the coexistence service running (so it keeps trying by itself)?
        refresh_coex only asks systemctl for "pending"; "waiting" can also
        mean a service that is starting, so it is asked here."""
        if self.coex != "pending":
            self.coex_unit = self.coex_unit_fn()
        return self.coex_running()

    def coex_seen(self):
        """The user turned it on from the menu: no need to tell them it is on."""
        self.hint_done("coex_info")

    def coex_leave(self):
        """After a coexistence helper run: back to where it was started."""
        if self.setup_back == "menu":
            self.open_menu("coex", coex_fresh=True)    # (coex_done just read the view)
        else:
            self.leave_setup()

    def coex_refused(self):
        """A coexistence change is refused while the chip is being restarted
        or an update installs (whose postinst restarts the coexistence
        service, or removes it): says so and returns True. An update check
        only reads the catalog, so it does not stand in the way."""
        if self.chip_job is not None:
            self.say(self.t("chip_working"))
        elif self.upd_task is not None and self.upd_task_kind != "check":
            self.say(self.t("e_upd_busy"))
        else:
            return False
        return True

    def coex_enter(self):
        """Enter on the menu row, judged on a fresh view."""
        self.refresh_coex()
        view = self.coex
        if view == "system":
            self.say(self.t("coex_system_hint"))    # not AirKeys' to change
        elif view == "pending" and self.coex_running():
            # It keeps trying by itself (with a pause between tries).
            self.say(self.t("coex_retry_hint"))
        elif self.coex_refused():
            pass
        elif view in ("on", "waiting"):
            self.open_setup(btsetup.COEX_OFF, back="menu")     # asks first
        elif view in ("off", "pending"):
            self.open_setup(btsetup.COEX_ON, back="menu")
            if not self.confined:
                self.run_setup()            # (the default: nothing to ask)

    def coex_done(self, result):
        """The helper's answer, judged on what is there now: a timed-out
        coex-on may have finished, and coex-off's marker means "off from now
        on" whatever else failed (the chip's own values then come back at
        the latest when the CardputerZero restarts)."""
        action = self.setup_action
        self.refresh_coex()
        if action == btsetup.COEX_ON and result == "timeout" and self.coex in ("on", "system"):
            result = "ok"
        if action == btsetup.COEX_OFF and result in ("off_later", "timeout", "error"):
            result = "off_later" if self.coex_marked() else "error"
        if result != "ok":
            log("wifi/bt coexistence %s: %s" % (action, result))
        if (action == btsetup.COEX_ON and result == "error" and not self.coex_marked()
                and self.coex in ("waiting", "pending") and self.coex_still_trying()):
            # The marker is gone and the service runs: it keeps trying by
            # itself (an error screen saying "do it by hand" would only
            # restart it). The row's own footer says the same.
            self.coex_seen()
            self.say(self.t(self.coex_footer()), 5)
            self.coex_leave()
        elif result in ("ok", "off_later"):
            if action == btsetup.COEX_OFF:
                # If it is ever turned on again without the user (a
                # reinstall, or a downgrade and an update, forget the off
                # marker), the one-time screen says so again.
                if "coex_info" in self.hints_shown:
                    self.hints_shown.discard("coex_info")
                    save_hints(self.hints_file, self.hints_shown)
                self.say(self.t("coex_off_done" if result == "ok" else "coex_off_later"), 5)
            else:
                self.coex_seen()
                self.say(self.t("coex_done" if self.coex in ("on", "system") else "coex_saved"), 5)
            self.coex_leave()
        elif result in ("password", "badpass"):
            self.setup_step = "password"
            self.setup_msg = "e_badpass" if result == "badpass" else ""
        else:
            self.setup_step, self.setup_msg = "error", COEX_ERRORS.get(result, "e_coex_error")

    # ------------------------------------------- Bluetooth chip not responding
    # airkeysd reports BT_STUCK once the controller has missed two probes in
    # a row (see daemon.probe_controller): nothing reaches a PC until the chip
    # is restarted (airkeys-zero-bluetooth reset-controller rebinds its UART
    # driver, which reloads its firmware). The user asked that AirKeys try
    # that by itself first, without bothering them: chip_tick runs the helper
    # in the background through "sudo -n" only (it never prompts, and the
    # password screen is never shown for it), at most CHIP_AUTO_MAX times per
    # rolling hour, only from the main screen or the menu and never while an
    # update installs. The status line says "Restarting the Bluetooth chip…",
    # then "Bluetooth chip restarted". Restarting the chip drops any other
    # Bluetooth connection of the CardputerZero, which is broken at that
    # point anyway.
    #
    # Only when that cannot be done (sudo wants a password, the hour's
    # restarts are used up, or a restart failed) does the app ask: "Bluetooth
    # chip not responding" with "Enter: restart the chip" under it, and a menu
    # row; that path may show the password screen, so Enter acts only after a
    # pause in typing (chip_offer_ready). After CHIP_MAX_FAILS
    # failures, or when the helper finds no chip it can restart, it says
    # "Restart the CardputerZero." instead, which always fixes it. Typing on
    # the PC is never affected otherwise: no PC can receive anything while
    # the chip is stuck.
    def chip_stuck(self):
        """Does airkeysd say the chip is not responding, with nothing more
        urgent to show? Not while connected or pairing, not while the
        Bluetooth setup is needed or bluetoothd is down (those come first),
        and not just after a restart (BT_SETTLE)."""
        st = self.status
        return (bool(self.daemon) and st.get("error") == BT_STUCK
                and st.get("state") not in ("connected", "pairing", "connecting")
                and self.bt_state != "needed" and not self.bt_down() and not self.bt_settling())

    def chip_lost(self):
        """A restart failed and left no Bluetooth adapter at all (bluetoothd
        runs, airkeysd knows no adapter): airkeysd no longer says "stuck",
        but no PC can connect, and restarting the chip again would find
        nothing to restart. Only the CardputerZero's restart helps."""
        st = self.status
        return (bool(self.daemon) and self.chip_fails > 0 and self.bt_state == "ready"
                and st.get("adapter") is None
                and st.get("state") not in ("connected", "pairing", "connecting")
                and not self.bt_settling())

    def chip_asks(self):
        """Is the automatic restart ruled out, so the user is asked instead?
        sudo wants a password (or can never work: a sandbox), a restart
        already failed (or found no chip to restart), or the hour's automatic
        restarts are used up."""
        return (self.confined or self.chip_need_pw or self.chip_fails > 0 or self.chip_no_uart
                or len(recent_restarts(self.chip_restarts, self.wall_clock())) >= CHIP_AUTO_MAX)

    def chip_hopeless(self):
        """Is "Restart the CardputerZero." all that is worth suggesting? In a
        sandbox always: that fixes it too, and needs no command."""
        return (self.confined or self.chip_no_uart or self.chip_fails >= CHIP_MAX_FAILS
                or self.chip_lost())

    def chip_offer(self):
        """Does the main screen offer "Enter: restart the chip" (so Enter
        restarts it, see chip_offer_ready)?"""
        return (self.chip_job is None and self.chip_stuck() and self.chip_asks()
                and not self.chip_hopeless())

    def chip_offer_tick(self, now):
        """Note when the offer appeared (chip_offer_ready): only while it is
        really drawn, on the lit main screen with no toast over it. Not while
        another screen (the one-time coexistence info, the menu) is up: the
        Enter that closes that one, and a second one right after, must not
        find the offer already counted as read."""
        if (not self.chip_offer() or self.screen != "main" or self.toast
                or self.backlight.dark):
            self.chip_offer_since = None
        elif self.chip_offer_since is None:
            self.chip_offer_since = now

    def chip_offer_ready(self, now, input_at=None):
        """Does an Enter on the main screen restart the chip now? Only once
        the user can have read the offer: it has been on the lit screen for
        CHIP_OFFER_PAUSE s, with no other input for the PC meanwhile
        (input_at: the last one before this Enter, self.input_at by
        default). Since 0.2.1 airkeysd drops a PC's link seconds into a
        freeze, while the user is most likely still typing on the PC: an
        Enter at the end of a line must not start the restart (with a sudo
        that wants a password, the next line would go to the password
        screen). In keyboard mode Enter itself does not count as input, so
        pressing it again works. In mouse mode it is a click: every key
        counts, Enter too, and so does pointer motion (see handle_key and
        tick), so a lone Enter after a pause acts, but clicks in a row or a
        click right after pointing do not."""
        since = self.chip_offer_since
        if input_at is None:
            input_at = self.input_at
        return (since is not None and self.chip_offer()
                and now - max(since, input_at) >= CHIP_OFFER_PAUSE - CLOCK_SLACK)

    def chip_menu_row(self):
        """The menu's "Restart Bluetooth chip": whenever the user is asked,
        also after CHIP_MAX_FAILS failures (a deliberate retry), but not
        when there is no chip AirKeys can restart (or it may not: a sandbox)."""
        return (self.chip_job is None and self.chip_stuck() and self.chip_asks()
                and not self.chip_no_uart and not self.confined)

    def chip_hint(self):
        """The main screen's line under the mode box while the chip is in
        trouble: what to do, or None (none, or the automatic restart is
        running or about to start)."""
        if self.chip_job is not None or not (self.chip_stuck() or self.chip_lost()):
            return None
        if self.chip_hopeless():
            return self.t("e_not_uart")
        return self.t("chip_hint") if self.chip_asks() else None

    def chip_seen(self, st):
        """A PC connected: the chip works, so earlier failures no longer
        count (the next freeze is restarted automatically again)."""
        if st.get("state") == "connected" and (self.chip_fails or self.chip_no_uart):
            self.chip_fails, self.chip_no_uart = 0, False

    def chip_tick(self):
        """Pick up the automatic restart's result, or start one when the
        chip is stuck and nothing rules it out or is in the way. An update
        check does not stand in the way (it only reads the catalog, and on a
        network that drops traffic it can take a minute); an install does."""
        job = self.chip_job
        if job is not None:
            if job.done:
                self.chip_job = None
                self.chip_auto_done(job.result)
            return
        if (self.chip_stuck() and not self.chip_asks() and self.screen in CHIP_AUTO_SCREENS
                and (self.upd_task is None or self.upd_task_kind == "check")):
            self.chip_auto_start()

    def chip_auto_start(self):
        """Restart the chip in the background: "sudo -n", so it never waits
        for a password. Counted (and saved) before it starts, so closing
        AirKeys meanwhile does not renew the hour's restarts."""
        now = self.wall_clock()
        self.chip_restarts = recent_restarts(self.chip_restarts, now) + [now]
        save_chip_restarts(self.chip_file, self.chip_restarts)
        self.chip_job_start = (now, self.clock())
        # (An attempt: with a sudo that wants a password nothing is restarted,
        # but it still counts, which keeps such silent tries to CHIP_AUTO_MAX
        # an hour across app restarts.)
        # (With the coexistence state: the freezes it should prevent show here.)
        log("bluetooth chip: not responding; trying to restart it automatically at %s "
            "(attempt %d of %d this hour); WiFi/BT coexistence: %s"
            % (wall_stamp(now), len(self.chip_restarts), CHIP_AUTO_MAX, self.coex_describe()))
        helper = self.bt_helper
        self.chip_job = self.chip_spawn(lambda: helper(btsetup.RESET, None))
        self.dirty = True

    def chip_auto_done(self, result):
        """The automatic restart's result. Anything but "ok" leaves it to the
        user (see chip_asks); nothing is shown but the status line's offer."""
        result = result if isinstance(result, str) else "error"
        started, since = self.chip_job_start
        log("bluetooth chip: automatic restart started at %s: %s (%.0f s)"
            % (wall_stamp(started), result, self.clock() - since))
        if result == "ok":
            self.chip_restarted()
            self.say(self.t("chip_done"), 5)
        elif result in ("password", "badpass"):
            # "sudo -n" never asks: this user's sudo wants a password, so
            # from now on Enter does it (with the password screen).
            self.chip_need_pw = True
        elif result == "not_uart":
            self.chip_no_uart = True
        else:
            self.chip_fails += 1
        self.dirty = True

    def chip_restarted(self):
        """The helper restarted the chip: airkeysd sets the new adapter up
        and pages the last PC by itself. No red error while that happens."""
        self.chip_fails, self.chip_no_uart = 0, False
        self.bt_settle_until = self.clock() + BT_SETTLE
        self.refresh_coex()             # (its menu row, should the WiFi side have changed)

    def restart_chip(self, back="main"):
        """Enter on "Enter: restart the chip", or the menu's "Restart
        Bluetooth chip": the working screen, then the helper (sudo asks for
        the password only if it needs one)."""
        self.open_setup(btsetup.RESET, back=back)
        self.run_setup()

    def chip_done(self, result):
        """The helper's answer when the user asked. ok: back where the user
        was, "Bluetooth chip restarted". not_uart, or a failure: the error
        screen, which says to restart the CardputerZero (see render_chip)."""
        if result == "ok":
            self.chip_restarted()
            self.screen = self.setup_back
            self.say(self.t("chip_done"))
        elif result in ("password", "badpass"):
            self.setup_step = "password"
            self.setup_msg = "e_badpass" if result == "badpass" else ""
        else:
            log("bluetooth chip restart:", result)
            if result == "not_uart":
                self.chip_no_uart = True
            else:
                self.chip_fails += 1
            self.setup_step = "error"
            self.setup_msg = CHIP_ERRORS.get(result, "e_" + result)     # (the chip's own words)

    # ---------------------------------------------------- voice dictation
    # Off until the user picks a language (the "voice" setting). Then
    # Ctrl+Alt+V dictates on the main screen (mode "voice"): the worker
    # process loads the model (the first time, and again after it unloaded
    # itself 5 minutes after the last dictation), opens the microphone, and
    # each phrase it finalizes is formatted (dictation.Formatter) and typed
    # on the PC by airkeysd (T messages, see voice.Typer). Other keys keep
    # going to the PC as keyboard keys, held in order while a phrase is on
    # its way (airkeysd stops typing at any other key report).
    #
    # Before a model loads, the memory guard (voice.verdict) and the "Pause
    # desktop" setting decide whether the HDMI desktop is paused (Always:
    # whenever possible, announced; Ask: the ask screen when memory is short;
    # Never: no), and whether there is enough memory at all. The first time a
    # pause would start, the user chooses on a screen of its own whether the
    # other apps' services pause with the desktop (voice_pause; with Ask, the
    # ask screen itself offers that choice). Each guard verdict is logged
    # with its numbers (voice_guard_log). Once started, the pause lasts until AirKeys
    # closes (or crashes, or re-executes after an update: the helper's pipe
    # is close-on-exec), not as long as the model: nobody needs the desktop
    # while AirKeys is open, and each restart of LightDM costs seconds of CPU
    # and memory churn. Only an HDMI display plugged in, or "Pause desktop"
    # set to Never, brings it back earlier (see voice_desk_tick and
    # voice_menu_cycle). "Also pause other apps" (on by default, chosen
    # before the first pause) adds the other packages' services the helper
    # knows (desktop.EXTRA_UNITS) to that pause.
    #
    # Every model is one engine's for one language: the "Voice engine"
    # setting picks the engine, the dictation language the model. Each has
    # its own download, menu row and delete screen; only one is ever loaded.
    def voice_lang(self):
        """The dictation language, or None while dictation is off."""
        lang = self.settings.get("voice")
        return lang if lang in voicemodels.LANGS else None

    def voice_engine(self):
        """The speech engine dictation uses (the "voice_engine" setting)."""
        engine = self.settings.get("voice_engine")
        return engine if engine in voicemodels.ENGINES else VOICE_ENGINE

    def voice_value(self):
        lang = self.voice_lang()
        return self.t("v_lang_" + lang) if lang else self.t("off")

    def voice_have(self, lang, engine=None):
        """Is this model installed (as read when the menus last opened)?
        engine: the chosen one by default."""
        key = (engine or self.voice_engine(), lang)
        if key not in self.vhave:
            self.vhave[key] = self.models.installed(lang, engine=key[0])
        return self.vhave[key]

    def voice_no_model(self):
        """Dictation is on, but the chosen language has no model (of the
        chosen engine) yet."""
        lang = self.voice_lang()
        return lang is not None and not self.voice_have(lang)

    def voice_refresh_models(self):
        self.vhave = {(engine, lang): self.models.installed(lang, engine=engine)
                      for engine in voicemodels.ENGINES for lang in voicemodels.LANGS}

    def voice_model(self, lang, engine=None):
        """The catalog entry of a model (its need_mb, zip_mb, disk_mb...)."""
        return voicemodels.model(lang, engine=engine or self.voice_engine())

    def voice_mic(self):
        return bool(self.worker is not None and self.worker.mic)

    def voice_busy(self):
        """Is anything of voice dictation running (for the loop's pace)?"""
        # (A pause that holds needs no fast loop: it now lasts as long as
        # AirKeys, and its HDMI check runs once a second, desktop.HDMI_POLL.)
        return (self.worker is not None or self.mode == "voice"
                or self.desk.state in ("starting", "ending") or self.vdl is not None)

    def mic_badge(self):
        """The header's microphone: None (dictation off), grey (no model in
        memory), blue (loaded) or red (the microphone is open)."""
        if not self.voice_lang() and self.worker is None:
            return None
        if self.voice_mic():
            return RED
        return BLUE if self.worker is not None else FAINT

    def draw_mic(self, d, x, colour):
        d.rounded_rectangle((x + 3, 7, x + 9, 16), radius=3, fill=colour)
        d.arc((x + 1, 9, x + 11, 19), 0, 180, fill=colour, width=1)
        d.line((x + 6, 19, x + 6, 22), fill=colour)

    def model_name(self, lang):
        return self.t("v_model_" + lang)

    def model_title(self, lang, engine):
        """A model by language and engine, e.g. "español (Preciso)"."""
        return "%s (%s)" % (self.model_name(lang), self.t("v_eng_" + engine))

    def cycle_voice(self, step):
        """The dictation language (the voice page's "Dictation" row): from
        Off, → goes to the screen's language first, ← to the other one."""
        s = self.settings
        old = s["voice"]
        order = ["off", s["lang"], "en" if s["lang"] == "es" else "es"]
        s["voice"] = order[(order.index(old) + step) % len(order)] if old in order else "off"
        save_settings(s)
        self.voice_changed(old)

    def voice_changed(self, old):
        """The dictation language changed: only one model is ever loaded, so
        a worker of another language (or any, when Off) goes."""
        new = self.voice_lang()
        if old == self.settings["voice"]:
            return
        if self.worker is not None and self.worker.lang != new:
            self.voice_unload()
        if new is None:
            self.say(self.t("v_off"))
        elif self.voice_have(new):
            self.say(self.t("v_on"))
        self.dirty = True

    def voice_engine_changed(self, old):
        """The speech engine changed: a loaded model of the other engine goes
        (its memory first); the next dictation loads the new engine's."""
        engine = self.voice_engine()
        if old == engine:
            return
        if self.worker is not None and self.worker.engine != engine:
            self.voice_unload()
        self.dirty = True

    def voice_unload(self):
        """Quit the worker (voice off, another language, an update). A
        desktop pause stays: it lasts until AirKeys closes."""
        if self.worker is not None:
            self.worker.quit()

    def voice_row_enter(self):
        """Enter (or →) on the main menu's "Voice dictation": its page, always
        on "Dictation" (every page opens on the same row), or the model's
        download when the chosen language has none yet."""
        self.voice_refresh_models()
        if self.voice_no_model():
            # Esc there (or after a download that failed) leads to the
            # submenu, on the engine row: the other engine, whose model may
            # be installed, is chosen there. After a download (done or
            # cancelled) it is back to this row, as before (voice_back).
            self.open_voice_screen("voice_intro", "menu")
            self.vesc_engine = True
        else:
            self.open_voice_menu("lang")

    # -- the voice submenu (the main menu's "Voice dictation" page)
    def open_voice_menu(self, select=None):
        """The voice page, on a row (by default the one last selected: back
        from one of its own screens, the user is where they left)."""
        self.voice_refresh_models()
        self.screen = "voice_menu"
        self.esc_down_at = None         # only an Esc pressed on this page counts (menu_esc)
        if select:
            self.vmenu_key = select
        self.dirty = True

    def voice_menu_items(self):
        """[(key, label, value)] of the voice submenu's rows. The model rows
        ("model_<engine>_<lang>") are the chosen engine's, plus any other
        engine's model that is installed (to delete it)."""
        s = self.settings
        rows = []
        if self.voice_no_model():
            # Its download, in the place of "Dictate now", which cannot work yet.
            rows.append(("download", self.t("v_m_download"),
                         self.t("v_mb", self.voice_model(self.voice_lang())["zip_mb"])))
        elif self.voice_lang():
            rows.append(("dictate", self.t("v_m_dictate"), "Ctrl+Alt+V"))
        rows += [("lang", self.t("v_m_lang"), self.voice_value()),
                 ("engine", self.t("v_m_engine"), self.t("v_eng_" + self.voice_engine())),
                 ("cmds", self.t("v_m_cmds"), self.t("on" if s["voice_cmds"] == "on" else "off"))]
        if not self.confined:           # (a sandbox: nothing can be paused from here)
            rows += [("mem", self.t("v_m_desk"), self.t("v_mem_" + s["voice_mem"])),
                     ("extra", self.t("v_m_extra"),
                      self.t("on" if s["voice_extra"] == "on" else "off"))]
        for engine, lang in self.voice_model_rows():
            have = self.voice_have(lang, engine)
            value = self.t("v_mb", self.voice_model(lang, engine)["disk_mb"]) if have else "—"
            label = "%s (%s)" % (self.t("v_m_model_" + lang), self.t("v_eng_" + engine))
            rows.append(("model_%s_%s" % (engine, lang), label, value))
        rows.append(("help", self.t("v_m_help"), ""))
        return rows

    def voice_model_rows(self):
        """[(engine, lang)] of the submenu's model rows, in catalog order."""
        chosen = self.voice_engine()
        return [(engine, lang) for engine in voicemodels.ENGINES for lang in voicemodels.LANGS
                if engine == chosen or self.voice_have(lang, engine)]

    @staticmethod
    def voice_model_key(key):
        """(engine, lang) of a model row's key, or None for another row."""
        parts = key.split("_")
        if (len(parts) == 3 and parts[0] == "model" and parts[1] in voicemodels.ENGINES
                and parts[2] in voicemodels.LANGS):
            return parts[1], parts[2]
        return None

    def vmenu_index(self, items=None):
        """The selected row's index (kept by key, like the menu's)."""
        keys = [item[0] for item in (items or self.voice_menu_items())]
        if self.vmenu_key not in keys:
            self.vmenu_key = "lang"
        return keys.index(self.vmenu_key)

    def voice_menu_footer(self, d, key):
        s = self.settings
        if key == "dictate":
            return self.t("v_f_dictate"), MUTED
        if key in ("download", "lang", "engine") and self.voice_no_model():
            # What Enter does there now (voice_menu_key); on the engine's row
            # its trade-off too, in short.
            text = "v_f_get_" + self.voice_engine() if key == "engine" else "v_f_get"
            return self.t(text, self.voice_model(self.voice_lang())["zip_mb"]), YELLOW
        if key == "lang":
            return self.t("v_f_lang"), MUTED
        if key == "cmds":
            lang = self.voice_lang() or s["lang"]
            return self.t("v_f_cmds", *VOICE_CMD_EXAMPLES[lang]), MUTED
        if key == "engine":
            # The trade-off, in plain words.
            return self.t("v_f_engine_" + self.voice_engine()), MUTED
        if key == "mem":
            if self.desk.state == "paused":
                return self.t("v_f_desk_now"), YELLOW
            return self.t("v_f_desk_" + s["voice_mem"]), MUTED
        if key == "extra":
            # Other packages' services, not named (the README lists them),
            # until AirKeys closes; only ever with the desktop's pause.
            if s["voice_mem"] == "never":
                return self.t("v_f_extra_never"), MUTED
            return self.t("v_f_extra"), MUTED
        which = self.voice_model_key(key)
        if which is not None:
            engine, lang = which
            model = self.voice_model(lang, engine)
            if self.vdl is not None and (self.vdl.engine, self.vdl.lang) == which:
                return self.t("v_f_model_dl"), MUTED
            if self.voice_have(lang, engine):
                return self.t("v_f_model_del", model["disk_mb"]), MUTED
            return self.t("v_f_model_get", model["zip_mb"]), MUTED
        return self.t("menu_hint_root"), FAINT     # ("How to dictate": ←→ change nothing there)

    def voice_menu_key(self, code):
        items = self.voice_menu_items()
        index = self.vmenu_index(items)
        key = items[index][0]
        if code in (KEY_ESC, KEY_BACKSPACE):
            self.open_menu("voice")
        elif code in (KEY_UP, KEY_DOWN):
            step = -1 if code == KEY_UP else 1
            self.vmenu_key = items[(index + step) % len(items)][0]
        elif code in (KEY_LEFT, KEY_RIGHT):
            if key in VOICE_CYCLABLE:
                self.voice_menu_cycle(key, -1 if code == KEY_LEFT else 1)
        elif code in (KEY_ENTER, KEY_SPACE):
            if key == "dictate":
                self.screen = "main"
                self.voice_start(self.clock())
            elif key in ("download", "lang", "engine") and self.voice_no_model():
                # The language or engine just chosen has no model: that is the
                # next step, not another value (←→ still change it).
                self.open_voice_screen("voice_intro", "voice_menu")
            elif key in VOICE_CYCLABLE:
                self.voice_menu_cycle(key, 1)
            elif self.voice_model_key(key) is not None:
                engine, lang = self.voice_model_key(key)
                if self.voice_have(lang, engine):
                    self.open_voice_screen("voice_del", "voice_menu", lang, engine)
                else:
                    self.open_voice_screen("voice_intro", "voice_menu", lang, engine)
            elif key == "help":
                self.open_voice_screen("voice_help", "voice_menu")

    def voice_menu_cycle(self, key, step):
        if key == "lang":
            self.cycle_voice(step)
            return
        setting = VOICE_ROW_SETTING[key]
        old = self.settings.get(setting)
        self.cycle(setting, step)
        if key == "engine":
            self.voice_engine_changed(old)
        elif key == "mem" and self.settings["voice_mem"] == "never":
            # "Never": a pause running (or starting) ends now and the
            # desktop comes back. A model loaded under it goes if it would
            # not have loaded next to the desktop (voice_recheck): once its
            # dictation, if any, has typed what it heard.
            # (Another "Also pause other apps" only applies to the next
            # pause: a running one is never redone.)
            if self.desk.active:
                self.voice_recheck(back=0.0)    # (still paused: nothing taken back yet)
            self.desk.end()

    # -- the other voice screens
    def open_voice_screen(self, screen, back="main", lang=None, engine=None):
        """One of VOICE_SCREENS, coming from `back` ("main", "menu" or
        "voice_menu"), about the model of lang and engine (the dictation's
        by default). A dictation that has not started yet is left."""
        if self.mode == "voice":
            self.voice_exit()
        if not self.typer.busy:
            self.release_to_pc()        # (a K message would stop typing in flight)
        self.screen, self.vback = screen, back
        self.vesc_engine = False
        self.vlang = lang or self.voice_lang() or self.settings["lang"]
        self.vengine = engine or self.voice_engine()
        self.vscreen_since = self.clock()
        self.dirty = True

    def voice_back(self):
        if self.vback == "voice_menu":
            self.open_voice_menu()
        elif self.vback == "menu":
            self.open_menu("voice")
        else:
            self.screen = "main"
        self.dirty = True

    def voice_esc(self):
        """Esc on the intro, or on a download that failed: back, or (when
        vesc_engine) to the submenu's engine row, where the other engine
        is chosen."""
        if self.vesc_engine:
            self.open_voice_menu("engine")
        else:
            self.voice_back()

    def voice_screen_ready(self):
        """Has the screen been up long enough for Enter (VOICE_SCREEN_PAUSE)?"""
        return self.clock() - self.vscreen_since >= VOICE_SCREEN_PAUSE - CLOCK_SLACK

    def voice_screen_key(self, code):
        screen = self.screen
        back = code in (KEY_ESC, KEY_BACKSPACE)
        enter = code in (KEY_ENTER, KEY_SPACE)
        if screen == "voice_menu":
            self.voice_menu_key(code)
        elif screen == "voice_intro":
            if back:
                self.voice_esc()
            elif enter and self.voice_screen_ready():
                self.voice_download(self.vlang, self.vengine)
        elif screen == "voice_dl":
            if self.vdl_err is None:
                if back:
                    self.voice_dl_cancel()
            elif enter:
                self.voice_download(self.vlang, self.vengine)
            elif back:
                self.voice_esc()
        elif screen == "voice_help":
            if back or enter:
                self.hint_done("voice_help")
                self.voice_back()
                if self.vhelp_toast:
                    self.vhelp_toast = False
                    self.say(self.t("v_model_ok"), 5)
        elif screen == "voice_ask":
            # Before the first pause it is also the pause choice: Enter with
            # the other apps, D the desktop alone (no second screen after it).
            choose = PAUSE_CHOICE not in self.hints_shown
            if (enter or (choose and code == KEY_D)) and self.voice_screen_ready():
                if choose:
                    self.voice_choose_extra("on" if enter else "off")
                self.vask_answer = "pause"
                self.screen = "main"
                self.voice_start(self.clock())
            elif back:
                self.screen = "main"
                if self.vlevel == "tight":      # it works without the pause, slowly
                    self.vask_answer = "skip"
                    self.voice_start(self.clock())
        elif screen == "voice_nomem":
            if back or enter:
                self.screen = "main"
        elif screen == "voice_choice":
            if back:
                self.screen = "main"            # nothing chosen: asked again next time
            elif (enter or code == KEY_D) and self.voice_screen_ready():
                self.voice_choose_extra("on" if enter else "off")
                self.screen = "main"
                self.voice_start(self.clock())
        elif screen == "voice_del":
            if back:
                self.voice_back()
            elif enter and self.voice_screen_ready():
                self.voice_delete(self.vlang, self.vengine)

    # -- models: download and delete
    def voice_download(self, lang, engine=None):
        """Enter on the intro (or retry): download and install the model of
        lang and engine (the chosen one by default) in the background; the
        screen follows it (voice_dl_tick)."""
        engine = engine or self.voice_engine()
        self.vdl = self.models.start_install(lang, engine=engine)
        self.vjobs = [job for job in self.vjobs if not job.done()] + [self.vdl]
        self.vlang, self.vengine, self.vdl_err = lang, engine, None
        self.screen = "voice_dl"
        self.dirty = True

    def voice_dl_cancel(self):
        """Esc while downloading: the job removes what it wrote (on a stalled
        link, still opening the connection, it may take a minute or more to
        notice; a new download waits for it)."""
        if self.vdl is not None:
            self.vdl.cancel()
            self.vdl = None
        self.voice_back()
        self.say(self.t("v_dl_cancelled"))

    def voice_dl_tick(self, now):
        job = self.vdl
        if job is None:
            return
        if self.screen == "voice_dl":
            self.note_activity(now)     # keep the progress lit, as the update does
            if now - self.last_frame >= WORKING_FRAME:
                self.dirty = True
        if not job.done():
            return
        self.vdl = None
        result = job.state()["result"]
        self.voice_refresh_models()
        if self.screen != "voice_dl" or (job.engine, job.lang) != (self.vengine, self.vlang):
            return
        if result == "ok":
            if (job.engine, job.lang) == (self.voice_engine(), self.voice_lang()):
                self.vmenu_key = "dictate"      # (back on the voice page: what it was for)
            if "voice_help" not in self.hints_shown:
                self.vhelp_toast = True
                self.screen = "voice_help"      # once: how to dictate (same way back)
            else:
                self.voice_back()
                self.say(self.t("v_model_ok"), 5)
        elif result == "cancelled":
            self.voice_back()
        else:
            self.vdl_err = result
        self.dirty = True

    def voice_delete(self, lang, engine):
        """Enter on "Delete the model": the worker goes first if it has it."""
        if self.worker is not None and (self.worker.engine, self.worker.lang) == (engine, lang):
            self.worker.kill()
        try:
            self.models.delete(lang, engine=engine)
        except (OSError, voicemodels.InstallError) as e:
            log("voice model delete:", type(e).__name__)
            self.say(self.t("e_v_error"))
        else:
            self.say(self.t("v_deleted", self.model_title(lang, engine)))
        self.voice_refresh_models()
        if self.vback == "voice_menu" and self.vmenu_key not in [
                k for k, _, _ in self.voice_menu_items()]:
            # (Another engine's row goes with its model: the chosen one's
            # row for that language takes its place.)
            self.vmenu_key = "model_%s_%s" % (self.voice_engine(), lang)
        self.voice_back()

    # -- starting a dictation
    def voice_hotkey(self, now):
        """Ctrl+Alt+V with dictation on: start; finish the one running; or
        leave one that has not started listening yet (a desktop pause
        already started goes on: it lasts until AirKeys closes). V's release
        and auto-repeat are ours too, and never act (voice_v_up)."""
        self.vkey, self.vup_at = True, None
        if self.mode != "voice":
            self.voice_start(now)
        elif self.vstate == "active":
            self.voice_stop()
        elif self.vstate in ("pausing", "waitpc", "paused_pc"):
            self.voice_leave_now()

    def voice_v_up(self, now):
        """V of Ctrl+Alt+V released: never sent to the PC, and never a
        second toggle, however long it was held. Only remembered, so that V
        reading down again within VOICE_BOUNCE s counts as the same press."""
        self.vkey = False
        self.vup_at = now

    def voice_start(self, now):
        """Ctrl+Alt+V (or "Dictate now"): what stands in the way, in order,
        else the dictation."""
        lang = self.voice_lang()
        if lang is None:
            return
        self.vdesk_wait = None
        # A new dictation: never the resume of one that ended (the PC never
        # came back, or the wait was left).
        self.vresume = self.vwait_resume = False
        problem = self.bt_problem()
        if problem:
            self.say(problem, 5)        # (it would wait for the PC in vain)
            return
        if not self.pc_known():
            self.say(self.t("no_pc"))
            return
        features = self.status.get("features")
        if self.vversion_bad or not (isinstance(features, list)
                                     and ipc.FEATURE_TYPE in features):
            # An airkeysd (or a worker) from another version: the Store app
            # updated AirKeys while it was open. Restarting it brings both.
            self.say(self.t("e_v_restart"), 5)
            return
        engine = self.voice_engine()
        have = self.vhave[(engine, lang)] = self.models.installed(lang, engine=engine)
        if not have:                    # (read fresh before loading it)
            # (Esc there is back to the PC, as its hint says: a key meant
            # for the PC must never land on a settings row.)
            self.open_voice_screen("voice_intro", "main", lang, engine)
            return
        if self.let_go():
            self.hide_toast()           # nobody is called: the main screen says what Enter does
            return
        if self.status.get("state") != "connected":
            # Page the PC; the microphone opens only once it is connected.
            self.command("connect")
            self.voice_enter("waitpc")
            self.vwait_since, self.vwait_until = now, now + VOICE_WAIT_PC
            return
        self.voice_go(now)

    def voice_go(self, now, resume=False):
        """The PC is connected: listen with the loaded worker, or load one
        (the memory guard and the desktop pause first). resume: the same
        dictation going on after the PC came back (voice_retype), never a
        new start: no pause starts then."""
        worker = self.worker
        if worker is not None and (worker.quitting or self.vunload or self.vhdmi_due
                                   or (worker.engine, worker.lang)
                                   != (self.voice_engine(), self.voice_lang())
                                   or getattr(worker, "tuning", voice.TUNING_DEFAULT)
                                   != self.voice_tuning(worker.engine)):
            # On its way out (or due to go: voice_finish_unload, HDMI), or another
            # model's (the settings changed), or other trial settings (the
            # trial file changed): never two models at once.
            self.vunload = False
            worker.kill()
            worker = self.worker = None
        if self.vhdmi_due:
            # (HDMI plugged in, and a dictation asked for before the last
            # one's worker had answered: the desktop comes back first.)
            self.voice_hdmi_end()
        if (worker is not None and not resume and not self.typer.busy and not self.vqueue
                and self.voice_repause_due()):
            # (Checked in this order: with text still on its way, this
            # dictation listens at once and the next one pauses.)
            self.voice_pause()          # then voice_desk_tick listens with this worker
            return
        if worker is not None:
            self.voice_enter("active")
            if worker.listen():
                self.voice_session(now)
            else:
                self.voice_exit(self.t("e_v_engine"))
            return
        plan = self.voice_plan(resume)
        if plan == "wait":
            # Our last pause is still ending: deciding now would load the
            # model without a pause, with the desktop and the other apps
            # coming back under it, or refuse for memory they are taking.
            # (A resume stays one: it is decided again as one.)
            if self.vdesk_wait is None:
                self.vdesk_wait = now + DESK_BACK_WAIT
            self.vdesk_next = now + DESK_BACK_POLL
            self.vwait_resume = resume
            self.voice_enter("pausing")
            return
        self.vdesk_wait = None
        self.vwait_resume = False
        if plan == "spawn":
            self.voice_spawn(now)
        elif plan == "join":
            # voice_desk_tick loads it once paused and settled (a pause
            # that has just paused keeps its settle time).
            self.voice_enter("pausing")
            if self.desk.state != "paused":
                self.vdesk_settle = None
        elif plan == "pause":
            self.voice_pause()
        elif plan == "ask":
            self.open_voice_screen("voice_ask")
        else:
            self.open_voice_screen("voice_nomem")

    def voice_plan(self, resume=False):
        """Before loading a model: "spawn", "pause" (first), "ask", "nomem",
        "join" (our pause is still starting, or has paused less than
        DESK_SETTLE s ago: the model loads once it has settled) or "wait"
        (our last pause or attempt, or the last AirKeys' pause, is still
        ending: voice_desk_tick asks again). While our pause holds, the memory is
        read as it is and the pause is never started again. resume (see
        voice_go): no pause is started, nor asked for, while what the PC
        missed is typed again. Sets vtight for the info line when it loads
        without the pause, and valt for the nomem screen."""
        now = self.clock()
        if self.desk.state == "starting" or (self.desk.state == "paused"
                                             and self.vdesk_settle is not None
                                             and now < self.vdesk_settle):
            # (A dictation left while the desktop was pausing: the pause went
            # on. Loading now would read the memory, and load, while LightDM
            # is still stopping, or before what it gave back shows.)
            return "join"
        may_wait = self.vdesk_wait is None or now < self.vdesk_wait
        if may_wait and self.desk.state == "ending":
            return "wait"
        need = self.voice_model(self.voice_lang())["need_mb"]
        mem = self.settings["voice_mem"]
        view = "missing" if self.desk.active else self.desk_view()
        if (may_wait and view in ("paused", "inactive") and self.vdesk_back_at is not None
                and now - self.vdesk_back_at < DESK_BACK_WAIT
                and not (self.vdesk_back_start and mem == "never")):
            return "wait"               # (LightDM still starting after our pause)
        self.vsnap = snap = self.guard()
        possible = view == "available" and not self.vno_repause and not resume
        level, helps = voice.verdict(snap, need, possible)
        self.voice_guard_log(snap, need, level, helps if possible else None, view)
        self.vlevel = level
        self.vtight = None
        if possible and mem == "auto" and (level != "refuse" or helps):
            return "pause"              # Always: also when memory is fine, for speed
        if possible and helps and mem == "ask":
            if self.vask_answer == "pause":
                return "pause"
            if not (level == "tight" and self.vask_answer == "skip"):
                return "ask"
        if level == "refuse":
            # (Advice to turn the pause on only where pausing would help.
            # With our pause holding, it is "not enough even paused".)
            self.vnomem = ("never" if mem == "never" and view == "available" and helps
                           else view if view in ("hdmi", "remote")
                           else "paused" if view == "available" or self.desk.state == "paused"
                           else "g")
            self.valt = self.voice_alt_engine(snap, possible)
            log("voice: not loaded, short of memory (%s)" % self.vnomem)
            return "nomem"
        if level == "tight":
            self.vtight = view if view in ("hdmi", "remote") else "tight"
        if (view in ("paused", "inactive") and not self.desk.active
                and (mem == "auto" or (mem == "ask" and self.vask_answer == "pause"))):
            # Loaded without the pause only because the desktop was not back
            # yet when the wait ended (LightDM slow to start): the next
            # dictation pauses it, with this model loaded (voice_repause_due).
            self.vrepause = True
        return "spawn"

    def voice_repause_due(self):
        """With the model still loaded: should this dictation pause the
        desktop again first? Only once after our pause ended without AirKeys
        ("ended": no sign of life, "resume"), or after the model loaded
        without it because the desktop was not back yet (voice_plan), so that
        a long session is not left without it; and only where the setting
        paused it before
        (Always, or Ask answered "pause" in this run) and the desktop can be
        paused now (no HDMI display, no VNC/RDP viewer). The memory is not
        read: the model is loaded already. While LightDM is still starting
        again (DESK_BACK_WAIT from vdesk_back_at) this dictation listens
        without it, and a later one pauses."""
        if not self.vrepause:
            return False
        mem = self.settings["voice_mem"]
        if (not (mem == "auto" or (mem == "ask" and self.vask_answer == "pause"))
                or self.desk.state != "off" or self.vno_repause):
            self.vrepause = False
            return False
        view = self.desk_view()
        if (view in ("paused", "inactive") and self.vdesk_back_at is not None
                and self.clock() - self.vdesk_back_at < DESK_BACK_WAIT):
            return False                # (kept: neither back nor pausable yet)
        self.vrepause = False           # (one try once it is back: the desktop's state read once)
        return view == "available"

    def voice_guard_log(self, snap, need, level, helps, view):
        """The memory guard's verdict with its numbers (only numbers and
        fixed words), so that a refusal or a slow start can be explained
        from the journal: MemAvailable, free zram, swap on the SD card and
        memory pressure as read, the model's need, the level, and whether
        pausing the desktop would help (None: no pause possible)."""
        if snap is None:
            log("voice: memory guard: nothing to read, need %d MB: %s" % (need, level))
            return
        psi = snap.get("psi_full")
        log("voice: memory guard: %d MB available, zram %d MB free%s, disk swap %d MB, "
            "pressure %s, need %d MB (%s): %s%s"
            % (snap["avail"], snap["zram_free"], "" if snap["has_zram"] else " (none)",
               snap["disk_used"], "-" if psi is None else "%.1f" % psi, need, view, level,
               "" if helps is None else ", pausing helps" if helps else ", pausing does not help"))

    def voice_alt_engine(self, snap, possible=False):
        """The other engine, when its model for this language would load
        where the chosen one's is refused (the nomem screen names it), else
        None. From the catalog's needs: whichever engine is the lighter."""
        lang, chosen = self.voice_lang(), self.voice_engine()
        for engine in voicemodels.ENGINES:
            if engine != chosen and voice.verdict(
                    snap, self.voice_model(lang, engine)["need_mb"], possible)[0] != "refuse":
                return engine
        return None

    def voice_enter(self, state):
        """Into dictation mode (on the main screen), or to another state of it."""
        if self.mode != "voice":
            self.release_to_pc()        # held Ctrl+Alt must not turn letters into shortcuts
            self.voice_prev = self.mode
            self.mode = "voice"
            self.vuntyped, self.vcut = [], False
        self.vstate = state
        self.vpartial = ""
        self.vflush = self.vstop_sent = False
        self.verror = self.vnote = None
        self.vlost = False
        self.dirty = True

    def voice_tuning(self, engine, say=False):
        """The trial settings for a worker of this engine: the trial file's
        (voice.read_tuning), or the defaults; Vosk ignores Moonshine's.
        say: log what the file gave and what it ignored, when there is one
        (as a worker starts)."""
        tuning, notes = voice.read_tuning(self.voice_tuning_file, engine)
        if say and notes:
            log("voice: trial settings voice-tuning.json: %s" % "; ".join(notes))
        return tuning

    def voice_spawn(self, now):
        lang, engine = self.voice_lang(), self.voice_engine()
        self.voice_enter("active")
        try:
            # (The command line is fixed: the engine, its own library and
            # the installed model's folder, see voice.worker_argv. Trial
            # flags only when the trial file asks for them.)
            tuning = self.voice_tuning(engine, say=True)
            more = {"tuning": tuning} if tuning != voice.TUNING_DEFAULT else {}
            self.worker = self.worker_spawn(lang, self.models.path(lang, engine=engine), True,
                                            engine=engine, **more)
        except (OSError, ValueError) as e:
            log("voice: the worker did not start:", type(e).__name__)
            self.worker = None
            self.voice_exit(self.t("e_v_engine"))
            return
        self.vguard_start = self.vsnap
        self.vwatch_at = now + VOICE_WATCH
        self.voice_session(now)

    def voice_session(self, now):
        """A dictation starts (the worker was told to listen)."""
        lang = self.voice_lang()
        # (Listening again after the PC came back: what was just typed counts.)
        ctx = self.vfmt.ctx if self.vfmt is not None else self.voice_ctx
        self.vfmt = dictation.Formatter(lang, commands=self.settings["voice_cmds"] == "on",
                                        ctx=ctx)
        self.vsession_at = self.vheard_at = now
        self.vhost = self.status.get("host")
        self.vlast = ""
        self.dirty = True

    # -- the desktop pause
    def voice_pause(self, secret=None):
        """Pause the HDMI desktop (and, with "Also pause other apps", the
        other apps' services: "pause extra alive"), then load the model, or listen
        with the one loaded (voice_desk_tick). The pause then lasts until
        AirKeys closes. Before the first one, the pause choice (its own
        screen, voice_choice): only where a pause would really start now,
        so never with Never, an HDMI display or a remote viewer."""
        if secret is None and PAUSE_CHOICE not in self.hints_shown:
            if self.worker is not None:
                # (voice_repause_due let this one go: the dictation after
                # the choice pauses again for the model loaded.)
                self.vrepause = True
            self.open_voice_screen("voice_choice")
            return
        if not self.desk.start(secret, extra=self.settings["voice_extra"] == "on"):
            self.voice_pause_failed(self.desk.result)
            return
        self.vrepause = False
        self.voice_enter("pausing")
        self.vdesk_settle = self.vdesk_base = None

    def voice_choose_extra(self, value):
        """The pause choice: "on" (the desktop and the other apps'
        services) or "off" (the desktop alone), kept as "Also pause other
        apps" and never asked again (the menu row changes it)."""
        self.settings["voice_extra"] = value
        save_settings(self.settings)
        self.hint_done(PAUSE_CHOICE)
        log("voice: pause choice: %s" % ("desktop and other apps" if value == "on"
                                         else "desktop only"))

    def voice_pause_failed(self, result):
        if result == "password" or (result == "badpass" and self.vbadpass < 2):
            # sudo wants the password (sudo -n said so first).
            if result == "badpass":
                self.vbadpass += 1
            self.open_voice_screen("voice_pw")
            self.vpw_msg = "e_badpass" if result == "badpass" else ""
            self.password = ""
            return
        self.vbadpass = 0
        if result == "cancelled":
            return
        log("voice: the desktop was not paused:", result)
        if self.mode == "voice":
            self.voice_exit()
        self.say(self.t("e_v_desk"))
        if result in ("timeout", "error"):
            # LightDM may still be stopping, with its restart queued: no
            # model loads now. Where it works without the pause, the next
            # Ctrl+Alt+V loads it without one (after waiting for the
            # desktop, see vdesk_back_at), or listens with the one loaded.
            self.vno_repause = self.worker is not None or self.vlevel != "refuse"
            return
        if self.status.get("state") != "connected":
            return
        if self.worker is not None:
            self.voice_go(self.clock())     # (paused again for a loaded model: listen without)
            return
        if self.vlevel == "refuse":
            return
        # It works without the pause (slowly when memory is short).
        if self.vlevel == "tight":
            self.vtight = "hdmi" if result == "hdmi" else "tight"
        self.voice_spawn(self.clock())

    def voice_desk_tick(self, now):
        """The desktop pause's events, and what they start. The pause is
        never ended here because the model or a dictation went: only for an
        HDMI display (and by "Never" in the menu, or on exit)."""
        desk = self.desk
        if desk.state != "off":
            event = desk.poll(now)
            if event == "paused":
                self.vbadpass = 0
                # ("Other apps" only when the helper stopped any of them.)
                self.say(self.t("v_desk_paused_x" if desk.extra_paused else "v_desk_paused"))
                self.vdesk_settle = now + DESK_SETTLE
            elif event == "failed":
                if desk.result in ("cancelled", "timeout", "error"):
                    # It ended before "paused", maybe after the helper had
                    # stopped LightDM, which systemd then starts again: the
                    # next dictation waits for it as after a pause (voice_plan).
                    self.vdesk_back_at, self.vdesk_back_start = now, False
                if self.vstate == "pausing":
                    self.voice_pause_failed(desk.result)
                elif desk.result in ("timeout", "error"):
                    # An attempt the user left (Esc) that failed later: not
                    # tried again for this model, as in voice_pause_failed.
                    log("voice: the desktop was not paused:", desk.result)
                    self.vno_repause = self.worker is not None or self.vlevel != "refuse"
            elif event in ("resumed", "ended"):
                if not self.vhdmi:
                    self.add_notice("v_desk_back",
                                    "v_desk_back_x" if desk.extra_paused else "v_desk_back")
                self.vhdmi = False
                # Either way systemd is starting LightDM again: a dictation
                # asked for meanwhile waits for it (voice_plan,
                # voice_repause_due).
                self.vdesk_back_at, self.vdesk_back_start = now, False
                self.vdesk_settle = None
                self.vhdmi_due = False
                if event == "ended":
                    # Not by AirKeys (no sign of life from the main loop,
                    # "resume", removal): the model loaded stays only if it
                    # would have loaded next to the desktop (voice_recheck),
                    # and the next dictation pauses again where it can
                    # (voice_plan, or voice_repause_due with the model still
                    # loaded).
                    self.vrepause = True
                    self.voice_recheck()
                self.vdesk_base = None
                if self.vstate == "pausing" and self.vdesk_wait is None:
                    # It ended before it had settled: the dictation waiting
                    # for that is decided again (it waits for the desktop).
                    self.voice_go(now)
        if desk.state == "paused" and self.vdesk_settle is not None and now >= self.vdesk_settle:
            # Settled: the memory as it is with the desktop paused (also
            # when the dictation that paused it was left), the baseline for
            # what the desktop takes back when it returns (voice_recheck).
            self.vdesk_settle = None
            snap = self.guard()
            if snap is not None:
                worker = self.worker
                self.vdesk_base = snap["avail"] + (worker.rss if worker is not None else 0.0)
            if self.vstate == "pausing":
                if self.worker is not None:
                    self.voice_go(now)      # paused again for the model loaded: listen
                else:
                    self.voice_paused_load(now, snap)
        if desk.state == "paused" and not self.vhdmi_due and desk.hdmi_plugged(now):
            self.voice_hdmi()
        if self.vhdmi_due and (self.worker is None or not self.worker.session):
            self.voice_hdmi_end()
        if (self.vstate == "pausing" and self.vdesk_wait is not None
                and ((desk.state != "ending" and now >= self.vdesk_next) or now >= self.vdesk_wait)):
            # Waiting for our last pause to end: decide again (a resume as one).
            self.voice_go(now, self.vwait_resume)

    def voice_hdmi(self):
        """HDMI plugged in while paused: the worker goes first, then the
        desktop comes back (with the memory free). What was heard is kept,
        as for any stop that is not a memory emergency: a dictation
        listening finishes as with Ctrl+Alt+V (what it heard is typed, with
        the desktop still paused), then the pause ends (voice_hdmi_end);
        text already on its way is never cut; one whose PC went away keeps
        what the PC missed for Enter. At once, dropping what is being heard,
        when the model is still loading (finishing would load all of it
        first) or the dictation has not started listening."""
        worker = self.worker
        loaded = worker is not None and worker.loaded and not worker.quitting
        if self.mode == "voice" and loaded and self.vstate in ("active", "stopping"):
            self.voice_stop()
            self.vhdmi_due = True
        elif self.mode == "voice" and not (self.vstate == "paused_pc" or (
                self.vstate == "waitpc" and self.vresume)):
            self.voice_leave_now()
        if not self.vhdmi_due:
            self.voice_hdmi_end()
        self.say(self.t("v_desk_hdmi"), 5)

    def voice_hdmi_end(self):
        """voice_hdmi: the worker goes (its dictation is over), and the
        desktop comes back."""
        self.vhdmi_due = False
        if self.worker is not None:
            self.worker.kill()
        self.vhdmi = True
        self.desk.end()

    def voice_paused_load(self, now, snap):
        """The desktop has paused (and settled): the memory as read then
        (snap), and the model loads, or the nomem screen says why it cannot.
        The pause stays either way (it lasts until AirKeys closes): a later
        dictation, after other apps were closed, then loads without pausing
        again."""
        self.vsnap = snap
        need = self.voice_model(self.voice_lang())["need_mb"]
        self.vlevel = voice.verdict(self.vsnap, need)[0]
        self.voice_guard_log(snap, need, self.vlevel, None, "paused")
        if self.vlevel == "refuse":
            log("voice: not loaded, short of memory (paused)")
            self.voice_exit()
            self.vnomem = "paused"
            self.valt = self.voice_alt_engine(self.vsnap)
            self.open_voice_screen("voice_nomem")
        else:
            self.voice_spawn(now)
            self.vtight = "tight" if self.vlevel == "tight" else None

    def voice_recheck(self, back=None):
        """The desktop comes back under a loaded model (our pause "ended", or
        "Never" is about to end it): the model stays only if it would have
        loaded next to the desktop (voice.verdict_back, which counts the
        memory the model already holds as its own, and what the desktop
        will take again). back: the MiB it has already taken back (None:
        voice_desk_taken). Else the dictation running finishes, typing what
        it heard, and the model goes (voice_finish_unload); at once when
        memory is already critical (voice.must_stop), or when the model is
        still loading: what it heard could only be typed by loading it all
        next to the desktop just found too big for it."""
        worker = self.worker
        if worker is None or worker.quitting or worker.gone or self.vunload:
            return
        need = self.voice_model(worker.lang, worker.engine)["need_mb"]
        snap = self.guard()
        if back is None:
            back = self.voice_desk_taken(snap, worker)
        if voice.verdict_back(snap, need, worker.rss, back) != "refuse":
            return
        why = voice.must_stop(self.vguard_start, snap)
        if why or not worker.loaded:
            self.voice_stop_all(why or "desktop back")
        else:
            self.voice_finish_unload("desktop back")

    def voice_desk_taken(self, snap, worker):
        """After "ended": the MiB the desktop has already taken back. The
        helper starts LightDM without waiting for it (--no-block), and with
        "Also pause other apps" its sudo exits only after those were started
        again, so by "ended" LightDM may be up and holding its memory, which
        must not be counted out a second time. What is observed: the memory
        as our pause settled (vdesk_base: MemAvailable plus the model's)
        against now, and only once the helper sees LightDM running again
        (before that it has taken nothing: all of DESKTOP_FREES counts).
        Nothing known: 0, all of it counts, as before."""
        if self.vdesk_base is None or snap is None:
            return 0.0
        if self.desk_view() in ("paused", "inactive"):
            return 0.0
        return max(0.0, self.vdesk_base - (snap["avail"] + worker.rss))

    def voice_finish_unload(self, why):
        """Memory would run short with the desktop back, nothing critical
        yet: the dictation running finishes as with Ctrl+Alt+V (what it
        heard is still typed), one not listening yet is left, and the model
        goes once its dictation is over (voice_unload_due). One whose PC went
        away stays as it is: what the PC missed needs no model, Enter still
        types it, and the dictation then goes on as decided again
        (voice_go, without this model)."""
        log("voice: the model goes, the CardputerZero would be short of memory (%s)" % why)
        self.vunload = True
        if self.mode == "voice":
            if self.vstate == "active":
                self.voice_stop()
                self.say(self.t("v_oom_toast"), 5)
            elif self.vstate == "stopping":
                self.say(self.t("v_oom_toast"), 5)
            elif self.vstate == "paused_pc" or (self.vstate == "waitpc" and self.vresume):
                pass
            else:
                self.voice_leave_now(self.t("v_oom_toast"))
        self.voice_unload_due()

    def voice_unload_due(self):
        """voice_finish_unload's model goes once no dictation is open on it."""
        worker = self.worker
        if self.vunload and (worker is None or not worker.session):
            self.vunload = False
            if worker is not None:
                worker.quit()

    def voice_stop_all(self, why):
        """Memory ran short (voice.must_stop's reasons, or "desktop back"
        for a model still loading: voice_recheck): dictation stops and
        the model goes at once. Recognition LAG_HARD behind ("lag") is no
        memory problem: voice_lag_stop."""
        if why == "lag":
            self.voice_lag_stop()
            return
        worker = self.worker
        log("voice: stopped, the CardputerZero is short of memory (%s)" % why)
        if self.mode == "voice":
            self.voice_leave_now(self.t("v_oom_toast"))
        if worker is not None:
            worker.kill()

    def voice_lag_stop(self):
        """Recognition is voice.LAG_HARD behind the voice: the dictation
        finishes as with Ctrl+Alt+V, said with the engine's lag toast. The
        microphone closes, so the lag grows no more, and what the worker
        holds (all of it: LAG_HARD stays under its buffer) is still decoded
        and typed, with the keys pressed meanwhile after it. Nothing said is
        dropped, and the model stays loaded. Only from "active": a
        dictation already finishing has its microphone closing."""
        worker = self.worker
        if worker is None or self.mode != "voice" or self.vstate != "active":
            return
        log("voice: stopped, recognition fell behind (%s)" % worker.engine)
        self.voice_stop()
        self.say(self.t(VOICE_LAG_TOASTS.get(worker.engine, "v_oom_toast")), 5)

    # -- while dictating
    def voice_stop(self):
        """Finish: the worker types out what it heard, then dictation ends
        (voice_tick) once it is all typed."""
        worker = self.worker
        if worker is not None and worker.session and not self.vstop_sent:
            worker.stop()
            self.vstop_sent = True
            if [item for item in self.vqueue if item[0] == "mark"] == [("mark", "partial")]:
                # Keys pressed while the words showed wait for every phrase
                # the stop brings, not only the next one: it may end those
                # words as two ("... mañana", "punto"), one sentence the
                # keys must not split.
                self.vqueue[self.vqueue.index(("mark", "partial"))] = ("mark", "stop")
            else:
                self.vqueue.append(("mark", "stop"))    # keys from now on go after its phrases
        self.vstate = "stopping"
        self.dirty = True

    def voice_chord(self, code):
        """Ctrl+Alt+M, Esc or Q while dictating: finish (Q: drop) first."""
        if code == KEY_Q:
            self.voice_after = "quit"
            self.voice_leave_now()
            return
        if code == KEY_M:
            self.voice_after = "keyboard" if self.voice_prev == "mouse" else "mouse"
        else:
            self.voice_after = "menu"
        if self.vstate == "active":
            self.voice_stop()
        elif self.vstate != "stopping":
            self.voice_leave_now()

    def voice_leave_now(self, toast=None):
        """Esc: what is being typed stops, the unfinished phrase is dropped,
        and dictation ends at once. Held keys are dropped too."""
        if self.typer.busy:
            self.command(ipc.TYPE_STOP)
            self.vtype_stopped = True   # (keys from now on cannot cut it: voice_keys_wait)
            toast = toast or self.t("v_type_stopped")
        worker = self.worker
        if worker is not None and worker.session:
            worker.cancel()
            if self.vpartial and toast is None:
                toast = self.t("v_discarded")
        if self.vqueue:
            self.vqueue = []
            self.voice_unstick()
        self.voice_exit(toast)

    def voice_exit(self, toast=None):
        """Out of dictation mode, back to the mode it came from."""
        if self.mode != "voice":
            return
        if self.vfmt is not None:
            self.voice_ctx = self.vfmt.ctx
        self.vfmt = None
        self.vstate = None
        self.vresume = self.vwait_resume = False
        self.vpartial = ""
        self.vuntyped, self.vcut = [], False
        self.mode = self.voice_prev if self.voice_prev in ("keyboard", "mouse") else "keyboard"
        if self.mode == "mouse" and self.pointer:
            self.pointer.reset()
        items, self.vqueue = self.vqueue, []
        if self.typer.busy:
            # Text still on its way (what the PC missed, typed again): a key
            # now would cut it, airkeysd stops typing at any key. The held
            # keys wait for it, in order (voice_tick).
            self.vqueue = [item for item in items if item[0] == "key"]
        else:
            for item in items:
                if item[0] == "key":
                    self.send_key(item[1], item[2])
            self.voice_unstick()
        if toast:
            self.say(toast, 5)
        after, self.voice_after = self.voice_after, None
        if after == "menu":
            self.open_menu()
        elif after in ("mouse", "keyboard"):
            self.set_mode(after)
        elif after == "quit":
            self.running = False
        self.dirty = True

    def voice_unstick(self):
        """After held keys were replayed or dropped: nothing stays down on
        the PC that is not down here."""
        if not self.held:
            for r in self.kb.release_all():
                self.send(ipc.keyboard(r))

    def voice_key(self, code, value):
        """A key while dictating (the Ctrl+Alt hotkeys were handled before).
        It goes to the PC as a keyboard key, never a mouse one."""
        if code == KEY_ESC:
            if value == 1:
                self.voice_leave_now()
            return
        if value == 2:
            return                      # the PC repeats held keys itself
        if self.vstate == "paused_pc" and code == KEY_ENTER:
            if value == 1:
                self.voice_reconnect(self.clock())
            return
        if self.vstate == "paused_pc" or (self.vstate in ("pausing", "waitpc")
                                          and not (self.typer.busy or self.vqueue)):
            self.send_key(code, value)
            return
        # (While "pausing" or "waitpc" with text still being typed, e.g. what
        # the PC missed typed again: held after it, in order, as below.)
        hold = (self.vqueue or self.typer.busy or self.vflush or self.vstop_sent
                or (value == 1 and self.vpartial))
        if not hold or self.voice_release_now(code, value):
            self.send_key(code, value)
            return
        if sum(1 for item in self.vqueue if item[0] == "key") >= VOICE_QUEUE_MAX:
            if value == 1:
                self.say(self.t("v_keys_dropped"))
            return
        worker = self.worker
        if (value == 1 and self.vpartial and not self.vstop_sent
                and worker is not None and worker.session):
            # What is showing was said before this key: it is typed first.
            if code not in keymap.MODIFIERS and not self.vflush and worker.flush():
                # "Say it, then press Enter": at once, not at the next pause.
                self.vflush = True
                self.vqueue.append(("mark", "flush"))
            elif not any(item[0] == "mark" for item in self.vqueue):
                self.vqueue.append(("mark", "partial"))
        self.vqueue.append(("key", code, value))

    def voice_release_now(self, code, value):
        """The release of a key that is already down on the PC goes at once,
        even while text is held: a release types nothing, so it cannot change
        the order of phrases, and held back the PC would keep repeating the
        key (an arrow moving, Backspace deleting) until the next phrase.
        Modifier releases stay in order: queued presses are replayed with the
        modifiers down at that point. While typing, release_pc has already
        let everything go, so nothing is down to release."""
        if value != 0 or code in keymap.MODIFIERS or self.typer.busy:
            return False
        if any(item[0] == "key" and item[1] == code and item[2] == 1
               for item in self.vqueue):
            return False                # its press is held too: in order
        return self.key_down_on_pc(code)

    # vqueue: what must reach the PC after text still on its way, in order.
    #   ("key", code, value)    a key pressed meanwhile
    #   ("final", text, confs)  a phrase recognized after keys that came first
    #   ("mark", why)           where the phrases still to come belong:
    #       "flush"    every final up to final{flush} (heard before that key)
    #       "partial"  the next final (it was showing when that key went down)
    #       "stop"     every final until the dictation ends (it takes the
    #                  place of a "partial" one with no flush after it)
    # A final goes before the first mark (at the end when there is none), and
    # the queue goes out from the front (voice_drain): a phrase at once, a key
    # only while nothing is being typed (no K may follow a T in flight).
    def voice_first_mark(self):
        return next((i for i, item in enumerate(self.vqueue) if item[0] == "mark"),
                    len(self.vqueue))

    def voice_drain(self, now):
        """Send what is held, from the front, as far as it may go now."""
        sent = False
        while self.vqueue:
            item = self.vqueue[0]
            if item[0] == "mark" or (item[0] == "key" and self.typer.busy):
                break
            del self.vqueue[0]
            if item[0] == "key":
                self.send_key(item[1], item[2])
                sent = True
            else:
                self.voice_phrase(item[1], item[2], now)
        if sent and not self.vqueue:
            if self.screen != "main":
                # Replayed under a local screen (nomem, ask, password: the
                # dictation was left while text was on its way): the
                # releases of these keys come on that screen, which never
                # sends them, so nothing may stay down on the PC.
                self.release_to_pc()
            else:
                self.voice_unstick()

    def voice_drop_held(self, marks=False):
        """Typing was cut or the PC went away: held keys are dropped (they
        would land somewhere else) and held phrases kept to type again
        (vuntyped). marks: drop the marks too. True if keys were dropped."""
        keys = any(item[0] == "key" for item in self.vqueue)
        if self.mode == "voice":
            # (Shown as heard, with the brand names put right; typed again
            # through the Formatter, which puts them right too.)
            self.vuntyped += [(item[1], item[2], dictation.screen_text(item[1]), True)
                              for item in self.vqueue if item[0] == "final"]
        self.vqueue = [item for item in self.vqueue if item[0] == "mark" and not marks]
        if keys:
            self.voice_unstick()
        return keys

    def voice_manual(self, code):
        """A key or click from AirKeys reached the PC: the next phrase's
        spacing and capitals follow it, and "scratch that" no longer applies."""
        if not self.voice_lang():
            return
        if code is None:
            tail = None
        elif code == KEY_ENTER:
            tail = "\n"
        elif code == KEY_SPACE:
            tail = " "
        else:
            label = keymap.key_label(code)
            tail = label if len(label) == 1 else None
        self.voice_ctx = dictation.context(tail)
        if self.vfmt is not None:
            self.vfmt.note_manual_input(tail)

    def voice_reconnect(self, now):
        """Enter after the PC went away: page it, type what it missed, and
        listen again."""
        if now - self.vuntyped_at > VOICE_RETYPE:
            self.vuntyped = []
        self.command("connect")
        self.vstate = "waitpc"
        self.vresume = True
        self.vwait_since, self.vwait_until = now, now + VOICE_WAIT_PC
        self.dirty = True

    def voice_pc_lost(self, now):
        """The PC disconnected (or another one connected) while dictating:
        the microphone closes, and Enter resumes (voice_reconnect)."""
        worker = self.worker
        if worker is not None and worker.session:
            worker.cancel()
        self.vpartial = ""
        self.vflush = self.vstop_sent = False
        self.vstate = "paused_pc"
        self.vuntyped_at = now
        if self.vqueue:
            self.voice_drop_held(marks=True)
        if self.vfmt is not None:
            self.vfmt.note_manual_input(None)   # (nothing is known about that PC's text)
        self.dirty = True

    # -- the worker's events
    def voice_event(self, ev, now):
        kind = ev.get("ev")
        self.dirty = True
        if kind == "ready":
            self.vheard_at = now
            lost = ev.get("lost_s")
            if isinstance(lost, (int, float)) and not isinstance(lost, bool) and lost > 0:
                self.vlost = True
            start = self.vguard_start
            log("voice: model ready: load %s s, rss %s MB, peak %s MB, backlog %s s, lost %s s;"
                " at load start %s MB available, zram %s MB free"
                % (num(ev.get("load_s")), num(ev.get("rss_mb")), num(ev.get("hwm_mb")),
                   num(ev.get("backlog_s")), num(lost),
                   num(start and start.get("avail")), num(start and start.get("zram_free"))))
        elif kind == "partial":
            text = ev.get("text")
            text = text if isinstance(text, str) else ""
            if text != self.vpartial:
                self.vpartial = text
                if text:
                    self.vheard_at = now
            if not text and ("mark", "partial") in self.vqueue:
                # What was showing ended with no words: no phrase comes
                # before the keys pressed meanwhile.
                self.vqueue.remove(("mark", "partial"))
                self.voice_drain(now)
        elif kind == "final":
            self.voice_final(ev, now)
        elif kind == "idle":
            reason = ev.get("reason")
            log("voice: dictation over (%s): rss %s MB, peak %s MB, lost %s s"
                % (reason if reason in ("stop", "cancel", "mic") else "?",
                   num(ev.get("rss_mb")), num(ev.get("hwm_mb")), num(ev.get("lost_s"))))
            if reason == "mic" and self.vstate == "active":
                self.voice_stop()       # the microphone failed: this dictation is over
        elif kind == "error":
            code = ev.get("code")
            log("voice: worker error:", code if isinstance(code, str) else "?")
            if code == "version":
                self.vversion_bad = True
            if self.mode == "voice":
                self.verror = VOICE_ERRORS.get(code, "e_v_engine")
        elif kind == "exit":
            worker, self.worker = self.worker, None
            quitting = worker is not None and worker.quitting
            code = ev.get("code")
            if code not in (voice.EXIT_OK, None) and not quitting:
                log("voice: the worker exited (%s): %s"
                    % (code, worker.err_tail() if worker is not None else ""))
            self.vno_repause = self.vunload = False
            if self.mode == "voice" and self.vstate in ("active", "stopping"):
                if not quitting and self.verror is None:
                    # (A negative code: a signal, as the kernel sends when
                    # memory runs out.)
                    killed = isinstance(code, int) and code < 0
                    self.verror = "e_v_killed" if killed else "e_v_engine"
                self.vstate = "stopping"

    def voice_final(self, ev, now):
        """A finished phrase: typed in its place among the held keys (it
        is formatted and typed when it reaches the front of vqueue)."""
        flush = bool(ev.get("flush"))
        if flush:
            self.vflush = False
        self.vpartial = ""
        text, confs = ev.get("text"), ev.get("conf")
        at = self.voice_first_mark()
        if (isinstance(text, str) and text.strip() and self.mode == "voice"
                and self.vfmt is not None and self.vstate in ("active", "stopping")):
            self.vqueue.insert(at, ("final", text, confs if isinstance(confs, list) else None))
            at += 1
        # The marks it answers: its flush's (and any partial one before it,
        # said before that flush), or the partial one it was showing as.
        if flush and ("mark", "flush") in self.vqueue[at:]:
            end = self.vqueue.index(("mark", "flush"), at)
            self.vqueue[at:end + 1] = [item for item in self.vqueue[at:end] if item[0] != "mark"]
        elif not flush and self.vqueue[at:at + 1] == [("mark", "partial")]:
            del self.vqueue[at]
        self.voice_drain(now)

    def voice_phrase(self, text, confs, now):
        """One finished phrase: typed, or a spoken command carried out."""
        fmt = self.vfmt
        kind, value = fmt.phrase(text, confs)
        if kind == "action":
            self.voice_action(value, now)
            return
        if not value:
            return
        self.vheard_at = now
        caps = bool(self.status.get("leds", 0) & keymap.LEDS_CAPS)
        chars, _ = keymap.text_strokes(value, self.settings["layout"],
                                       self.current_system() or keymap.DEFAULT_SYSTEM, caps)
        token = fmt.record(len(chars))
        self.vlast = dictation.as_text(value, " ↵ ").strip()
        if not chars:
            fmt.done(token, now)
            return
        self.voice_type(chars, (fmt, token, text, confs, self.vlast))

    def voice_action(self, name, now):
        if name == "stop":
            self.voice_stop()
            return
        if name == "undo_phrase":
            count, _ = self.vfmt.undo_phrase(now)
            if not count:
                self.vnote = ("v_i_nothing", now + 4)
                return
            reports = keymap.edit_reports("backspace", count)
            self.say(self.t("v_undone"))
        else:
            reports = keymap.edit_reports(*dictation.ACTION_KEYS[name])
        self.vlast = ""
        self.voice_type([tuple(reports[i:i + 2]) for i in range(0, len(reports), 2)], None)

    def voice_type(self, chars, tag):
        """Hand a phrase (chars of keymap.text_strokes) to airkeysd."""
        if not self.typer.busy:
            # Nothing in flight: keys still down on the PC go up first, so
            # they never mix with the text (and no K comes after the T). A
            # modifier still held here is kept: the next key carries it.
            for r in self.kb.release_pc():
                self.send(ipc.keyboard(r))
        self.vtype_stopped = False
        for batch_id, reports in self.typer.start(chars, tag):
            self.send(ipc.typing(batch_id, reports))
        if not self.daemon:
            for result in self.typer.fail_all(ipc.TYPED_LOST):
                self.voice_typed(*result)

    def voice_typed_event(self, ev):
        result = self.typer.typed(ev)
        if result is not None:
            self.voice_typed(*result)

    def voice_typed(self, tag, result, sent_chars, rest=()):
        """A phrase's typing is over: "done", or cut short (rest: what was
        left of a character cut in the middle, see voice_finish_char)."""
        if result == ipc.TYPED_CANCELLED and self.voice_finish_char(rest):
            sent_chars += 1
        fmt = token = text = confs = shown = None
        if tag is not None:
            fmt, token, text, confs, shown = tag
        if fmt is not None:
            if result == ipc.TYPED_DONE:
                fmt.done(token, self.clock())
            else:
                fmt.failed(token, sent_chars)
        self.dirty = True
        if result == ipc.TYPED_DONE:
            return
        if text is not None and self.mode == "voice":
            if sent_chars == 0:
                # Before the held phrases (voice_drop_held): this one was sent first.
                at = next((i for i, u in enumerate(self.vuntyped) if u[3]), len(self.vuntyped))
                self.vuntyped.insert(at, (text, confs, shown, False))
            else:
                self.vcut = True
        if self.voice_drop_held():
            # Typing was cut: the held keys would land somewhere else.
            self.say(self.t("v_keys_dropped"))
        if (result in (ipc.TYPED_LOST, ipc.TYPED_NOLINK) and self.mode == "voice"
                and self.vstate in ("active", "stopping")):
            self.voice_pc_lost(self.clock())

    def voice_finish_char(self, rest):
        """Typing was stopped (Esc, exit, a key from elsewhere) inside a
        character. After a Spanish dead key ('´' of 'á') the PC would put the
        accent on the next key typed, by hand or not: the letter goes out now
        (airkeysd has let go of every key), so the PC ends one whole
        character further. Never after a lost link (the PC's state and focus
        are unknown). True if anything was sent."""
        presses = [r for r in rest if any(r)]
        if not presses or not self.daemon or self.kb.last != bytes(8):
            return False            # (a key went down since: it already took the accent)
        for r in presses:
            self.send(ipc.keyboard(r))
            self.send(ipc.keyboard(bytes(8)))
        return True

    # -- every loop
    def voice_tick(self, now):
        worker = self.worker
        if worker is not None:
            for ev in worker.poll(now):
                self.voice_event(ev, now)
        self.voice_unload_due()
        self.voice_desk_tick(now)
        self.voice_dl_tick(now)
        worker = self.worker
        if worker is not None and worker.mic:
            self.note_activity(now)     # the screen stays lit while the microphone is open
        if worker is not None and not worker.gone and now >= self.vwatch_at:
            self.vwatch_at = now + VOICE_WATCH
            # (What was said while the model loaded is not lag while the
            # recognizer catches up with it, by its engine's rules:
            # voice._Tracker.behind.)
            why = voice.must_stop(self.vguard_start, self.guard(), worker.behind(now) == "stop")
            if why:
                self.voice_stop_all(why)
        if self.mode != "voice":
            if self.vqueue:
                self.voice_drain(now)   # keys held as dictation was left (voice_exit)
            return
        if now - self.last_frame >= 1.0:
            self.dirty = True           # seconds of loading, countdowns
        state = self.vstate
        if state == "waitpc":
            self.voice_wait_tick(now)
        elif state == "active":
            self.voice_active_tick(now)
        if self.vqueue:
            self.voice_drain(now)
        if (self.vstate == "stopping" and not (self.worker is not None and self.worker.session)
                and not self.typer.busy):
            error = self.verror
            self.voice_exit(self.t(VOICE_ERROR_TOASTS.get(error, error)) if error else None)

    def voice_wait_tick(self, now):
        st = self.status
        if st.get("state") == "connected":
            resume, self.vresume = self.vresume, False
            if resume:
                self.voice_retype(now)
            self.voice_go(now, resume)
        elif now >= self.vwait_until or (now - self.vwait_since >= VOICE_CONNECT_GRACE
                                         and st.get("state") != "connecting"):
            name = host_name(st.get("host") or st.get("last_host"))
            self.voice_exit(self.t("e_v_nopc", name))

    def voice_retype(self, now):
        """After "Enter reconnect": what the PC never got, typed again."""
        untyped, self.vuntyped = self.vuntyped, []
        self.vcut = False
        self.vstate = "active"          # (voice_phrase types only while dictating)
        for text, confs, _, _ in untyped:
            self.voice_phrase(text, confs, now)

    def voice_active_tick(self, now):
        worker = self.worker
        st = self.status
        if st.get("state") != "connected" or (self.vhost and st.get("host") != self.vhost):
            self.voice_pc_lost(now)
            return
        if worker is None or not (worker.loaded and worker.mic):
            return
        if now - self.vsession_at >= VOICE_CAP - CLOCK_SLACK:
            self.voice_stop()
            self.say(self.t("v_capped", VOICE_CAP // 60), 5)
        elif now - self.vheard_at >= VOICE_SILENCE - CLOCK_SLACK:
            self.voice_stop()
            self.say(self.t("v_quiet"), 5)

    def voice_close(self):
        """On exit: typing stops, the worker goes (no polite quit: SIGTERM,
        then SIGKILL), the desktop pause ends (it would anyway with our
        process: its pipe closes), downloads are cancelled."""
        if self.typer.busy:
            self.command(ipc.TYPE_STOP)
        if self.worker is not None:
            self.worker.close()
            self.worker = None
        self.desk.end()
        for job in self.vjobs:
            job.cancel()
        for job in self.vjobs:
            job.join(1.0)
        self.vjobs = []

    def draw_now(self):
        if self.fb and not self.backlight.dark:
            self.fb.draw(self.render())
            self.last_frame = time.monotonic()
            self.dirty = False

    def discard_pending_keys(self):
        """Presses made while the app was busy were meant for a screen that is
        gone: drop them. Releases still count (Shift must not stay "held")."""
        if self.kbd is None:
            return
        try:
            while True:
                data = os.read(self.kbd, EVENT.size * 64)
                if not data:
                    return
                for off in range(0, len(data) - EVENT.size + 1, EVENT.size):
                    _, _, kind, code, value = EVENT.unpack_from(data, off)
                    if kind == EV_KEY and value == 0:
                        self.held.discard(code)
        except OSError:
            return

    # ------------------------------------------------------------- input
    def release_to_pc(self):
        """Release every key/button on the PC (before local screens)."""
        # The modifiers still held here (the hotkey's Ctrl and Alt) are let
        # go there too, and stay let go: they no longer go with the next key
        # (release_all forgets them), and reading up and down again (tilted)
        # does not press them again (handle_key). Pressed again, Alt went to
        # the PC alone once Ctrl was let go first, and let go, it was a lone
        # Alt, which opens the menu bar of the app in front on Windows. Not
        # one with a press or release still waiting in vqueue (behind
        # dictated text): its press reaches the PC later, and its release
        # follows it there (handle_key queues it, even on a local screen).
        self.mods_let_go = [code for code in sorted(self.held) if code in keymap.MODIFIERS
                            and not any(item[0] == "key" and item[1] == code
                                        for item in self.vqueue)]
        for r in self.kb.release_all():
            self.send(ipc.keyboard(r))
        if self.consumer_down:
            self.send(ipc.consumer(0))
            self.consumer_down = None
        if self.buttons:                # also those whose release was waiting
            self.buttons = 0
            self.send(ipc.mouse(0))
        # (Ctrl and Alt held back at a hotkey are forgotten too, as release_all
        # forgets the held modifiers: they no longer go with the next key.
        # Still held, they are in mods_let_go now, as those down on the PC.)
        self.chord_mods = []
        self.chord_on_pc = []
        self.button_keys.clear()
        self.button_since.clear()
        self.release_due.clear()
        self.move_keys.clear()
        self.wheel_keys.clear()

    def note_activity(self, now):
        """A key or pointer movement: restart the screen-off timer and light
        the screen again if it was dark (then redraw what changed meanwhile)."""
        if self.backlight.activity(now):
            self.dirty = True
            return True
        return False

    def set_mode(self, mode):
        self.release_to_pc()
        self.mode = mode
        if mode == "mouse" and self.pointer:
            self.pointer.reset()
        self.dirty = True

    def open_menu(self, select="pair", coex_fresh=False):
        """Open the menu on a row: a key (by default "pair", so Ctrl+Alt+Esc,
        Enter always starts pairing, whatever rows come before it), whose
        page shows (e.g. "coex": the Devices page), or an index of the
        main menu. coex_fresh: the coexistence view was just read (no
        second read)."""
        self.release_to_pc()
        self.refresh_bt()               # its "Bluetooth setup" value
        if not coex_fresh:
            self.refresh_coex()         # and its "WiFi/BT coexistence" row
        self.screen = "menu"
        self.esc_down_at = None         # only an Esc pressed on this menu counts (menu_esc)
        if isinstance(select, int):
            self.menu_key = "pair"      # (on the main menu)
            self.menu_index = select
        else:
            self.menu_key = select
        self.dirty = True

    def handle_key(self, code, value):
        # Every key wakes the screen. On the main screen it is then handled as
        # usual (typing on the PC must never be lost); on the menu and pair
        # screens the waking press only wakes, so a blind Enter can't pick
        # e.g. "Forget this device" on a screen the user could not see.
        now = self.clock()
        woke = self.note_activity(now)
        if value == 1:
            self.held.add(code)
        elif value == 0:
            self.held.discard(code)
        # For "Enter: restart the chip" (chip_offer_ready): the input before
        # this key (in keyboard mode Enter does not count, in mouse mode it is
        # a click and does), and the offer only seen from when the screen lit up.
        input_before = self.input_at
        if value and (code != KEY_ENTER or self.mode == "mouse"):
            self.input_at = now
        if woke and self.chip_offer_since is not None:
            self.chip_offer_since = now
        chord = KEY_LEFTCTRL in self.held and KEY_LEFTALT in self.held
        if code == KEY_V and self.vkey and value != 1:
            # The V of Ctrl+Alt+V: its press never reached the PC, nor do
            # its auto-repeat and its release (on whatever screen they come).
            if value == 0:
                self.voice_v_up(now)
            return
        if value == 1 and code not in (KEY_V, KEY_LEFTCTRL, KEY_LEFTALT):
            # Another key first (Shift and GUI too: Shift+V is a capital V for
            # the PC): the next V is a new press.
            self.vup_at = None
        if (code == KEY_V and value == 1 and self.vup_at is not None
                and now - self.vup_at < VOICE_BOUNCE - CLOCK_SLACK):
            # That V read down again with no other key pressed since (a held
            # key reads up while the device is tilted), Ctrl+Alt still held
            # or not: the same press, which neither toggles again nor types
            # a v on the PC. Ctrl and Alt reading down again do not count:
            # tilted, the whole chord reads up and down, and they may come
            # back before the V.
            self.vkey, self.vup_at = True, None
            if chord:
                self.chord_hold_back()  # (theirs read down again, still the hotkey's)
            return
        if value == 1:
            up = self.chord_up.pop(code, None)
            if up is not None and now - up[0] < VOICE_BOUNCE - CLOCK_SLACK:
                # A Ctrl or Alt of one of our hotkeys let go reads down
                # again with no other key pressed since: tilted (as V does),
                # or pressed again at once for a shortcut of the PC's
                # (Ctrl+V right after Ctrl+Alt+M). It is held back
                # (chord_mods): let go alone, the PC gets nothing of it (as
                # a new press, Alt went there alone, and let go, it was a
                # lone Alt), and a key pressed while it is held gets it
                # first (chord_mods_restore; dropped, Ctrl+V typed a "v").
                # Not while a modifier let go on the PC (mods_let_go) is
                # still held: the hotkey itself is still held and only this
                # key read up and down, so it stays let go there as that
                # one does (restored, Alt went alone with the next click).
                # Nor on a local screen, where any modifier pressed stays
                # let go on the PC.
                if up[1] or (self.screen == "main"
                             and not any(c in self.held for c in self.mods_let_go)):
                    self.chord_mods.append(code)
                else:
                    self.mods_let_go.append(code)
                return
            self.chord_up.clear()       # (another key first: the next press is a new one)
        held_back = code in self.chord_mods
        if (held_back or code in self.mods_let_go) and value != 2:
            # A Ctrl or Alt of one of our hotkeys that never reached the PC
            # (chord_hold_back), or a modifier let go there (mods_let_go):
            # its release does not reach the PC either, on whatever
            # screen and in whatever mode it comes. (A press: its release
            # was missed, and this new one goes on as any.)
            (self.chord_mods if held_back else self.mods_let_go).remove(code)
            if value == 0:
                self.chord_up[code] = (now, held_back)
                return
        if code in self.chord_on_pc and value != 2:
            # A modifier of one of our hotkeys down on the PC (chord_on_pc:
            # no words were showing as it went down, or it went with a key):
            # its release goes on to the PC (or after the dictated text) as
            # any, but a press read again within VOICE_BOUNCE is held back
            # (above). Tilted after Ctrl+Alt+V or M ended a dictation, Alt
            # reading up and down went to the PC alone, a lone Alt.
            self.chord_on_pc.remove(code)
            if value == 0:
                self.chord_up[code] = (now, False)

        if self.screen != "main":
            if value == 0 and self.press_waits(code):
                # Its press waits behind dictated text (vqueue): it went
                # down on the main screen before this one came up, and
                # release_to_pc left it down for this. Its release goes
                # after it. Ignored here, as other keys are, a Ctrl stayed
                # down on the PC once the text was typed, and every later
                # key reached the PC as a shortcut.
                self.vqueue.append(("key", code, 0))
                return
            if woke:
                return
            if ((self.screen == "setup" and self.setup_step == "password")
                    or (self.screen == "update" and self.upd_step == "password")
                    or self.screen == "voice_pw"):
                if value == 1 or (value == 2 and code == KEY_BACKSPACE):
                    self.password_key(code)
                return
            if self.screen in MENU_SCREENS and value == 1 and chord and code == KEY_Q:
                # Ctrl+Alt+Q exits from the menu too, as the Exit row's
                # bottom line says (any other key here acts on the menu).
                self.running = False
                return
            if self.screen in MENU_SCREENS and code == KEY_ESC:
                self.menu_esc(value, now)
                return
            drop = False
            if self.screen in MENU_SCREENS and value == 1 and self.esc_down_at is not None:
                # Another key went down while Esc is held (menu_esc): no exit.
                tap = now - self.esc_down_at < ESC_HINT_DELAY - CLOCK_SLACK
                self.esc_down_at = None
                self.hide_esc_hint()
                if tap:
                    # Typing rollover: the Esc tap acts now. On the main menu
                    # it closes the menu, as its press did before 0.2.1, and
                    # this key goes on to the PC below (not to a menu row: it
                    # could start pairing or open a page). On a page (or the
                    # voice dictation page) it goes back to the main menu,
                    # still open, and the key is dropped: there it would pick
                    # a row too. After the toast came up, the user is working
                    # the menu: the key acts on it.
                    drop = self.screen == "voice_menu" or self.menu_page() is not None
                    self.local_key(KEY_ESC)
            if self.screen != "main":
                if value == 1 and code in keymap.MODIFIERS and code not in self.mods_let_go:
                    # Pressed here, it never reaches the PC: let go there, as
                    # those of release_to_pc are. Ctrl+Alt+Esc pressed again
                    # on the menu closes it, and with Ctrl let go first, Alt
                    # reading up and down went to the PC as a lone Alt.
                    # Only once: an Esc tap on the voice dictation page rolling
                    # into it reopens the main menu above (local_key), whose
                    # release_to_pc has just put it there. Twice, one copy
                    # stayed after Ctrl went down on the PC again (send_key),
                    # swallowed its release, and Ctrl stayed down there: every
                    # later key reached the PC as a shortcut (Ctrl+A).
                    self.mods_let_go.append(code)
                if drop:
                    return
                code = keymap.MENU_ARROWS.get(code, code)
                # Autorepeat only scrolls the list. A repeated Esc/Enter would act
                # again on the key that opened this screen (holding Ctrl+Alt+Esc
                # would open the menu and close it at once), and a held Enter or
                # Left/Right would cycle a setting and rewrite settings.json each time.
                if value == 1 or (value == 2 and code in (KEY_UP, KEY_DOWN)):
                    self.local_key(code)
                return

        if code in keymap.SYM_KEYS:
            # The Sym key: the CardputerZero's own layer switch (its next key
            # sends the symbol printed on it). Nothing for the PC, nothing to
            # say (it used to show "Unmapped key"), and while dictating it
            # does not finish the words showing: the symbol's key does.
            return

        if value == 1 and chord and code == KEY_V and self.voice_lang():
            self.chord_hold_back()
            self.voice_hotkey(now)      # (with dictation off it goes to the PC as before)
            return

        if value == 1 and chord and code in (KEY_M, KEY_ESC, KEY_Q):
            self.chord_hold_back()
            if self.mode == "voice":
                self.voice_chord(code)
            elif code == KEY_M:
                self.set_mode("keyboard" if self.mode == "mouse" else "mouse")
            elif code == KEY_ESC:
                self.open_menu()
            else:
                self.running = False
            return

        if value == 1 and self.chord_mods and self.chord_key_to_pc(code):
            # The hotkey's Ctrl or Alt still held for this key (Ctrl+C right
            # after Ctrl+Alt+V; Ctrl+Alt+E, € on a Spanish layout): the user
            # means them after all, so their presses go first. Also for
            # another modifier (Alt pressed again with the hotkey's Ctrl
            # still held): alone on the PC, the next hotkey's all-up would
            # make it a lone Alt. Not for a key that reaches the PC as no
            # key and no click (Fn, a pointer key): Alt would go alone.
            self.chord_mods_restore()
        elif (value == 1 and self.chord_mods and self.mode == "mouse"
              and (code in WHEEL_KEYS or code in MOUSE_DIRS)):
            # A wheel step or a pointer key in mouse mode: only Ctrl goes
            # first (Ctrl+wheel zooms; pressed again at once after Ctrl+Alt+M,
            # it was held back and the PC scrolled instead). Alone on the PC
            # Ctrl is harmless; Alt or Win before no key would be a lone one,
            # and Shift is never the PC's in mouse mode (mouse_key).
            self.chord_mods_restore(CTRL_KEYS)

        if self.mode == "voice":
            self.voice_key(code, value)
            return

        if (value == 1 and code == KEY_ENTER and KEY_LEFTCTRL not in self.held
                and KEY_LEFTALT not in self.held and not woke
                and self.chip_offer_ready(now, input_before)):
            # What the main screen offers ("Enter: restart the chip"). No PC
            # can receive this Enter (or click) while the chip is stuck. Not
            # the Enter that lit a dark screen, nor one pressed while typing
            # or clicking: the user has not read the offer (that one goes on
            # as usual, to a PC that cannot get it).
            self.restart_chip()
            return

        if value == 2:
            return          # the PC repeats held keys itself

        if value == 1 and code not in keymap.MODIFIERS and self.let_go():
            self.let_go_key(code, woke)
            return

        # (While disconnected, the daemon reconnects to the last PC on its own
        # when it receives a report with a key, like a real Bluetooth keyboard.)
        if (self.mode == "mouse" and not self.keyboard_release(code, value)
                and self.mouse_key(code, value, now)):
            return

        if self.voice_keys_wait():
            self.voice_hold_key(code, value)
            return
        self.send_key(code, value)

    def let_go(self):
        """Did the user disconnect the device, with none connected since? Then
        airkeysd calls nobody for a key (the status' "let_go", which it ends
        itself), and the main screen says what the keys do (let_go_key). Not
        while it says something else is wrong: that comes first."""
        st = self.status
        return bool(self.daemon and st.get("let_go") and st.get("state") == "idle"
                    and st.get("last_host") and not st.get("error") and not self.bt_problem()
                    and self.chip_job is None and not self.chip_lost())

    def let_go_key(self, code, woke):
        """A key on the main screen while let_go: Enter calls the device
        again, Esc opens the menu. Any other one, and the one that lit a dark
        screen, only shows the line that says so (a toast may cover it)."""
        alone = not (woke or KEY_LEFTCTRL in self.held or KEY_LEFTALT in self.held)
        devices = self.devices()        # (the one let go of is the first)
        if alone and code == KEY_ENTER and devices:
            self.device_connect(devices[0])
        elif alone and code == KEY_ESC:
            self.open_menu()
        else:
            self.hide_toast()

    def hide_toast(self):
        self.toast = ""
        self.dirty = True

    def chord_hold_back(self):
        """One of our Ctrl+Alt hotkeys: its Ctrl and Alt are ours too when
        their presses never reached the PC (held in vqueue behind dictated
        text) and no key held there after them went down with them. Those
        presses (and any press and release of theirs since the last key)
        leave the queue and their releases are dropped as they come
        (handle_key), so the PC gets nothing of them. Replayed, they were a
        Ctrl+Alt of the PC's own after the text, or between two phrases when
        a stop brought two, and then a lone Alt as Ctrl was let go: on
        Windows a lone Alt opens the menu bar of the app in front, and what
        is typed next goes there. Still held when another key goes down,
        they go to the PC ahead of it after all (chord_mods_restore). Only
        the left ones make the hotkey (Right Ctrl and Right Alt, AltGr on a
        Spanish layout, are keys like any other), but any other modifier
        pressed in the same run is the hotkey's too (Win+Ctrl+Alt+V): left
        in the queue alone, Win pressed and let go opened the Start menu."""
        q = self.vqueue
        # The hotkey's own run: what was queued after the last key (not a
        # modifier) that went down. A Ctrl or Alt pressed before that key
        # went down with it (Ctrl+C, or Ctrl+Alt+2, @ on a Spanish layout,
        # pressed before the V): that press is the user's, and the key
        # reaches the PC with it.
        start = next((i + 1 for i in range(len(q) - 1, -1, -1)
                      if q[i][0] == "key" and q[i][2] == 1 and q[i][1] not in keymap.MODIFIERS), 0)
        found, drop = [], []
        for code in sorted(keymap.MODIFIERS):
            events = [i for i in range(start, len(q)) if q[i][0] == "key" and q[i][1] == code]
            # A release last: let go, it is not the hotkey's. Unless its
            # press now is held back (chord_mods): it went into the queue
            # (chord_mods_restore), read up and down (tilted), and the press
            # read again was held back (handle_key). Left in, that press and
            # release, with the Ctrl between them taken out below, were an
            # Alt pressed and let go alone after the text.
            if not events or (q[events[-1]][2] != 1
                              and not (code in self.chord_mods and code in self.held)):
                continue
            if q[events[0]][2] == 0:
                events = events[1:]     # (down for that key: its release stays)
            if not events:
                continue                # (only that release: nothing of it to take out)
            # Every press and release of it in the run goes: tilted, Alt
            # reads up and down as the chord is made, and left in, that
            # pair was an Alt pressed and let go alone after the text.
            found.append((events[-1], code))
            drop += events
        for at in sorted(drop, reverse=True):
            del q[at]
        found.sort()                    # (in the order they went down)
        self.chord_mods += [code for _, code in found if code not in self.chord_mods]
        last = self.kb.last
        if (any(code == KEY_LEFTCTRL for _, code in found) and not self.typer.busy
                and last[0] and not any(last[2:]) and not last[0] & ~keymap.LONE_MODS):
            # Alt (or GUI) reached the PC alone before the words showed, and
            # the hotkey's Ctrl, held back now, was to go in with it: it goes
            # in now (as release_pc does), or Alt let go would be a lone Alt.
            self.kb.last = bytes([last[0] | keymap.MOD_LCTRL]) + bytes(7)
            self.send(ipc.keyboard(self.kb.last))
        # The other modifiers held went down on the PC (no words were
        # showing), or wait there ahead of a key pressed with them: let go,
        # a press read again within VOICE_BOUNCE is still theirs (handle_key).
        # (Not those let go on the PC already: mods_let_go has them.)
        self.chord_on_pc = [code for code in sorted(self.held) if code in keymap.MODIFIERS
                            and code not in self.chord_mods and code not in self.mods_let_go]

    def chord_key_to_pc(self, code):
        """This press reaches the PC as a key or a click (chord_mods_restore):
        not Fn or a code with no key, nor a key that is ours in this mode
        (mouse mode's pointer, Shift, wheel, R and Esc; Esc, and Enter while
        the PC is away, while dictating). A click is a key too (Ctrl+click)."""
        if self.mode == "mouse":
            if (code in SHIFT_KEYS or code in MOUSE_DIRS or code in WHEEL_KEYS
                    or code in (KEY_R, KEY_ESC)):
                return False
        elif self.mode == "voice" and (code == KEY_ESC or (code == KEY_ENTER
                                                           and self.vstate == "paused_pc")):
            return False
        return (code in keymap.MODIFIERS or code in keymap.CONSUMER
                or self.kb.resolve(code) is not None)

    def chord_mods_restore(self, only=None):
        """chord_hold_back's Ctrl and Alt are still held as another key goes
        down: their presses go now, ahead of it, the way they would have
        gone when they were made. (Only those still held: a release read
        while AirKeys was busy, discard_pending_keys, never came here.)
        only: just these codes go (the others stay held back)."""
        if only is None:
            mods = [code for code in self.chord_mods if code in self.held]
            self.chord_mods = []
        else:
            mods = [code for code in self.chord_mods if code in only and code in self.held]
            self.chord_mods = [code for code in self.chord_mods if code not in only]
        for code in mods:
            if self.mode == "voice":
                self.voice_key(code, 1)
            elif self.voice_keys_wait():
                self.voice_hold_key(code, 1)
            else:
                self.send_key(code, 1)      # (in mouse mode too: no mouse key)
        # Down on the PC now, they are still the hotkey's: let go, a press
        # read again within VOICE_BOUNCE is held back again (handle_key).
        # Tilted after Alt+Tab with the hotkey's Alt, it went to the PC
        # alone, a lone Alt.
        self.chord_on_pc += [code for code in mods if code not in self.chord_on_pc]

    def key_down_on_pc(self, code):
        """This key's press reached the PC as a keyboard (or media) key and
        its release has not yet."""
        if code in keymap.CONSUMER:
            return self.consumer_down is not None and self.consumer_down == keymap.CONSUMER[code]
        if code in keymap.MODIFIERS:
            return bool(self.kb.physical_mods & keymap.MODIFIERS[code])
        return any(h[0] == code for h in self.kb.held)

    def keyboard_release(self, code, value):
        """The release of a key that went to the PC as a keyboard key in
        another mode (pressed while dictating, held as the dictation ended
        back in mouse mode) or that still waits to go (voice_keys_wait):
        it goes as a key release, after its press, never to the mouse
        binding the key has in this mode, or the key would stay down on the
        PC, repeating. A key pressed in mouse mode keeps its binding."""
        if value != 0:
            return False
        for item in reversed(self.vqueue):
            if item[0] == "key" and item[1] == code:
                return item[2] == 1     # its press waits: this release goes after it
        return self.key_down_on_pc(code)

    def press_waits(self, code):
        """This key's press waits in vqueue (behind dictated text), and its
        release does not yet."""
        for item in reversed(self.vqueue):
            if item[0] == "key" and item[1] == code:
                return item[2] == 1
        return False

    def voice_keys_wait(self):
        """Out of dictation, with dictated text still on its way (what the PC
        missed, typed again as the dictation was left: voice_exit), or keys
        held from the dictation not sent yet: a key now would cut that text
        (airkeysd stops typing at any key) and pass the keys pressed before
        it. It waits behind them, in order (voice_tick). Not after Esc's
        type_stop: that text is being cut anyway."""
        return self.mode != "voice" and bool(
            self.vqueue or (self.typer.busy and not self.vtype_stopped))

    def voice_hold_key(self, code, value):
        """voice_keys_wait: this key goes after the text, in order."""
        if sum(1 for item in self.vqueue if item[0] == "key") >= VOICE_QUEUE_MAX:
            if value == 1:
                self.say(self.t("v_keys_dropped"))
            return
        self.vqueue.append(("key", code, value))

    def send_key(self, code, value):
        """A key for the PC as a keyboard key (or a media key)."""
        if code in keymap.CONSUMER:
            usage = keymap.CONSUMER[code] if value else 0
            self.consumer_down = usage or None
            self.send(ipc.consumer(usage))
            return

        before = self.kb.last
        pre = []
        if (value == 1 and before == bytes(8)
                and (code == KEY_LEFTALT
                     or (code == KEY_LEFTMETA and KEY_LEFTCTRL in self.mods_let_go))
                and KEY_LEFTCTRL in self.held and KEY_LEFTCTRL not in self.chord_mods
                and not self.kb.physical_mods & keymap.MOD_LCTRL):
            # Alt pressed again with the hotkey's Ctrl still held, but let go
            # on the PC as the mode changed (release_to_pc; Alt only reading
            # up and down never comes here, handle_key): Ctrl goes in first,
            # so the PC never has Alt alone to let go. Down there again, Ctrl
            # is no longer let go: its release must reach the PC. Win too,
            # with that Ctrl let go (added to the hotkey's Ctrl+Alt still
            # held): alone on the PC, the next hotkey let it go, a lone Win
            # (the Start menu).
            # Not a Ctrl held back (chord_mods: a hotkey made while this Alt
            # waited behind dictated text, e.g. for Alt+Tab): its release is
            # dropped (handle_key), so put in here it stayed down on the PC
            # and every later key was a shortcut (Ctrl+A); and the user's
            # Alt+Tab became Ctrl+Alt+Tab.
            pre = self.kb.press(KEY_LEFTCTRL)
            # (Every copy of it: one left behind swallowed that release.)
            self.mods_let_go = [c for c in self.mods_let_go if c != KEY_LEFTCTRL]
        reports = pre + (self.kb.press(code) if value == 1 else self.kb.release(code))
        if value == 0 and code in keymap.MODIFIERS and before == bytes(8):
            # Nothing is down on the PC: typed text let it all go first
            # (release_pc), and the modifiers still held here wait for the
            # next key. Letting go of one of them must not press the others
            # there: Ctrl+Alt let go Ctrl first would be a lone Alt press and
            # release, which opens the menu bar of the app in front on
            # Windows. (The PC still has nothing down.)
            self.kb.last = before
            reports = []
        for r in reports:
            self.send(ipc.keyboard(r))
        # Only keys that were sent to the PC (not e.g. KEY_FN, 464).
        if value == 1 and reports and code not in keymap.MODIFIERS:
            self.remember(code)
            self.voice_manual(code)

    def menu_esc(self, value, now):
        """Esc on the menu (any page, the voice dictation page too). A tap
        goes back as before (to the main menu, or from there closes the
        menu), but on release, so that a hold can be told apart: held
        ESC_HOLD_EXIT s, Esc exits AirKeys (esc_tick), and from ESC_HINT_DELAY
        s a toast says so. Let go after the toast came up, Esc does nothing:
        the user changed their mind about exiting. Only a press made on the
        menu counts: not the Esc that opened it (Ctrl+Alt+Esc, still down when
        the menu comes up, or the one that came back from a voice screen) nor
        one that lit a dark screen (handle_key returns before this for that
        one)."""
        if value == 1:
            self.esc_down_at = now
        elif value == 0 and self.esc_down_at is not None:
            tap = now - self.esc_down_at < ESC_HINT_DELAY - CLOCK_SLACK
            self.esc_down_at = None
            self.hide_esc_hint()
            if tap:
                self.local_key(KEY_ESC)
        # (value 2, autorepeat: esc_tick does the timing)

    def esc_tick(self, now):
        """Esc held on the menu (menu_esc): the toast, then the exit."""
        if self.esc_down_at is None:
            return
        if self.screen not in MENU_SCREENS or KEY_ESC not in self.held:
            # The menu went away under the held key (e.g. an update's result),
            # or its release was lost: no exit, and no toast left behind.
            self.esc_down_at = None
            self.hide_esc_hint()
            return
        held = now - self.esc_down_at
        if held >= ESC_HOLD_EXIT - CLOCK_SLACK:
            log("Esc held on the menu: exiting")
            self.esc_down_at = None
            self.running = False
        elif held >= ESC_HINT_DELAY - CLOCK_SLACK and self.toast != self.t("esc_hold"):
            # (until the exit or the release: say()'s own expiry must not end it first)
            self.say(self.t("esc_hold"), ESC_HOLD_EXIT + 1)

    def hide_esc_hint(self):
        if self.toast == self.t("esc_hold"):
            self.toast = ""
            self.dirty = True

    def remember(self, code):
        label = keymap.key_label(code)
        if len(label) > 1:
            label = "‹%s›" % label
        self.typed = (self.typed + label)[-34:]
        self.dirty = True

    def mouse_key(self, code, value, now):
        """Mouse-mode bindings. Returns True if the key was used."""
        if code == KEY_ESC and value == 1:
            self.set_mode("keyboard")
            return True
        if code in SHIFT_KEYS:
            # Shift only slows the arrow-key pointer down here. Sending it to
            # the PC would turn clicks into Shift+click and the wheel into
            # Shift+wheel (horizontal scrolling).
            return True
        if code in MOUSE_DIRS:
            if value == 1:
                self.move_keys[code] = now
            else:
                self.move_keys.pop(code, None)
            return True
        if code in MOUSE_BUTTONS:
            self.mouse_button(code, value, now)
            if value == 1:
                self.voice_manual(None)     # a click may move the PC's cursor
            return True
        if code in WHEEL_KEYS:
            if value == 1:
                self.send(ipc.mouse(self.buttons, wheel=WHEEL_KEYS[code]))
                self.wheel_keys[code] = now + 0.35
            else:
                self.wheel_keys.pop(code, None)
            return True
        if code == KEY_R:
            if value == 1 and self.pointer:
                self.pointer.reset()
                self.say("OK")
            return True
        return False

    def mouse_button(self, code, value, now):
        """A mouse-button key went down (value 1) or up (0). Space and Enter
        are both the left button: it goes up only when neither is held, so
        releasing one of them does not end a drag.

        Presses reach the PC at once. A button that was held for HOLD_MIN or
        longer (a drag) is released on the PC only RELEASE_DELAY after its
        last key goes up, and a new press of it meanwhile cancels that
        release, so the PC sees nothing at all. While the CardputerZero is
        tilted, the finger's pressure changes and the keyboard reports a
        held key as up for a moment, which used to drop whatever was being
        dragged. Bluetooth captures of drags on the device show such gaps
        of 60, 100 and 197 ms with the pointer moving fast all along, and
        274 and 289 ms ones, all 1.1-4.9 s into a hold, while clicks lasted
        70-230 ms: RELEASE_DELAY covers them all. A shorter press is a
        click: its release goes out at once, so clicks stay as quick as
        before and a double click is still two clicks. The price: the end
        of a drag reaches the PC RELEASE_DELAY late, and a click within
        RELEASE_DELAY of it joins the drag."""
        if value:
            self.button_keys.add(code)
        else:
            self.button_keys.discard(code)
        held = 0
        for c in self.button_keys:
            held |= MOUSE_BUTTONS[c]
        for bit in [b for b in self.release_due if held & b]:
            del self.release_due[bit]       # down again in time: it was a bounce
        buttons = held
        for bit in BUTTON_BITS:
            if not self.buttons & bit or held & bit:
                continue
            if bit not in self.release_due and now - self.button_since.get(bit, now) >= HOLD_MIN:
                self.release_due[bit] = now + RELEASE_DELAY
            if bit in self.release_due:
                buttons |= bit              # still down on the PC until then
        self.set_buttons(buttons, now)

    def set_buttons(self, buttons, now):
        """Tell the PC which mouse buttons are down, if that changed."""
        if buttons == self.buttons:
            return
        for bit in BUTTON_BITS:
            if buttons & bit and not self.buttons & bit:
                self.button_since[bit] = now
        self.buttons = buttons
        self.send(ipc.mouse(buttons))

    def release_tick(self, now):
        """Send the delayed button releases that are due (see mouse_button)."""
        due = [bit for bit, when in self.release_due.items() if now >= when]
        if not due:
            return
        buttons = self.buttons
        for bit in due:
            del self.release_due[bit]
            buttons &= ~bit
        self.set_buttons(buttons, now)

    # -------------------------------------------------------------- menu
    def menu_rows(self):
        """{key: (label, value)} of every menu row, on every page, but the
        devices' own ones (device_rows); None for a hidden one."""
        s = self.settings
        inv = {"none": self.t("inv_none"), "x": "X", "y": "Y", "xy": "X+Y"}
        offer = self.upd_offer
        if self.upd_manual and self.upd_task_kind == "check":
            updates = CHECKING              # a check asked for by hand is running
        else:
            updates = self.t("upd_auto" if s["updates"] == "auto" else "off")
        return {
            "update": (self.t("m_update", offer["version"]), "") if offer else None,
            "store": ((self.t("m_store", self.upd_store), "")
                      if self.upd_store and not offer else None),
            "chip": (self.t("m_chip"), "") if self.chip_menu_row() else None,
            "pair": (self.t("m_pair"), ""),
            # The group rows show no value, only "›" (render_menu): a value of
            # one of their settings there ("PC keyboard  Spanish (Spain)")
            # read as a row that only changes that setting, not as a page.
            # The bottom line says what is inside (menu_footer).
            "connection": (self.t("m_connection"), ""),
            "mouse": (self.t("m_mouse"), ""),
            "keyboard": (self.t("m_keyboard"), ""),
            "voice": (self.t("m_voice"), ""),
            "general": (self.t("m_general"), ""),
            "exit": (self.t("m_exit"), ""),
            # Devices (in a sandbox without airkeysd, the one command is missing)
            "bt": (self.t("m_bt"), self.t({"ready": "bt_ready_v", "needed": "bt_needed_v"}
                                          .get("needed" if self.confined and not self.daemon
                                               else self.bt_state, "bt_stopped_v")))
                  if not self.bt_not_needed() else None,
            "coex": (self.t("m_coex"), self.coex_value()) if self.coex != "absent" else None,
            # Mouse
            "motion": (self.t("m_motion"), self.t(s["motion"])),
            "sensitivity": (self.t("m_sens"), "%d" % s["sensitivity"]),
            "invert": (self.t("m_invert"), inv.get(s["invert"], s["invert"])),
            # PC keyboard
            "layout": (self.t("m_layout"), self.t("lay_" + s["layout"])),
            # General
            "lang": (self.t("m_lang"), LANG_NAMES.get(s["lang"], s["lang"])),
            "system": (self.t("m_system"), self.system_value()),
            "updates": (self.t("m_updates"), updates),
            "version": (self.t("m_version"), __version__),
        }

    def device_rows(self):
        """[(key, label, value)] of the Devices page's first rows: one per
        remembered device. Without any, one that says so and leads to pairing,
        or what is wrong with Bluetooth (with airkeysd gone nobody knows
        which devices there are)."""
        values = {"connected": self.t("dev_connected"), "connecting": self.t("dev_connecting")}
        rows = [("dev:" + dev["id"], dev["name"], values.get(dev["state"], ""))
                for dev in self.devices()]
        return rows or [("devices", self.bt_problem() or self.t("dev_none"), "")]

    def row_device(self, key):
        """(kind, device) of a menu row: ("dev", it) for a device's row in the
        list, ("link" or "forget", it) for one of its page's, else (key, None)."""
        kind, _, ident = key.partition(":")
        return kind, self.device(ident) if ident else None

    def menu_page(self):
        """The menu page shown: the selected row's (None: the main menu)."""
        kind, dev = self.row_device(self.menu_key)
        if kind in DEVICE_ROWS:
            if dev is not None:
                return "dev:" + dev["id"]
            # Its device is no longer remembered: back to the list, never to
            # the page of another one.
            self.menu_key = "devices"
        return PAGE_OF["devices"] if kind == "dev" else PAGE_OF.get(self.menu_key)

    def page_items(self, page):
        """[(key, label, value)] of a page's visible rows, in order."""
        kind, dev = self.row_device(page or "")
        if kind == "dev":
            if dev is None:
                return []
            return [("link:" + dev["id"], self.t("m_disconnect" if dev["state"] else "m_connect"),
                     ""), ("forget:" + dev["id"], self.t("m_forget"), "")]
        rows = self.menu_rows()
        items = []
        for key in MENU_PAGES[page]:
            if key == "devices":
                items += self.device_rows()
            elif rows.get(key) is not None:
                items.append((key,) + rows[key])
        return items

    def menu_items(self):
        """[(key, label, value)] of the visible rows of the page shown."""
        return self.page_items(self.menu_page())

    def item_index(self, key):
        """Index of a visible row of the page shown, or None."""
        keys = [item[0] for item in self.menu_items()]
        return keys.index(key) if key in keys else None

    # The selection is kept by key, so rows that appear or disappear while the
    # menu (or any other screen) is open never move it to another item. If the
    # selected row itself goes away it falls back to its page's first row:
    # on the main menu "pair", never an index past the end, which would be
    # "Exit AirKeys"; on Devices, the first device when the selected one is
    # no longer remembered.
    @property
    def menu_index(self):
        index = self.item_index(self.menu_key)
        if index is None:
            page = self.menu_page()
            self.menu_key = "pair" if page is None else self.page_items(page)[0][0]
            index = self.item_index(self.menu_key)
        return index

    @menu_index.setter
    def menu_index(self, index):
        items = self.menu_items()
        self.menu_key = items[max(0, min(int(index), len(items) - 1))][0]

    def open_group(self, group):
        """Enter (or →) on a group row: its page, always on the same row (its
        first; on the voice page "Dictation"), so the keys to reach a row are
        always the same (Ctrl+Alt+Esc, ↓, Enter, Enter disconnects the PC, or
        calls the last one: airkeysd lists that one first)."""
        if group == "voice":
            self.voice_row_enter()      # (its own screen, or the model's download)
            return
        if group == "connection":
            self.refresh_bt()           # its "Bluetooth setup" value
            self.refresh_coex()         # and its "WiFi/BT coexistence" row
        self.menu_key = self.page_items(group)[0][0]
        self.dirty = True

    def bt_problem(self):
        """What keeps every device from connecting, for the menu, or None.
        Bluetooth is stopped only when airkeysd agrees (bt_down), as on the
        main screen: a /proc that hides other users' processes makes the probe
        alone say so, even with a PC connected. airkeysd itself may be gone
        too; just after the setup both only restart. Last, Bluetooth may be
        turned off."""
        if self.bt_state == "needed":
            return self.t("bt_needed")
        if self.bt_down() or not self.daemon:
            return self.t("bt_starting") if self.bt_settling() else self.down_text()
        if self.radio_off():
            return self.t("err_bt_off")
        return None

    def menu_footer(self, d, key):
        """(text, colour) of the menu's bottom line for the selected row
        (a toast takes its place)."""
        if self.chip_job is not None:
            return self.t("chip_working"), YELLOW   # (the main screen's status line says it too)
        if key == "pair" and self.radio_off() and self.bt_state != "needed":
            return self.t("err_bt_off"), YELLOW     # (the app opens on "pair" with no PC yet)
        if key == "connection":
            # Without opening the page: what is wrong, else which device is
            # connected (or being called), else what the page is for.
            problem = self.bt_problem()
            if problem:
                return problem, YELLOW
            if self.status.get("state") in ("connected", "connecting"):
                text, colour = self.conn_line()
                return fit_text(d, text, self.f_small, W - 20), colour
            return self.t("g_conn_hint"), MUTED
        if key == "devices":
            return self.t("menu_hint_root" if self.bt_problem() else "dev_none_hint"), MUTED
        kind, dev = self.row_device(key)
        if dev is not None:
            # What each key does there (Enter is not the same on every device).
            if kind == "forget":
                return self.t("forget_hint"), MUTED
            return self.t("%s_%s_hint" % (kind, "on" if dev["state"] else "off")), MUTED
        if key in ("mouse", "keyboard", "general"):
            return self.t("g_%s_hint" % key), MUTED         # what is inside
        if key == "exit":
            return self.t("exit_hint"), MUTED       # the other ways out
        if key == "system" and self.pc_known() and self.several_pcs():
            # Which PC the row changes: the connected one, or else the last.
            name = host_name(self.status.get("host") or self.status.get("last_host"))
            return fit_text(d, self.t("sys_for", name), self.f_small, W - 20), MUTED
        if key == "updates":
            return self.t("upd_row_hint"), FAINT    # what the check downloads, nothing more
        if key == "version":
            return self.t("version_hint"), MUTED    # Enter checks for a newer one
        if key == "store":
            return self.t("upd_store_hint"), MUTED  # AirKeys itself never installs that one
        if key == "chip":
            return self.t("chip_row_hint"), MUTED   # what Enter does there
        if key == "coex":
            return self.t(self.coex_footer()), MUTED    # what it does, or why not yet
        if key == "voice":
            if self.voice_no_model():
                return self.t("v_row_nomodel"), YELLOW
            return self.t("v_row_hint"), MUTED
        if (PAGE_OF.get(key) is None or not (key in CHOICES or key in CYCLABLE)
                or (key == "system" and not self.pc_known())):
            # (←→ change nothing on that row: the main menu's, Bluetooth
            # setup, and PC system with no PC to change, shown as "—" with no
            # ‹ ›: render_menu)
            return self.t("menu_hint_root"), FAINT
        return self.t("menu_hint"), FAINT

    def cycle(self, key, step):
        s = self.settings
        if key == "system":
            self.cycle_system(step)
            return
        if key == "sensitivity":
            s[key] = max(1, min(10, int(s[key]) + step))
        elif key in CHOICES:
            opts = CHOICES[key]
            s[key] = opts[(opts.index(s[key]) + step) % len(opts)] if s[key] in opts else opts[0]
        else:
            return
        save_settings(s)
        self.kb.set_layout(s["layout"])
        self.apply_motion_settings()
        if key == "layout":
            self.hint_done("pc_layout")     # they chose it: pairing no longer asks
        if key == "updates":
            self.updates_changed()

    def local_key(self, code):
        self.dirty = True
        if self.screen in VOICE_SCREENS:
            self.voice_screen_key(code)
            return
        if self.screen == "pair":
            if code in (KEY_ESC, KEY_BACKSPACE):
                self.leave_pair()
            return
        if self.screen == "pair_os":
            n = len(SYSTEM_CHOICES)
            if code in (KEY_ESC, KEY_BACKSPACE):
                self.screen = "menu"            # nothing was sent yet
            elif code in (KEY_UP, KEY_LEFT):
                self.pair_os_index = (self.pair_os_index - 1) % n
            elif code in (KEY_DOWN, KEY_RIGHT):
                self.pair_os_index = (self.pair_os_index + 1) % n
            elif code in (KEY_ENTER, KEY_SPACE):
                self.pair_os_chosen()
            return
        if self.screen == "pair_kb":
            n = len(CHOICES["layout"])
            if code in (KEY_ESC, KEY_BACKSPACE):
                self.screen = "pair_os"         # nothing was saved or sent yet
            elif code in (KEY_UP, KEY_LEFT):
                self.pair_kb_index = (self.pair_kb_index - 1) % n
            elif code in (KEY_DOWN, KEY_RIGHT):
                self.pair_kb_index = (self.pair_kb_index + 1) % n
            elif code in (KEY_ENTER, KEY_SPACE):
                self.pair_kb_chosen()
            return
        if self.screen == "update":
            self.update_key(code)
            return
        if self.screen == "coex_info":
            self.coex_info_key(code)
            return
        if self.screen == "setup":
            if code in (KEY_ESC, KEY_BACKSPACE) or (self.setup_step == "error"
                                                    and code == KEY_ENTER):
                self.leave_setup()
            elif self.setup_step == "ask" and code in (KEY_ENTER, KEY_SPACE):
                self.run_setup()
            return
        if self.screen != "menu":
            return          # (no other screen takes keys here: never a menu row by mistake)
        items = self.menu_items()
        page = self.menu_page()
        if code in (KEY_ESC, KEY_BACKSPACE):
            if page is None:
                self.screen = "main"
            else:
                # Back to the main menu (or from a device's page to the list),
                # on this page's row.
                self.menu_key = page
        elif code == KEY_UP:
            self.menu_index = (self.menu_index - 1) % len(items)
        elif code == KEY_DOWN:
            self.menu_index = (self.menu_index + 1) % len(items)
        elif code in (KEY_LEFT, KEY_RIGHT):
            key = items[self.menu_index][0]
            kind, dev = self.row_device(key)
            if key in GROUPS:
                # A group row only opens its page (→, like Enter): no row
                # on the main menu changes a value. ← does nothing.
                if code == KEY_RIGHT:
                    self.open_group(key)
            elif dev is not None:
                # → opens a device's page (Enter connects it), ← leaves it.
                if kind == "dev" and code == KEY_RIGHT:
                    self.menu_key = "link:" + dev["id"]
                elif kind in DEVICE_ROWS and code == KEY_LEFT:
                    self.menu_key = "dev:" + dev["id"]
            else:
                self.cycle(key, -1 if code == KEY_LEFT else 1)
        elif code in (KEY_ENTER, KEY_SPACE):
            key = items[self.menu_index][0]
            if key in GROUPS:
                self.open_group(key)
                return
            kind, dev = self.row_device(key)
            if dev is not None:
                if kind == "forget":
                    self.device_forget(dev)
                else:
                    self.device_enter(dev)
            elif key == "chip":
                self.restart_chip(back="menu")
            elif key in ("pair", "devices"):
                if not self.bt_in_the_way():
                    if key == "devices" and not self.daemon:
                        self.say(self.bt_problem())     # (its row says it: nothing to pair with)
                    else:
                        self.open_pair_os()
            elif key == "update":
                self.open_update()
            elif key == "store":
                self.say(self.t("upd_store_only", self.upd_store), 5)     # nothing to install here
            elif key in ("updates", "version"):
                self.check_now()
            elif key == "coex":
                self.coex_enter()
            elif key == "bt":
                self.refresh_bt()
                if self.confined and not self.daemon:
                    self.open_setup("enable", back="menu")
                elif self.bt_state == "stopped" and self.bt_saved():
                    self.open_setup("disable", back="menu")     # undo it while stopped
                elif self.bt_state == "stopped":
                    self.say(self.t("no_service"))
                else:
                    self.open_setup("enable" if self.bt_state == "needed" else "disable",
                                    back="menu")
            elif key == "exit":
                self.running = False
            else:
                self.cycle(key, 1)

    # ------------------------------------------------------------ motion
    def tick(self, dt):
        now = self.clock()
        self.release_tick(now)          # before the motion below, which carries the buttons
        dx = dy = 0.0
        if self.mode == "mouse" and self.screen == "main":
            if self.pointer and self.settings["motion"] != "off":
                try:
                    mx, my = self.pointer.update(dt)
                    self.imu_fails = 0
                    dx += mx
                    dy += my
                except (OSError, ValueError) as e:
                    self.imu_failed(e, now)
            elif self.pointer is None and self.imu_retry is not None and now >= self.imu_retry:
                self.imu_retry = None if self.open_imu() else now + IMU_RETRY
            moved = False
            if self.move_keys:
                slow = 0.35 if any(k in self.held for k in SHIFT_KEYS) else 1.0
                for code, since in self.move_keys.items():
                    speed = min(1.0 + (now - since) * 22.0, 18.0) * slow
                    ux, uy = MOUSE_DIRS[code]
                    dx += ux * speed
                    dy += uy * speed
            for code, when in list(self.wheel_keys.items()):
                if now >= when:
                    self.send(ipc.mouse(self.buttons, wheel=WHEEL_KEYS[code]))
                    self.wheel_keys[code] = now + 0.08
                    moved = True
            dx, dy = int(round(dx)), int(round(dy))
            if dx or dy:
                moved = True
            while dx or dy:
                sx, sy = max(-127, min(127, dx)), max(-127, min(127, dy))
                self.send(ipc.mouse(self.buttons, sx, sy))
                dx, dy = dx - sx, dy - sy
            if moved:
                # Pointer use keeps the screen on, and is input for the PC
                # like a key (chip_offer_ready: so an offer on a screen that
                # pointing lights up acts only CHIP_OFFER_PAUSE s later too).
                self.input_at = now
                self.note_activity(now)
        if now - self.battery_time > 30:
            self.battery_time = now
            b = battery_percent()
            if b != self.battery:
                self.battery = b
                self.dirty = True
        if self.bt_settle_until and now >= self.bt_settle_until:
            self.bt_settle_until = 0.0
            self.dirty = True           # the status line may change (conn_line)
        if self.screen == "menu" and now - self.coex_checked >= COEX_REFRESH:
            self.refresh_coex()         # e.g. Pending, then On once the service is done
        self.setup_tick()
        self.upd_tick(now)
        self.voice_tick(now)
        self.chip_tick()                # after upd_tick: an update job that just ended is gone
        self.chip_offer_tick(now)
        self.notice_tick(now)           # before the toast expires below
        self.esc_tick(now)
        if self.toast and now > self.toast_until:
            self.toast = ""
            self.dirty = True
        if self.screen == "pair":
            self.dirty = True       # countdown
            # Pairing is done on the PC, without keys here: keep the screen
            # (instructions, countdown, code) lit meanwhile.
            self.note_activity(now)
            # No new PC: time is up, Bluetooth was turned off, the daemon never
            # reported "pairing", or it left pairing mode by itself (its
            # timer, daemon gone). Success ("connected" after "pairing")
            # already switched to main.
            elapsed = now - self.pair_started
            if self.radio_off() or elapsed >= PAIR_SECONDS or (
                    elapsed > PAIR_GRACE and self.status.get("state") != "pairing"):
                self.pair_over(elapsed)
        self.backlight.check(now)

    # ------------------------------------------------------------ render
    def bt_settling(self):
        """Just after the setup: no red error while Bluetooth and airkeysd
        restart (see BT_SETTLE); one that stays is shown once it is over."""
        return self.clock() < self.bt_settle_until

    def radio_off(self):
        """Bluetooth is turned off, says airkeysd (it works from a sandbox
        too): no PC can see AirKeys until the user turns it on."""
        return bool(self.daemon) and self.status.get("error") == BT_OFF

    def bt_down(self):
        """bluetoothd is not running while airkeysd is: airkeysd waits for
        it, so a key press or pairing cannot reach any PC. Both must say so,
        the probe (no bluetoothd process) and airkeysd (no adapter), so a
        /proc that hides other users' processes never blocks AirKeys."""
        return self.bt_state == "stopped" and self.status.get("adapter") is None

    def error_text(self):
        """airkeysd's error code in words (as it is, if this app does not know
        it), or None."""
        code = self.status.get("error")
        if not code:
            return None
        key = "err_" + str(code)
        text = self.t(key)
        return str(code) if text == key else text

    def conn_line(self):
        st = self.status
        if not self.daemon:
            # While bluetoothd keeps its input plugin, airkeysd 0.1.x exits
            # and restarts over and over: the setup is what it needs, not
            # the service being "stopped".
            if self.bt_state == "needed":
                return self.t("bt_needed"), RED
            if self.bt_settling():
                return self.t("bt_starting"), YELLOW
            return self.down_text(), RED
        state = st.get("state")
        if state == "connected":
            return self.t("connected", host_name(st.get("host"))), GREEN
        if state == "pairing":
            return self.t("pairing"), PURPLE
        if state == "connecting":
            # (A remembered device that connects by itself need not be the last one.)
            names = [dev["name"] for dev in self.devices() if dev["state"] == "connecting"]
            return self.t("connecting", (names or [host_name(st.get("last_host"))])[0]), YELLOW
        if self.bt_state == "needed":
            return self.t("bt_needed"), RED
        # (After restarting the chip, airkeysd has no adapter for a moment.)
        if ((st.get("error") in (HID_BUSY, BT_STUCK) or self.bt_down() or st.get("adapter") is None)
                and self.bt_settling()):
            return self.t("bt_starting"), YELLOW    # not set up again yet
        if self.bt_down():
            # bluetoothd crashed or was stopped; airkeysd sets itself up
            # again when it is back. Until then it reports no error code.
            return self.t("no_service"), RED
        if self.chip_job is not None:
            return self.t("chip_working"), YELLOW   # the automatic restart
        if self.chip_stuck() or self.chip_lost():
            return self.t("err_bt_stuck"), RED      # what to do is on the line below (chip_hint)
        if st.get("error"):
            return self.error_text(), RED
        if self.let_go():
            return self.t("disconnected"), MUTED    # what the keys do is on the line below
        if st.get("last_host"):
            return self.t("idle_known"), YELLOW
        return self.t("idle_new"), MUTED

    def render(self):
        im = Image.new("RGB", (W, H), BG)
        d = ImageDraw.Draw(im)
        # header: the title on the left (drawn last, in the room the right
        # side leaves), the battery, microphone, CAPS and update badge on the right
        crumb, title = self.menu_title()
        right = W - 10
        if self.battery is not None:
            txt = "%d%%" % self.battery
            tw = d.textlength(txt, font=self.f_small)
            d.text((right - tw, 9), txt, font=self.f_small, fill=MUTED)
            right -= tw + 8
        mic = self.mic_badge()
        if mic:
            self.draw_mic(d, right - 12, mic)
            right -= 18
        if self.status.get("leds", 0) & 0x02:
            txt = self.t("caps")
            tw = d.textlength(txt, font=self.f_small)
            d.rounded_rectangle((right - tw - 8, 6, right, 22), radius=4, fill=YELLOW)
            d.text((right - tw - 4, 8), txt, font=self.f_small, fill=BG)
            right -= tw + 16
        badge = bool(self.upd_offer) and self.screen != "update"
        # A page's name is short; a device's can be any length, and must
        # leave room for the badge (at worst "↑ 0…").
        room = right - 8 - 10
        if badge:
            room -= d.textlength(self.t("upd_badge", "0…"), font=self.f_small) + 8
        title = fit_text(d, title, self.f_title, room)
        title_w = d.textlength(title, font=self.f_title)
        if badge:
            # "↑ 0.2.1": a newer AirKeys is on offer (menu > Update to...).
            # Never over the title (the page's name, at least), whatever the
            # version's length.
            txt = fit_text(d, self.t("upd_badge", self.upd_offer["version"]), self.f_small,
                           right - 8 - (10 + title_w + 8))
            tw = d.textlength(txt, font=self.f_small)
            d.rounded_rectangle((right - tw - 8, 6, right, 22), radius=4, fill=GREEN)
            d.text((right - tw - 4, 8), txt, font=self.f_small, fill=BG)
            right -= tw + 8
        # On a menu page, where it is: "Menu › Mouse". When the right side
        # leaves no room for the whole path, the page's name alone.
        x = 10
        if crumb and x + d.textlength(crumb + title, font=self.f_title) + 8 <= right:
            d.text((x, 6), crumb, font=self.f_title, fill=MUTED)
            x += d.textlength(crumb, font=self.f_title)
        d.text((x, 6), fit_text(d, title, self.f_title, max(0, right - 8 - x)), font=self.f_title,
               fill=FG)
        d.line((0, 28, W, 28), fill=RULE)

        if self.screen == "menu":
            self.render_menu(d)
        elif self.screen == "pair_os":
            self.render_pair_os(d)
        elif self.screen == "pair_kb":
            self.render_pair_kb(d)
        elif self.screen == "pair":
            self.render_pair(d)
        elif self.screen == "setup":
            self.render_setup(d)
        elif self.screen == "update":
            self.render_update(d)
        elif self.screen == "coex_info":
            self.render_coex_info(d)
        elif self.screen in VOICE_SCREENS:
            self.render_voice_screen(d)
        else:
            self.render_main(d)
        return im

    def menu_title(self):
        """(crumb, title) of the header: on a menu page (the voice dictation
        page too) "Menu › " and the page's name, on a device's page
        "Devices › " and the device's, else ("", APP_NAME)."""
        if self.screen == "voice_menu":
            page = "voice"
        elif self.screen == "menu":
            page = self.menu_page()
        else:
            page = None
        if page is None:
            return "", APP_NAME
        dev = self.row_device(page)[1]
        if dev is not None:
            return self.t("crumb", self.t("m_connection")) + " ", dev["name"]
        return self.t("crumb", self.t("menu")) + " ", self.t("m_" + page)

    def render_main(self, d):
        if self.mode == "voice":
            self.render_dictation(d)
            return
        text, colour = self.conn_line()
        d.ellipse((10, 39, 20, 49), fill=colour)
        # By width, not characters: PC names can be long.
        d.text((28, 35), fit_text(d, text, self.f_text, W - 38), font=self.f_text, fill=colour)

        mouse = self.mode == "mouse"
        label = self.t("mouse") if mouse else self.t("keyboard")
        d.rounded_rectangle((10, 58, W - 10, 104), radius=8, fill=ROW)
        d.text((22, 62), label, font=self.f_big, fill=BLUE if mouse else FG)
        if mouse:
            if not self.pointer:
                sub = self.t("no_imu")
            else:
                sub = self.t("motion_" + self.settings["motion"])
            d.text((W - 16 - d.textlength(sub[:26], font=self.f_small), 86), sub[:26],
                   font=self.f_small, fill=MUTED)
        else:
            lay = self.t("lay_" + self.settings["layout"])
            d.text((W - 16 - d.textlength(lay, font=self.f_small), 86), lay, font=self.f_small, fill=MUTED)
            system = self.current_system()
            if system:          # the PC's system, on its own line above the layout
                name = self.t("sys_" + system)
                d.text((W - 16 - d.textlength(name, font=self.f_small), 66), name,
                       font=self.f_small, fill=MUTED)

        # A long toast (why a device did not connect, and what to do) takes
        # two lines, the second one in the place of the first hint below.
        toast = self.wrap_text(d, self.toast, self.f_bold, W - 22)
        let_go = self.let_go()
        hint = None if toast else self.t("let_go_hint") if let_go else self.chip_hint()
        if toast:
            for i, line in enumerate(toast):
                d.text((12, 112 + i * 17), line, font=self.f_bold, fill=YELLOW)
        elif hint:
            # What to do about the chip (the status line says what is wrong),
            # or what the keys do now that the device was let go of.
            d.text((12, 112), hint, font=self.f_bold, fill=FG)
        elif not mouse and self.typed:
            d.text((12, 112), self.typed, font=self.f_mono, fill=MUTED)
        if mouse:
            if not let_go:              # (else there is nothing to point at)
                if len(toast) < 2:
                    d.text((10, 132), self.t("hint_mouse"), font=self.f_small, fill=FAINT)
                d.text((10, 149), self.t("hint_mouse2"), font=self.f_small, fill=FAINT)
        else:
            # The menu's line is the same with or without dictation (every
            # shortcut spelled out: "Esc menu" alone read as a plain Esc).
            if self.voice_lang() and len(toast) < 2 and not let_go:
                d.text((10, 132), self.t("hint_kb_voice"), font=self.f_small, fill=FAINT)
            d.text((10, 149), self.t("hint_kb"), font=self.f_small, fill=FAINT)

    def render_menu(self, d):
        """The menu (any page), or the voice submenu (the same look)."""
        voice_menu = self.screen == "voice_menu"
        items = self.voice_menu_items() if voice_menu else self.menu_items()
        index = self.vmenu_index(items) if voice_menu else self.menu_index
        # Up to MENU_ROWS rows, the selected one third from the top while the
        # list scrolls. A shorter page (PC keyboard has one row) shows what
        # it has: never a row twice. A toast of two lines takes the last
        # row's place while it is up.
        toast = self.wrap_text(d, self.toast, self.f_bold, W - 20)
        rows = MENU_ROWS - (1 if len(toast) > 1 else 0)
        visible = min(rows, len(items))
        top = max(0, min(index - 2, len(items) - visible))
        if len(items) > rows:
            # More rows than show: a thin bar at the right edge says where
            # this part of the list is (nothing used to say there was more).
            y0, y1 = 33, 147 - 23 * (MENU_ROWS - rows)
            d.rectangle((W - 4, y0, W - 3, y1), fill=RULE)
            d.rectangle((W - 4, y0 + round((y1 - y0) * top / len(items)), W - 3,
                         y0 + round((y1 - y0) * (top + visible) / len(items))), fill=MUTED)
        y = 34
        for i in range(top, top + visible):
            key, label, value = items[i]
            sel = i == index
            if sel:
                d.rounded_rectangle((6, y - 2, W - 6, y + 20), radius=5, fill=ROW)
            kind, dev = (None, None) if voice_menu else self.row_device(key)
            colour = (
                RED if kind in ("exit", "forget") else GREEN if key == "update"
                else YELLOW if (key in ("store", "chip", "download")
                                or (key == "devices" and self.bt_problem()))
                else FG if sel else MUTED)
            font = self.f_bold if sel else self.f_text
            # (fitted: "Update to X" and "AirKeys X is in the Store" carry a
            # version from the catalog, up to MAX_OFFER characters, and a
            # device's name can be long: never over its value)
            right = W - 14
            if not voice_menu and (key in GROUPS or kind == "dev"):
                # "›": → opens its page (a group's, Enter too; a device's,
                # with what else can be done with it: Enter connects).
                right -= d.textlength("›", font=self.f_text)
                d.text((right, y), "›", font=self.f_text, fill=BLUE if sel else MUTED)
                right -= 8
            room = right - 14
            if dev is not None and value:
                room -= d.textlength(value, font=self.f_text) + 12
            d.text((14, y), fit_text(d, label, font, room), font=font, fill=colour)
            if value:
                # ←→ change it ("PC system" only with a PC to change; not the
                # "…" of a check by hand, which is not a value to pick)
                if voice_menu:
                    cyclable = key in VOICE_CYCLABLE
                else:
                    cyclable = ((key in CHOICES or key in CYCLABLE) and value != CHECKING
                                and (key != "system" or self.pc_known()))
                txt = ("‹ %s ›" % value) if sel and cyclable else value
                fill = BLUE if sel else MUTED
                if dev is not None:         # (the colours of the main screen's status line)
                    fill = GREEN if dev["state"] == "connected" else YELLOW
                d.text((right - d.textlength(txt, font=self.f_text), y), txt, font=self.f_text,
                       fill=fill)
            y += 23
        if toast:           # e.g. "Bluetooth ready" after the setup
            for i, line in enumerate(toast):
                d.text((10, 150 - 17 * (len(toast) - 1 - i)), line, font=self.f_bold, fill=YELLOW)
        else:
            footer = self.voice_menu_footer if voice_menu else self.menu_footer
            text, colour = footer(d, items[index][0])
            d.text((10, 152), text, font=self.f_small, fill=colour)

    def render_pair_os(self, d):
        self.render_choice(d, "os_q", ["sys_" + system for system in SYSTEM_CHOICES],
                           self.pair_os_index, "os_note",
                           "os_hint_next" if self.ask_layout() else "os_hint")

    def render_pair_kb(self, d):
        phone = SYSTEM_CHOICES[self.pair_os_index] == "android"
        self.render_choice(d, "kb_q_phone" if phone else "kb_q",
                           ["lay_" + layout for layout in CHOICES["layout"]],
                           self.pair_kb_index, "kb_note", "os_hint")

    def render_choice(self, d, question, answers, index, note, hint):
        """One of the questions before pairing (i18n keys), an answer selected."""
        d.text((10, 33), self.t("m_pair"), font=self.f_bold, fill=PURPLE)
        d.text((10, 56), self.t(question), font=self.f_text, fill=FG)
        # (Three answers only just fit between the question and the note.)
        top, step, gap = (76, 19, 1) if len(answers) > 2 else (82, 23, 2)
        for i, answer in enumerate(answers):
            y = top + i * step
            sel = i == index
            if sel:
                d.rounded_rectangle((6, y - gap, W - 6, y + step - 1 - gap), radius=5, fill=ROW)
            d.text((14, y), self.t(answer), font=self.f_bold if sel else self.f_text,
                   fill=FG if sel else MUTED)
        d.text((10, 132), self.t(note), font=self.f_small, fill=MUTED)
        d.text((10, 150), self.t(hint), font=self.f_small, fill=FAINT)

    def render_pair(self, d):
        info = self.pair_info()
        if info:
            self.render_pair_stage(d, *info)
        else:
            system = self.pair_system
            d.text((10, 33), self.t("pair_title", self.t("sys_" + system)), font=self.f_bold,
                   fill=PURPLE)
            for i in range(3):
                d.text((10, 54 + i * 18), self.t("pair_%s_%d" % (system, i + 1)), font=self.f_text,
                       fill=FG)
            # (A PC that has it listed connects that old entry instead of
            # pairing, and nothing would change here.)
            d.text((10, 111), self.t("pair_again_phone" if system == "android" else "pair_again"),
                   font=self.f_small, fill=MUTED)
        passkey = self.status.get("passkey")
        if passkey:
            d.text((10, 129), self.t("pair_code", passkey), font=self.f_bold, fill=YELLOW)
        left = max(0, PAIR_SECONDS - int(time.monotonic() - self.pair_started))
        d.text((10, 150), self.t("pair_left", left), font=self.f_small, fill=FAINT)

    def render_pair_stage(self, d, stage, name):
        """How far the new device is, and what to do, in place of the steps."""
        colour, title, body, note = PAIR_STAGES[stage]
        y = 33
        for text, font, fill, step in (
                (self.t(title, name), self.f_bold, colour, 17),
                (self.t(body), self.f_text, FG, 17),
                (self.t(note) if note else "", self.f_small, MUTED, 14)):
            for line in self.wrap_text(d, text, font, W - 20, 3):
                d.text((10, y), line, font=font, fill=fill)
                y += step
            y += 4

    def render_password(self, d, line, msg):
        """sudo's password step (the Bluetooth setup's and an update's)."""
        room = W - 20 - d.textlength(self.t("pw_title", ""), font=self.f_bold)
        name = fit_text(d, user_name(), self.f_bold, room)
        d.text((10, 33), self.t("pw_title", name), font=self.f_bold, fill=YELLOW)
        d.text((10, 56), fit_text(d, line, self.f_text, W - 20), font=self.f_text, fill=FG)
        d.rounded_rectangle((10, 80, W - 10, 106), radius=6, fill=ROW)
        dots = "\u2022" * min(len(self.password), 24) + "_"
        d.text((20, 85), dots, font=self.f_mono, fill=FG)
        if msg:
            d.text((10, 116), self.t(msg), font=self.f_bold, fill=RED)
        d.text((10, 150), self.t("pw_hint"), font=self.f_small, fill=FAINT)

    def render_setup(self, d):
        enable = self.setup_action == "enable"
        step = self.setup_step
        if step == "password":
            self.render_password(d, self.t("pw_1"), self.setup_msg)
            return
        if step == "manual":
            self.render_manual(d)
            return
        if self.setup_action == btsetup.RESET:
            self.render_chip(d, step)
            return
        if self.setup_action in btsetup.COEX_ACTIONS:
            self.render_coex(d, step)
            return
        d.text((10, 33), self.t("setup_title" if enable else "restore_title"),
               font=self.f_bold, fill=YELLOW)
        if step == "working":
            d.text((10, 70), self.t("working"), font=self.f_text, fill=FG)
        elif step == "error":
            d.text((10, 56), self.t(self.setup_msg), font=self.f_text, fill=RED)
            if self.setup_msg == "e_overridden":     # the command would not help
                hint, cmd = self.t("see"), "systemctl cat bluetooth"
            else:
                hint, cmd = self.t("manual"), "sudo airkeys-zero-bluetooth " + self.setup_action
            d.text((10, 82), hint, font=self.f_text, fill=FG)
            d.text((10, 104), cmd, font=self.f_mono, fill=BLUE)
            d.text((10, 150), self.t("back_hint"), font=self.f_small, fill=FAINT)
        else:
            prefix = "setup_" if enable else "restore_"
            for i in range(4):
                d.text((10, 54 + i * 21), self.t(prefix + str(i + 1)), font=self.f_text, fill=FG)
            d.text((10, 150), self.t(prefix + "hint"), font=self.f_small, fill=FAINT)

    def render_manual(self, d):
        """In a sandbox (self.confined): the one command to type in a
        terminal, at once. setup_tick goes on when it has been typed."""
        action = self.setup_action
        if self.setup_service():
            title, lines = "no_daemon", ("svc_1", "svc_2", "man_svc")
        elif action == "enable":
            title, lines = "setup_title", ("setup_1", "setup_2", "man_setup")
        else:
            title = {"disable": "restore_title", btsetup.COEX_ON: "m_coex",
                     btsetup.COEX_OFF: "uncoex_title"}[action]
            lines = ("man_1", "man_2")
        d.text((10, 33), self.t(title), font=self.f_bold, fill=YELLOW)
        y = 54
        for key in lines:
            d.text((10, y), self.t(key), font=self.f_text, fill=FG)
            y += 17
        d.text((10, y + 4), "sudo airkeys-zero-bluetooth " + action, font=self.f_mono, fill=BLUE)
        if action not in btsetup.COEX_ACTIONS:
            d.text((10, y + 24), self.t("man_back"), font=self.f_text, fill=FG)
        d.text((10, 150), self.t("man_hint"), font=self.f_small, fill=FAINT)

    def render_chip(self, d, step):
        """Restarting the Bluetooth chip: working, or why it failed. (No ask
        step: the Enter on "Enter: restart the chip" was the ask.) The manual
        command is not shown: restarting the CardputerZero is the simpler way
        out, and it always works. After CHIP_MAX_FAILS failures that is all
        the screen suggests."""
        d.text((10, 33), self.t("chip_title"), font=self.f_bold, fill=YELLOW)
        if step == "error":
            d.text((10, 56), self.t(self.setup_msg), font=self.f_text, fill=RED)
            if self.setup_msg == "e_not_uart":
                pass                                # it already says so
            elif self.chip_fails >= CHIP_MAX_FAILS:
                d.text((10, 82), self.t("e_not_uart"), font=self.f_bold, fill=FG)
            else:
                d.text((10, 82), self.t("chip_reboot_hint"), font=self.f_text, fill=FG)
            d.text((10, 150), self.t("back_hint"), font=self.f_small, fill=FAINT)
        else:
            d.text((10, 70), self.t("chip_working"), font=self.f_text, fill=FG)
            d.text((10, 92), self.t("chip_wait"), font=self.f_text, fill=MUTED)

    def render_coex(self, d, step):
        """Turning coexistence off (asked first) or on again (no ask: on is
        the default): working, or why it failed, with the command to do it
        by hand where that can help."""
        on = self.setup_action == btsetup.COEX_ON
        if step == "ask" and not on:
            d.text((10, 33), self.t("uncoex_title"), font=self.f_bold, fill=YELLOW)
            for i in range(4):
                d.text((10, 54 + i * 21), self.t("uncoex_%d" % (i + 1)), font=self.f_text, fill=FG)
            d.text((10, 150), self.t("uncoex_hint"), font=self.f_small, fill=FAINT)
            return
        d.text((10, 33), self.t("m_coex"), font=self.f_bold, fill=YELLOW)
        if step == "error":
            d.text((10, 56), self.t(self.setup_msg), font=self.f_text, fill=RED)
            if self.setup_msg != "e_coex_unsupported":     # nothing to do by hand there
                d.text((10, 82), self.t("manual"), font=self.f_text, fill=FG)
                d.text((10, 104), "sudo airkeys-zero-bluetooth " + self.setup_action,
                       font=self.f_mono, fill=BLUE)
            if on:
                d.text((10, 126), self.t("coex_keeps"), font=self.f_text, fill=MUTED)
            d.text((10, 150), self.t("back_hint"), font=self.f_small, fill=FAINT)
        else:
            d.text((10, 70), self.t("coex_working" if on else "coex_off_working"),
                   font=self.f_text, fill=FG)

    def render_coex_info(self, d):
        """Once: AirKeys turned coexistence on (what it does, what it costs,
        where to turn it off)."""
        d.text((10, 33), self.t("coex_info_title"), font=self.f_bold, fill=GREEN)
        for i in range(4):
            d.text((10, 54 + i * 21), self.t("coex_info_%d" % (i + 1)), font=self.f_text, fill=FG)
        d.text((10, 150), self.t("coex_info_hint"), font=self.f_small, fill=FAINT)

    # ------------------------------------------------- voice dictation screens
    def voice_status(self):
        """(text, colour) of the dictation screen's status line. Red while
        the microphone is open (also while the model loads: it records from
        the start)."""
        state, worker = self.vstate, self.worker
        st = self.status
        if state == "pausing":
            return self.t("v_st_back" if self.vdesk_wait is not None else "v_st_pausing"), YELLOW
        if state == "waitpc":
            return self.t("connecting", host_name(st.get("host") or st.get("last_host"))), YELLOW
        if state == "paused_pc":
            return self.t("v_st_paused"), YELLOW
        if state == "stopping":
            return self.t("v_st_typing" if self.typer.busy else "v_st_finishing"), BLUE
        if worker is None or not worker.loaded:
            since = worker.started_at if worker is not None else self.clock()
            return self.t("v_st_loading", max(0, int(self.clock() - since))), RED
        text = self.t("v_st_listening", self.model_name(worker.lang))
        if self.several_pcs():
            text += " · " + host_name(st.get("host"))     # where the text goes
        return text, RED

    def voice_info(self, now):
        """(text, colour) of the dictation screen's info line, or None:
        what matters most first."""
        worker, t = self.worker, self.t
        if self.verror:
            return t(self.verror), RED
        if self.vstate == "active" and worker is not None and worker.loaded and worker.mic:
            left = VOICE_CAP - (now - self.vsession_at)
            if left <= VOICE_CAP_COUNTDOWN:
                return t("v_i_cap", max(1, int(left + 0.999))), YELLOW
            left = VOICE_SILENCE - (now - self.vheard_at)
            if left <= VOICE_COUNTDOWN:
                return t("v_i_quiet", max(1, int(left + 0.999))), YELLOW
        if worker is not None and worker.behind(now) is not None:
            return t(VOICE_SLOW_TEXTS.get(worker.engine, "v_i_slow")), YELLOW
        if self.vuntyped:
            text = " ".join(shown for _, _, shown, _ in self.vuntyped)
            return t("v_i_untyped", text), MUTED
        if self.vcut:
            return t("v_i_cut"), YELLOW
        if self.vnote and now < self.vnote[1]:
            return t(self.vnote[0]), YELLOW
        if self.vlost:
            return t("v_i_lost"), YELLOW
        if self.desk.state == "paused":
            return t("v_i_desk_x" if self.desk.extra_paused else "v_i_desk"), MUTED
        if self.vtight == "hdmi":
            return t("v_i_hdmi"), YELLOW
        if self.vtight == "remote":
            return t("v_i_remote"), YELLOW
        if self.vtight == "tight":
            return t("v_i_tight"), YELLOW
        if self.settings["layout"] == "us" and self.voice_lang() == "es":
            return t("v_i_us"), MUTED
        return None

    def voice_hint(self):
        worker = self.worker
        if self.vstate == "paused_pc":
            return "v_h_paused"
        if self.vstate == "stopping" and self.typer.busy:
            return "v_h_typing"
        if self.vstate in ("pausing", "waitpc") or worker is None or not worker.loaded:
            return "upd_cancel_hint"        # "Esc cancel"
        return "v_h_toggle"

    def render_dictation(self, d):
        """The main screen while dictating: status and level meter, the text
        (last phrase typed, in white, and what is being heard, in grey), an
        info line and the keys."""
        now = self.clock()
        text, colour = self.voice_status()
        d.ellipse((10, 39, 20, 49), fill=colour)
        d.text((28, 35), fit_text(d, text, self.f_text, 212), font=self.f_text, fill=colour)
        worker = self.worker
        if worker is not None and worker.mic:
            # The worker's level as it is: measured after its gain (what
            # the recognizer hears), one bar per 6 dB.
            for i in range(8):
                x, h = 248 + i * 8, 3 + i
                lit = worker.level > i
                d.rectangle((x, 49 - h, x + 5, 49), fill=(GREEN if i < 6 else YELLOW) if lit else ROW)
        d.rounded_rectangle((10, 56, W - 10, 112), radius=8, fill=ROW)
        # What is being heard, with the brand names put right: a name heard
        # as a swear word is never shown.
        heard = dictation.screen_text(self.vpartial)
        words = [(w, FG) for w in self.vlast.split()] + [(w, MUTED) for w in heard.split()]
        if words:
            lines = self.wrap_words(d, words, self.f_text, W - 36)[-3:]
            for i, line in enumerate(lines):
                x = 18
                for word, fill in line:
                    d.text((x, 60 + i * 17), word, font=self.f_text, fill=fill)
                    x += d.textlength(word + " ", font=self.f_text)
        elif self.vstate == "active":
            loading = worker is None or not worker.loaded
            d.text((18, 63), self.t("v_ph_loading" if loading else "v_ph"), font=self.f_text,
                   fill=MUTED)
            d.text((18, 84), self.t("v_ph_keys"), font=self.f_text, fill=FAINT)
        if self.toast:
            d.text((12, 120), fit_text(d, self.toast, self.f_bold, W - 22), font=self.f_bold,
                   fill=YELLOW)
        else:
            info = self.voice_info(now)
            if info:
                d.text((10, 122), fit_text(d, info[0], self.f_small, W - 20), font=self.f_small,
                       fill=info[1])
        d.text((10, 149), self.t(self.voice_hint()), font=self.f_small, fill=FAINT)

    @staticmethod
    def wrap_words(d, words, font, width):
        """[(word, colour)] in lines of at most `width` px."""
        lines, line, used = [], [], 0
        space = d.textlength(" ", font=font)
        for word, fill in words:
            w = d.textlength(word, font=font)
            if w > width:
                word = fit_text(d, word, font, width)
                w = width
            if line and used + space + w > width:
                lines.append(line)
                line, used = [], 0
            used += (space if line else 0) + w
            line.append((word, fill))
        if line:
            lines.append(line)
        return lines

    def wrap_text(self, d, text, font, width, limit=2):
        """text in at most `limit` lines of `width` px ([] without text), the
        last one shortened if there is more."""
        words = text.split()
        if words and d.textlength(" ".join(words), font=font) <= width:
            return [" ".join(words)]        # (word by word it may measure a pixel more)
        lines = [" ".join(word for word, _ in line) for line in
                 self.wrap_words(d, [(word, None) for word in words], font, width)]
        if len(lines) > limit:
            lines[limit - 1:] = [fit_text(d, " ".join(lines[limit - 1:]), font, width)]
        return lines

    def render_voice_screen(self, d):
        screen = self.screen
        if screen == "voice_menu":
            self.render_menu(d)
        elif screen == "voice_pw":
            self.render_password(d, self.t("v_pw_1"), self.vpw_msg)
        elif screen == "voice_dl":
            self.render_voice_dl(d)
        else:
            title, colour, lines, hint = self.voice_screen_texts()
            d.text((10, 33), fit_text(d, title, self.f_bold, W - 20), font=self.f_bold, fill=colour)
            step = 21 if len(lines) <= 4 else 19
            for i, (line, fill) in enumerate(lines):
                d.text((10, 54 + i * step), fit_text(d, line, self.f_text, W - 20),
                       font=self.f_text, fill=fill)
            d.text((10, 150), hint, font=self.f_small, fill=FAINT)

    def voice_screen_texts(self):
        """(title, colour, [(line, colour)], hint) of a voice screen."""
        t, screen = self.t, self.screen
        lang, engine = self.voice_screen_model()
        model = self.voice_model(lang, engine)
        if screen == "voice_intro":
            # The model's size, where it comes from and its licence.
            lines = [t("v_intro_1"), t("v_intro_2"), t("v_intro_3"),
                     t("v_intro_4", self.model_title(lang, engine), model["zip_mb"]),
                     t("v_intro_5", voicemodels.LICENSES[engine])]
            return t("m_voice"), GREEN, [(line, FG) for line in lines], t("v_intro_hint")
        if screen == "voice_help":
            dl = self.voice_lang() or lang
            ex = VOICE_EXAMPLES.get(dl, VOICE_EXAMPLES["en"])
            lines = [t("v_help_1"), t("v_help_2"), t("v_help_3"), t("v_help_4", *ex),
                     t("v_help_5", ex[2])]
            return t("v_m_help"), GREEN, [(line, FG) for line in lines], t("v_help_hint")
        if screen == "voice_ask":
            snap = self.vsnap or {}
            free = int(snap.get("avail", 0))
            need = self.voice_model(self.voice_lang() or lang)["need_mb"]
            tight = self.vlevel == "tight"
            lines = [(t("v_ask_1", free, need), FG),
                     (t("v_ask_2t" if tight else "v_ask_2r"), FG if tight else RED),
                     (t("v_ask_3", voice.DESKTOP_FREES), FG)]
            if PAUSE_CHOICE not in self.hints_shown:
                # Also the pause choice (see voice_screen_key): what Enter
                # stops besides the desktop, and D for the desktop alone.
                lines += [(t("v_ask_4c"), FG), (t("v_ask_5c"), FG)]
                return (t("v_ask_title"), YELLOW, lines,
                        t("v_ask_hint_ct" if tight else "v_ask_hint_cr"))
            if self.settings["voice_extra"] == "on":
                # That other apps' services pause with it ("pause extra"),
                # not named (the README lists them).
                lines += [(t("v_ask_4x"), FG), (t("v_ask_5x"), FG)]
            else:
                lines.append((t("v_ask_4"), FG))
            return (t("v_ask_title"), YELLOW, lines,
                    t("v_ask_hint_t" if tight else "v_ask_hint_r"))
        if screen == "voice_nomem":
            snap = self.vsnap or {}
            need = self.voice_model(self.voice_lang() or lang)["need_mb"]
            why = {"never": ("v_none_2n", "v_none_3n"), "hdmi": ("v_none_2h", "v_none_3h"),
                   "remote": ("v_none_2r", "v_none_3r"),
                   "paused": ("v_none_2", "v_none_3")}.get(self.vnomem, ("v_none_2g", "v_none_3"))
            lines = [(t("v_none_1", int(snap.get("avail", 0)), need), FG),
                     (t(why[0]), FG), (t(why[1]), MUTED)]
            if self.valt is not None:
                # The engine whose model would load here (not switched to:
                # only named, as the lag notice does).
                lines.append((t("v_none_alt", t("v_eng_" + self.valt)), YELLOW))
            return t("v_none_title"), RED, lines, t("back_hint")
        if screen == "voice_choice":
            # What the pause stops (other apps' services, not named: it
            # points to the README's list), and that all of it comes back
            # when AirKeys closes.
            lines = [t("v_choice_%d" % i) for i in range(1, 6)]
            return t("v_choice_title"), YELLOW, [(line, FG) for line in lines], t("v_choice_hint")
        # voice_del
        name = self.model_title(lang, engine)
        lines = [t("v_del_1", model["disk_mb"]), t("v_del_2")]
        return t("v_del_title", name), YELLOW, [(line, FG) for line in lines], t("v_del_hint")

    def voice_screen_model(self):
        """(lang, engine) of the model a voice screen is about."""
        lang = self.vlang if self.vlang in voicemodels.LANGS else "es"
        engine = self.vengine if self.vengine in voicemodels.ENGINES else self.voice_engine()
        return lang, engine

    def render_voice_dl(self, d):
        """The model download, in the style of the update screen: what it
        is and where it comes from (and its licence), the progress, or what
        went wrong."""
        t = self.t
        lang, engine = self.voice_screen_model()
        model = self.voice_model(lang, engine)
        source = t("v_dl_source", voicemodels.LICENSES[engine])
        d.text((10, 33), t("v_dl_title"), font=self.f_bold, fill=YELLOW if self.vdl_err else GREEN)
        if self.vdl_err:
            code = self.vdl_err
            text = (t("e_v_space", model["free_mb"]) if code == "space"
                    else t(VOICE_DL_ERRORS.get(code, "e_v_error")))
            d.text((10, 60), fit_text(d, text, self.f_text, W - 20), font=self.f_text, fill=RED)
            d.text((10, 86), source, font=self.f_small, fill=MUTED)
            d.text((10, 150), t("v_retry_hint"), font=self.f_small, fill=FAINT)
            return
        state = self.vdl.state() if self.vdl is not None else {"phase": "start", "done": 0,
                                                                "total": model["size"]}
        phase, done, total = state["phase"], state["done"], state["total"]
        if phase == "check":
            line, frac = t("upd_ph_verify"), None
        elif phase in ("install", "end"):
            line = t("v_dl_unpack")
            frac = done / total if total else None
        else:
            frac = done / total if total else 0.0
            name = self.model_name(lang)
            if self.settings["lang"] == "en":
                name = name[:1].upper() + name[1:]
            line = t("v_dl_progress", name, int(done / 1e6), model["zip_mb"])
            line += "  %d%%" % int(frac * 100)
        d.text((10, 60), fit_text(d, line, self.f_text, W - 20), font=self.f_text, fill=FG)
        d.rounded_rectangle((10, 86, W - 10, 98), radius=4, fill=ROW)
        if frac is None:
            # Checking: a short block sliding along the bar.
            x = 10 + int((self.clock() * 120) % (W - 60))
            d.rounded_rectangle((x, 86, x + 40, 98), radius=4, fill=GREEN)
        elif frac > 0:
            d.rounded_rectangle((10, 86, max(18, int(10 + (W - 20) * min(1.0, frac))), 98),
                                radius=4, fill=GREEN)
        d.text((10, 106), t("v_dl_once"), font=self.f_text, fill=MUTED)
        d.text((10, 127), source, font=self.f_small, fill=MUTED)
        d.text((10, 150), t("upd_cancel_hint"), font=self.f_small, fill=FAINT)

    def render_update(self, d):
        step, target = self.upd_step, self.upd_target or ""
        if step == "password":
            self.render_password(d, self.t("upd_pw_1", target), self.upd_msg)
        elif step == "ask":
            d.text((10, 33), self.t("upd_title"), font=self.f_bold, fill=GREEN)
            d.text((10, 56), self.t("upd_versions", __version__, target), font=self.f_text, fill=FG)
            for i in range(3):
                d.text((10, 77 + i * 19), self.t("upd_%d" % (i + 1)), font=self.f_text, fill=FG)
            d.text((10, 150), self.t("upd_hint"), font=self.f_small, fill=FAINT)
        elif step == "working":
            d.text((10, 33), self.t("upd_working"), font=self.f_bold, fill=YELLOW)
            now = self.clock()
            phase, pct = self.upd_phase, self.upd_pct
            text = self.t("upd_ph_" + phase, target)
            if pct is not None and phase in ("download", "install"):
                text += "  %d%%" % pct          # the phase's own percentage
            d.text((10, 60), fit_text(d, text, self.f_text, W - 20), font=self.f_text, fill=FG)
            # The whole update's bar (updater.Progress: it always moves, and
            # never back), its percentage at its right.
            overall = self.upd_progress.value(now)
            label = "%d%%" % int(overall)
            end = W - 52
            d.rounded_rectangle((10, 86, end, 98), radius=4, fill=ROW)
            if overall > 0:
                d.rounded_rectangle((10, 86, max(18, int(10 + (end - 10) * overall / 100)), 98),
                                    radius=4, fill=GREEN)
            d.text((W - 10 - d.textlength(label, font=self.f_text), 85), label,
                   font=self.f_text, fill=FG)
            d.text((10, 110), self.t("upd_keep_on"), font=self.f_text, fill=MUTED)
            if self.exit_after_update:
                hint = "upd_closing"
            elif self.upd_cancellable():
                hint = "upd_cancel_hint"
            elif self.upd_progress.slow(now, CLOCK_SLACK):
                hint = "upd_slow"
            else:
                hint = "upd_wait_hint"
            d.text((10, 150), self.t(hint), font=self.f_small, fill=FAINT)
        elif step == "error":
            d.text((10, 33), self.t("upd_title"), font=self.f_bold, fill=YELLOW)
            d.text((10, 56), self.t(self.upd_msg), font=self.f_text, fill=RED)
            if self.upd_hint:
                d.text((10, 82), self.t(self.upd_hint), font=self.f_text, fill=FG)
            d.text((10, 150), self.t("back_hint"), font=self.f_small, fill=FAINT)
        else:           # done, but the new version could not be started from here
            d.text((10, 33), self.t("upd_title"), font=self.f_bold, fill=GREEN)
            d.text((10, 56), fit_text(d, self.t("upd_reopen", target), self.f_text, W - 20),
                   font=self.f_text, fill=GREEN)
            d.text((10, 150), self.t("upd_exit_hint"), font=self.f_small, fill=FAINT)

    # -------------------------------------------------------------- main
    def grab_keyboard(self, kbd, fb):
        """Take the keyboard for ourselves. Another program may hold it for a
        moment (the launcher while it hands over): retry for 2 s, then give up
        with a message instead of crashing."""
        deadline = time.monotonic() + 2.0
        while True:
            try:
                fcntl.ioctl(kbd, EVIOCGRAB, 1)
                return True
            except OSError as e:
                if time.monotonic() > deadline:
                    log("keyboard grab:", e)
                    im = Image.new("RGB", (W, H), BG)
                    d = ImageDraw.Draw(im)
                    d.text((10, 6), APP_NAME, font=self.f_title, fill=FG)
                    d.text((10, 60), self.t("kbd_busy"), font=self.f_bold, fill=RED)
                    fb.draw(im)
                    time.sleep(3)
                    return False
                time.sleep(0.1)

    def loop_gap(self, gap, now):
        """The main loop turned again after `gap` s. Under Gh0st OS's shell
        STOPPED_GAP or more means that AirKeys was stopped and is in front
        again: the time away is not time without input, or the screen would
        go out just as the user comes back. (Elsewhere nothing stops an app,
        and a slow turn says nothing about the user.)"""
        if gap >= STOPPED_GAP and os.environ.get(SHELL_FD_ENV):
            self.note_activity(now)
            self.dirty = True

    def loop_timeout(self):
        """How long the main loop may wait for a key or the daemon (s)."""
        # A delayed button release (mouse_button) only waits in mouse mode,
        # and leaving mouse mode sends it at once: release_due is a safety
        # net, so that it is never sent late.
        busy = (self.mode == "mouse" or self.screen == "pair" or bool(self.release_due)
                or self.esc_down_at is not None)        # the Esc hold's toast and exit on time
        # The update's progress needs no 100 Hz loop (dpkg needs the CPU);
        # its job's end is picked up within FRAME_MIN. The same for the voice
        # worker (its events wake select() anyway), the desktop pause while
        # it starts or ends, and a model download.
        working = ((self.screen == "update" and self.upd_step == "working")
                   or self.voice_busy())
        return TICK if busy else FRAME_MIN if working else 0.25

    def start_screen(self):
        """At start: the Bluetooth setup if it is needed (airkeysd, if it is
        there, says so in a moment: see first_status), otherwise the one-time
        coexistence info if it is due, otherwise the main screen. Right after
        an update, "Updated to X" too."""
        self.refresh_bt()
        self.refresh_coex()
        if self.bt_state == "needed":
            self.open_setup("enable")
        elif self.coex_info_due():
            self.open_coex_info()
        if self.updated and self.screen == "coex_info":
            # (The update that turns coexistence on: said once the info
            # screen, which draws no toasts, is closed.)
            self.add_notice("upd_done", "upd_done", __version__)
        elif self.updated:
            self.say(self.t("upd_done", __version__), 5)

    def first_status(self):
        """airkeysd's first status: what start_screen could not know. Only
        airkeysd can say that the Bluetooth setup is missing; and with no PC
        paired yet, the menu opens on "Pair"."""
        st = self.status
        if self.bt_state == "needed" and self.screen in ("main", "coex_info"):
            self.open_setup("enable")
        elif (self.screen == "main" and not st.get("last_host")
                and st.get("state") != "connected"):
            self.open_menu("pair")

    def run(self):
        os.makedirs(CONFIG_DIR, exist_ok=True)
        # One instance per user, whatever config directory it uses.
        run_dir = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
        lock = open(os.path.join(run_dir, "airkeys-zero-%d.lock" % os.getuid()), "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            log("AirKeys Zero is already running")
            return
        fb = Framebuffer()
        kbd = open_keyboard()
        if not self.grab_keyboard(kbd, fb):
            os.close(kbd)
            fb.close()
            return
        self.fb, self.kbd = fb, kbd
        signal.signal(signal.SIGTERM, lambda *_: self.on_term())
        signal.signal(signal.SIGINT, lambda *_: self.on_term())
        # Drop keys queued while the launcher was in front (e.g. the Enter that opened us).
        try:
            while os.read(kbd, EVENT.size * 64):
                pass
        except BlockingIOError:
            pass
        shell_awake()
        self.ensure_daemon()
        self.start_screen()
        if self.daemon:
            self.command("status")
        elif self.confined and not self.bt_saved():
            self.open_setup("enable")       # never set up here: the one command, at once
        last = time.monotonic()
        self.backlight.activity(last)      # the screen-off timer starts now
        first_status_checked = False
        try:
            while self.running:
                self.ensure_daemon()
                fds = [kbd] + ([self.daemon] if self.daemon else [])
                if self.worker is not None:
                    fds += self.worker.fds()        # its events (and stderr)
                # Wait for writability only while messages are queued.
                wfds = [self.daemon] if self.daemon and self.outbox else []
                ready, writable, _ = select.select(fds, wfds, [], self.loop_timeout())
                if self.daemon and self.daemon in writable:
                    self.flush_daemon()
                if kbd in ready:
                    try:
                        data = os.read(kbd, EVENT.size * 64)
                    except BlockingIOError:
                        data = b""
                    for off in range(0, len(data) - EVENT.size + 1, EVENT.size):
                        _, _, kind, code, value = EVENT.unpack_from(data, off)
                        if kind == EV_KEY:
                            self.handle_key(code, value)
                if self.daemon and self.daemon in ready:
                    self.read_daemon()
                    if not first_status_checked and self.status:
                        first_status_checked = True
                        self.first_status()
                now = time.monotonic()
                self.loop_gap(now - last, now)
                self.tick(min(now - last, 0.05))
                last = now
                # Nothing is drawn while the backlight is off; dirty stays set
                # so the screen is brought up to date when it wakes.
                frame = VOICE_FRAME if self.mode == "voice" else FRAME_MIN
                if self.dirty and not self.backlight.dark and now - self.last_frame >= frame:
                    self.dirty = False
                    self.last_frame = now
                    fb.draw(self.render())
        finally:
            self.stop_sudo()                # never leave a sudo prompt running behind us
            self.voice_close()              # no worker, microphone or desktop pause left
            self.backlight.restore()        # never leave the screen dark
            if self.screen == "pair":
                self.leave_pair()           # never leave the daemon discoverable
            self.release_to_pc()
            self.close_daemon()
            try:
                fcntl.ioctl(kbd, EVIOCGRAB, 0)
            except OSError:
                pass
            os.close(kbd)
            self.fb = self.kbd = None
            fb.close()          # APPLaunch redraws itself when we exit
            self.close_imu()
            lock.close()        # (closed on exec anyway: the new version locks again)

    def stop_sudo(self, wait=2.0):
        """On exit: an install job whose helper has not started yet (sudo
        still checking the password) is stopped. One that started is left
        alone: it finishes by itself."""
        task = self.upd_task
        if self.upd_task_kind != "install" or self.upd_started or self.upd_cancel is None:
            return
        self.upd_cancel.set()
        deadline = time.monotonic() + wait
        while not task.done and time.monotonic() < deadline:
            time.sleep(0.05)


def main():
    a = App()
    a.run()
    if a.restart_env is not None:       # updated: become the new version
        updater.reexec(a.restart_env)


if __name__ == "__main__":
    main()
