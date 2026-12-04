"""AirKeys Zero screen app (launched from APPLaunch, runs as the desktop user).

Owns the LCD and the built-in keyboard while open: keys are turned into HID
reports and sent to airkeysd, which forwards them to the paired PC.

Hotkeys (any mode):  Ctrl+Alt+M  keyboard <-> mouse
                     Ctrl+Alt+Esc  menu (pairing, settings, exit)
On the menu:         Esc held 3 s  exit (a tap closes the menu)

The first time, bluetoothd usually still has its "input" plugin, which keeps
PCs from connecting to AirKeys: the app explains this and, only if the user
agrees, applies the change through sudo (see btsetup.py).

WiFi/Bluetooth coexistence is on by default: a small service keeps it on
(see btcoex.py). The app says so once, and its menu row turns it off (and on
again) through the same sudo helper.

While open it also checks, at most once a day, whether the CardputerZero
Store has a newer AirKeys, and can install it when the user asks (see
updater.py). Every airkeys module is imported at start-up: an update replaces
the files under the running app, which then re-executes itself.
"""

import array
import ctypes
import fcntl
import json
import mmap
import os
import select
import signal
import struct
import sys
import threading
import time

from PIL import Image, ImageDraw, ImageFont

from . import APP_NAME, __version__, btcoex, btsetup, ipc, keymap, store, updater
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
DEFAULTS = {"layout": "es" if _LANG == "es" else "us", "motion": "air", "sensitivity": 5,
            "invert": "none", "lang": _LANG, "updates": "auto"}
# Allowed values, in menu order (sensitivity is an int 1..10).
CHOICES = {"motion": ["air", "tilt", "off"], "invert": ["none", "x", "y", "xy"],
           "layout": ["es", "us"], "lang": ["es", "en"], "updates": ["auto", "off"]}
LANG_NAMES = {"es": "Español", "en": "English"}
# The PC's operating system is not a setting: airkeysd stores it per PC (the
# menu row and the pairing chooser only send it to the daemon).
SYSTEM_CHOICES = list(keymap.SYSTEMS)

# Menu rows, in order (see App.menu_items). A row whose (label, value) is None
# is hidden ("update" only shows while a new version is on offer, "store"
# while a newer one is in the Store that only the Store app may install,
# "chip" while the Bluetooth chip is not responding, "coex" on a CardputerZero
# with its own WiFi chip). "pair" is always there; "bt" and "exit" always stay
# the last two.
MENU_KEYS = ("update", "store", "chip", "pair", "connect", "motion", "sensitivity", "invert",
             "layout", "system", "lang", "disconnect", "forget", "updates", "coex", "bt", "exit")
CYCLABLE = ("sensitivity", "system")     # besides CHOICES: ←→ change their value
CHECKING = "…"          # "Check for updates" value while a check by hand runs

# The launcher's settings: its "dark_time" is also our screen-off delay.
LAUNCHER_CONFIG = os.path.expanduser("~/.config/cardputerzero/config.json")
BACKLIGHT = "/sys/class/backlight/backlight/brightness"
DARK_TIME = 30          # seconds, when the launcher has no valid setting

EVENT = struct.Struct("llHHi")
EV_KEY = 1
EVIOCGRAB = 0x40044590

KEY_ESC, KEY_ENTER, KEY_SPACE, KEY_BACKSPACE = 1, 28, 57, 14
KEY_LEFTCTRL, KEY_LEFTALT, KEY_LEFTSHIFT, KEY_RIGHTSHIFT = 29, 56, 42, 54
KEY_M, KEY_Q, KEY_R, KEY_E, KEY_D, KEY_V, KEY_B = 50, 16, 19, 18, 32, 47, 48
KEY_UP, KEY_DOWN, KEY_LEFT, KEY_RIGHT = 103, 108, 105, 106
SHIFT_KEYS = (KEY_LEFTSHIFT, KEY_RIGHTSHIFT)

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
IMU_MAX_FAILS = 20      # failed reads in a row before the IMU counts as gone
IMU_RETRY = 5.0         # seconds between attempts to reopen a lost IMU
NOTICE_SECONDS = 6      # a one-time notice counts as seen after this long on screen
NOTICE_SCREENS = ("main", "menu")   # the screens that draw toasts
BATTERY_MIN = 15        # % below which Update now waits for the charger
# No automatic update check while one of these is open: the user is busy
# there (and an update must not start a second job).
NO_CHECK_SCREENS = ("update", "setup", "pair", "pair_os")
# airkeysd's status "error" while the HID profile or channels are taken, which
# before the Bluetooth setup means bluetoothd's input plugin (daemon.py's
# SETUP_NEEDED; 0.1.x apps translate it too).
HID_BUSY = "hid_busy"
# airkeysd's status "error" while the Bluetooth controller (the chip) answers
# no HCI command (daemon.py's CONTROLLER_STUCK). The app first restarts it by
# itself; when it can't, Enter on the main screen (or the menu's "Restart
# Bluetooth chip") does, through sudo (see App.chip_tick).
BT_STUCK = "bt_stuck"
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


def log(*args):
    print(*args, file=sys.stderr, flush=True)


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
        self.settings = load_settings()
        self.running = True
        self.mode = "keyboard"          # keyboard | mouse
        self.screen = "main"            # main | menu | pair_os | pair | setup | update | coex_info
        self.menu_key = "pair"          # selected menu row, by key (see menu_index)
        self.pair_os_index = 0          # row selected on the pair_os chooser
        self.pair_system = keymap.DEFAULT_SYSTEM    # system of the PC being paired
        self.pair_started = 0.0
        self.pair_seen = False          # daemon reported "pairing" since the pair screen opened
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
        self.bt_state = None            # btsetup.state(): ready | needed | stopped
        self.bt_probe, self.bt_helper = btsetup.state, btsetup.run_helper
        self.bt_saved = btsetup.saved   # the setup is saved (even with Bluetooth stopped)
        # Bluetooth setup screen: enable | disable, or btsetup.RESET (the chip)
        self.setup_action = "enable"
        self.setup_step = "ask"         # ask | password | working | error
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
        if (self.notices and not self.toast and self.screen in NOTICE_SCREENS
                and not self.backlight.dark):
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
                    if self.screen == "pair":
                        self.pair_progress(st.get("state"))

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
            self.say(self.t("no_service"))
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
    # the daemon handled our command), not a success.
    def open_pair_os(self):
        """Ask which system the new PC runs before pairing: airkeysd stores it
        for the PC that pairs. The current (or last) PC's is preselected."""
        self.release_to_pc()
        self.pair_os_index = SYSTEM_CHOICES.index(self.current_system() or keymap.DEFAULT_SYSTEM)
        self.screen = "pair_os"
        self.dirty = True

    def start_pair(self, system=keymap.DEFAULT_SYSTEM):
        self.pair_system = system if system in keymap.SYSTEMS else keymap.DEFAULT_SYSTEM
        self.command("pair", on=True, system=self.pair_system)
        self.screen = "pair"
        self.pair_started = time.monotonic()
        self.pair_seen = False
        self.hint_done("pc_system")     # they chose a system: no need to tell them
        self.dirty = True

    def pair_progress(self, state):
        if state == "pairing":
            self.pair_seen = True
        elif state == "connected" and self.pair_seen:
            self.screen = "main"        # the new PC is connected
            self.dirty = True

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
        offer = st["offered"]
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
        if self.upd_task is not None or self.mode == "mouse" or self.screen in NO_CHECK_SCREENS:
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
        """Enter on "Check for updates" (also with automatic checks Off)."""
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
        if result == "available" and offer is not None and offer["version"] in st["rejected"]:
            # Its download failed AirKeys' checks once (the error screen
            # said to use the Store app): never offered again, but if it is
            # newer, still not "up to date".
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
    def refresh_bt(self):
        state = self.bt_probe()
        if state != self.bt_state:
            self.bt_state = state
            self.dirty = True

    def open_setup(self, action, back="main"):
        self.release_to_pc()
        self.screen = "setup"
        self.setup_action, self.setup_step, self.setup_back = action, "ask", back
        self.setup_msg, self.password = "", ""
        self.dirty = True

    def leave_setup(self):
        self.password = ""
        self.screen = self.setup_back
        self.dirty = True

    def password_key(self, code):
        """Typing on a password step, for the Bluetooth setup or an update
        (raw key codes: F/Z/X/C are letters here)."""
        self.dirty = True
        update = self.screen == "update"
        if code == KEY_ESC:
            if update:
                self.leave_update(self.t("upd_cancelled"))
            else:
                self.leave_setup()
        elif code == KEY_ENTER:
            if self.password:
                password, self.password = self.password, ""
                if update:
                    self.start_install(password)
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
        self.refresh_bt()
        if result == "ok" and self.bt_state not in btsetup.EXPECTED[self.setup_action]:
            result = "notapplied"
        elif result == "timeout" and self.bt_state == btsetup.EXPECTED[self.setup_action][0]:
            result = "ok"       # finished after all ("stopped" may be mid-restart)
        if result == "ok":
            if self.setup_action == "enable":
                # "stopped": saved, takes effect when Bluetooth next starts.
                done = "bt_saved" if self.bt_state == "stopped" else "bt_done"
                if self.bt_state == "ready":
                    self.bt_settle_until = self.clock() + BT_SETTLE
                back = "main" if self.status.get("last_host") else "menu"
                self.refresh_coex()
                if self.coex_info_due():
                    # Once; it then leads to the same place. It draws no
                    # toasts, so the setup's result waits until it is closed.
                    self.add_notice(done, done)
                    self.open_coex_info(back)
                    return
                self.say(self.t(done))
                if back == "main":
                    self.screen = "main"
                else:
                    self.open_menu("pair")      # next step: pair a PC
            else:
                self.say(self.t("bt_restored_saved" if self.bt_state == "stopped" else "bt_restored"))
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
            self.run_setup()                # (the default: nothing to ask)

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
        sudo wants a password, a restart already failed (or found no chip to
        restart), or the hour's automatic restarts are used up."""
        return (self.chip_need_pw or self.chip_fails > 0 or self.chip_no_uart
                or len(recent_restarts(self.chip_restarts, self.wall_clock())) >= CHIP_AUTO_MAX)

    def chip_hopeless(self):
        """Is "Restart the CardputerZero." all that is worth suggesting?"""
        return self.chip_no_uart or self.chip_fails >= CHIP_MAX_FAILS or self.chip_lost()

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
        when there is no chip AirKeys can restart."""
        return (self.chip_job is None and self.chip_stuck() and self.chip_asks()
                and not self.chip_no_uart)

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
        for r in self.kb.release_all():
            self.send(ipc.keyboard(r))
        if self.consumer_down:
            self.send(ipc.consumer(0))
            self.consumer_down = None
        if self.buttons:                # also those whose release was waiting
            self.buttons = 0
            self.send(ipc.mouse(0))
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
        Enter always starts pairing, whatever rows come before it) or an index.
        coex_fresh: the coexistence view was just read (no second read)."""
        self.release_to_pc()
        self.refresh_bt()               # its "Bluetooth setup" value
        if not coex_fresh:
            self.refresh_coex()         # and its "WiFi/BT coexistence" row
        self.screen = "menu"
        self.esc_down_at = None         # only an Esc pressed on this menu counts (menu_esc)
        if isinstance(select, int):
            self.menu_index = select
        else:
            self.menu_key = select
        self.dirty = True

    def handle_key(self, code, value):
        # Every key wakes the screen. On the main screen it is then handled as
        # usual (typing on the PC must never be lost); on the menu and pair
        # screens the waking press only wakes, so a blind Enter can't pick
        # e.g. "Forget this PC" on a screen the user could not see.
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

        if self.screen != "main":
            if woke:
                return
            if ((self.screen == "setup" and self.setup_step == "password")
                    or (self.screen == "update" and self.upd_step == "password")):
                if value == 1 or (value == 2 and code == KEY_BACKSPACE):
                    self.password_key(code)
                return
            if self.screen == "menu" and code == KEY_ESC:
                self.menu_esc(value, now)
                return
            if self.screen == "menu" and value == 1 and self.esc_down_at is not None:
                # Another key went down while Esc is held (menu_esc): no exit.
                tap = now - self.esc_down_at < ESC_HINT_DELAY - CLOCK_SLACK
                self.esc_down_at = None
                self.hide_esc_hint()
                if tap:
                    # Typing rollover: the Esc tap closes the menu now, as its
                    # press did before 0.2.1, and this key goes on to the PC
                    # below (not to a menu row: it could pick "Forget this PC"
                    # or change the layout). After the toast came up, the user
                    # is working the menu: the key acts on it.
                    self.local_key(KEY_ESC)
            if self.screen != "main":
                code = keymap.MENU_ARROWS.get(code, code)
                # Autorepeat only scrolls the list. A repeated Esc/Enter would act
                # again on the key that opened this screen (holding Ctrl+Alt+Esc
                # would open the menu and close it at once), and a held Enter or
                # Left/Right would cycle a setting and rewrite settings.json each time.
                if value == 1 or (value == 2 and code in (KEY_UP, KEY_DOWN)):
                    self.local_key(code)
                return

        if value == 1 and chord and code in (KEY_M, KEY_ESC, KEY_Q):
            if code == KEY_M:
                self.set_mode("keyboard" if self.mode == "mouse" else "mouse")
            elif code == KEY_ESC:
                self.open_menu()
            else:
                self.running = False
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

        if code in keymap.UNMAPPED_SPECIAL and value == 1:
            self.say(self.t("key_unknown", "%s (%d)" % (keymap.UNMAPPED_SPECIAL[code], code)))
            log("unmapped key", code)
            return

        # (While disconnected, the daemon reconnects to the last PC on its own
        # when it receives a report, like a real Bluetooth keyboard.)
        if self.mode == "mouse" and self.mouse_key(code, value, now):
            return

        if code in keymap.CONSUMER:
            usage = keymap.CONSUMER[code] if value else 0
            self.consumer_down = usage or None
            self.send(ipc.consumer(usage))
            return

        reports = self.kb.press(code) if value == 1 else self.kb.release(code)
        for r in reports:
            self.send(ipc.keyboard(r))
        # Only keys that were sent to the PC (not e.g. KEY_FN, 464).
        if value == 1 and reports and code not in keymap.MODIFIERS:
            self.remember(code)

    def menu_esc(self, value, now):
        """Esc on the menu. A tap closes the menu as before, but on release, so
        that a hold can be told apart: held ESC_HOLD_EXIT s, Esc exits AirKeys
        (esc_tick), and from ESC_HINT_DELAY s a toast says so. Let go after the
        toast came up, Esc does nothing: the user changed their mind about
        exiting. Only a press made on the menu counts: not the Esc that opened
        it (Ctrl+Alt+Esc, still down when the menu comes up) nor one that lit
        a dark screen (handle_key returns before this for that one)."""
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
        if self.screen != "menu" or KEY_ESC not in self.held:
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
    def menu_items(self):
        """[(key, label, value)] of the visible rows, in MENU_KEYS order."""
        s = self.settings
        inv = {"none": self.t("inv_none"), "x": "X", "y": "Y", "xy": "X+Y"}
        offer = self.upd_offer
        if self.upd_manual and self.upd_task_kind == "check":
            updates = CHECKING              # a check asked for by hand is running
        else:
            updates = self.t("upd_auto" if s["updates"] == "auto" else "off")
        rows = {
            "update": (self.t("m_update", offer["version"]), "") if offer else None,
            "store": ((self.t("m_store", self.upd_store), "")
                      if self.upd_store and not offer else None),
            "chip": (self.t("m_chip"), "") if self.chip_menu_row() else None,
            "pair": (self.t("m_pair"), ""),
            "connect": (self.t("m_connect"), ""),
            "motion": (self.t("m_motion"), self.t(s["motion"])),
            "sensitivity": (self.t("m_sens"), "%d" % s["sensitivity"]),
            "invert": (self.t("m_invert"), inv.get(s["invert"], s["invert"])),
            "layout": (self.t("m_layout"), self.t("lay_" + s["layout"])),
            "system": (self.t("m_system"), self.system_value()),
            "lang": (self.t("m_lang"), LANG_NAMES.get(s["lang"], s["lang"])),
            "disconnect": (self.t("m_disconnect"), ""),
            "forget": (self.t("m_forget"), ""),
            "updates": (self.t("m_updates"), updates),
            "coex": (self.t("m_coex"), self.coex_value()) if self.coex != "absent" else None,
            "bt":(self.t("m_bt"), self.t({"ready": "bt_ready_v", "needed": "bt_needed_v"}
                                          .get(self.bt_state, "bt_stopped_v"))),
            "exit": (self.t("m_exit"), ""),
        }
        return [(key,) + rows[key] for key in MENU_KEYS if rows.get(key) is not None]

    def item_index(self, key):
        """Index of a visible menu row, or None."""
        keys = [item[0] for item in self.menu_items()]
        return keys.index(key) if key in keys else None

    # The selection is kept by key, so rows that appear or disappear while the
    # menu (or any other screen) is open never move it to another item. If the
    # selected row itself goes away it falls back to "pair": never to an index
    # past the end, which would be "Exit AirKeys".
    @property
    def menu_index(self):
        index = self.item_index(self.menu_key)
        if index is None:
            self.menu_key = "pair"
            index = self.item_index("pair")
        return index

    @menu_index.setter
    def menu_index(self, index):
        items = self.menu_items()
        self.menu_key = items[max(0, min(int(index), len(items) - 1))][0]

    def menu_footer(self, d, key):
        """(text, colour) of the menu's bottom line for the selected row
        (a toast takes its place)."""
        if self.chip_job is not None:
            return self.t("chip_working"), YELLOW   # (the main screen's status line says it too)
        if key == "system" and self.pc_known() and self.several_pcs():
            # Which PC the row changes: the connected one, or else the last.
            name = host_name(self.status.get("host") or self.status.get("last_host"))
            return fit_text(d, self.t("sys_for", name), self.f_small, W - 20), MUTED
        if key == "updates":
            return self.t("upd_row_hint"), FAINT    # what the check downloads, nothing more
        if key == "store":
            return self.t("upd_store_hint"), MUTED  # AirKeys itself never installs that one
        if key == "chip":
            return self.t("chip_row_hint"), MUTED   # what Enter does there
        if key == "coex":
            return self.t(self.coex_footer()), MUTED    # what it does, or why not yet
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
        if key == "updates":
            self.updates_changed()

    def local_key(self, code):
        self.dirty = True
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
                self.start_pair(SYSTEM_CHOICES[self.pair_os_index])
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
        items = self.menu_items()
        if code in (KEY_ESC, KEY_BACKSPACE):
            self.screen = "main"
        elif code == KEY_UP:
            self.menu_index = (self.menu_index - 1) % len(items)
        elif code == KEY_DOWN:
            self.menu_index = (self.menu_index + 1) % len(items)
        elif code in (KEY_LEFT, KEY_RIGHT):
            self.cycle(items[self.menu_index][0], -1 if code == KEY_LEFT else 1)
        elif code in (KEY_ENTER, KEY_SPACE):
            key = items[self.menu_index][0]
            if key in ("pair", "bt"):
                self.refresh_bt()
            if key == "pair" and self.bt_state == "needed":
                self.open_setup("enable", back="menu")      # pairing would fail
            elif key == "pair" and self.daemon and self.bt_down():
                self.say(self.t("no_service"))      # airkeysd would refuse it
            elif key == "pair" and self.chip_stuck():
                self.say(self.t("err_bt_stuck"))    # airkeysd refuses it until the chip answers
            elif key == "chip":
                self.restart_chip(back="menu")
            elif key == "pair":
                self.open_pair_os()
            elif key == "update":
                self.open_update()
            elif key == "store":
                self.say(self.t("upd_store_only", self.upd_store), 5)     # nothing to install here
            elif key == "updates":
                self.check_now()
            elif key == "coex":
                self.coex_enter()
            elif key == "bt":
                if self.bt_state == "stopped" and self.bt_saved():
                    self.open_setup("disable", back="menu")     # undo it while stopped
                elif self.bt_state == "stopped":
                    self.say(self.t("no_service"))
                else:
                    self.open_setup("enable" if self.bt_state == "needed" else "disable",
                                    back="menu")
            elif key == "connect":
                self.command("connect")
                self.screen = "main"
            elif key == "disconnect":
                # Lets another remembered PC connect from its own Bluetooth
                # settings (the current one would make it "busy"). A key
                # press here pages the last PC again.
                self.command("disconnect")
                self.say(self.t("disconnected"))
                self.screen = "main"
            elif key == "forget":
                self.command("forget")
                self.say(self.t("forgot"))
                self.screen = "main"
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
        self.upd_tick(now)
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
            # No new PC: time is up, the daemon never reported "pairing", or
            # it left pairing mode by itself (its timer, daemon gone). Success
            # ("connected" after "pairing") already switched to main.
            elapsed = now - self.pair_started
            if elapsed >= PAIR_SECONDS or (elapsed > PAIR_GRACE
                                           and self.status.get("state") != "pairing"):
                self.leave_pair()
        self.backlight.check(now)

    # ------------------------------------------------------------ render
    def bt_settling(self):
        """Just after the setup: no red error while Bluetooth and airkeysd
        restart (see BT_SETTLE); one that stays is shown once it is over."""
        return self.clock() < self.bt_settle_until

    def bt_down(self):
        """bluetoothd is not running while airkeysd is: airkeysd waits for
        it, so a key press or pairing cannot reach any PC. Both must say so,
        the probe (no bluetoothd process) and airkeysd (no adapter), so a
        /proc that hides other users' processes never blocks AirKeys."""
        return self.bt_state == "stopped" and self.status.get("adapter") is None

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
            return self.t("no_service"), RED
        state = st.get("state")
        if state == "connected":
            return self.t("connected", host_name(st.get("host"))), GREEN
        if state == "pairing":
            return self.t("pairing"), PURPLE
        if state == "connecting":
            return self.t("connecting", host_name(st.get("last_host"))), YELLOW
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
            key = "err_" + str(st["error"])     # daemon error codes, translated
            text = self.t(key)
            return (st["error"] if text == key else text), RED
        if st.get("last_host"):
            return self.t("idle_known"), YELLOW
        return self.t("idle_new"), MUTED

    def render(self):
        im = Image.new("RGB", (W, H), BG)
        d = ImageDraw.Draw(im)
        # header
        d.text((10, 6), APP_NAME, font=self.f_title, fill=FG)
        right = W - 10
        if self.battery is not None:
            txt = "%d%%" % self.battery
            tw = d.textlength(txt, font=self.f_small)
            d.text((right - tw, 9), txt, font=self.f_small, fill=MUTED)
            right -= tw + 8
        if self.status.get("leds", 0) & 0x02:
            txt = self.t("caps")
            tw = d.textlength(txt, font=self.f_small)
            d.rounded_rectangle((right - tw - 8, 6, right, 22), radius=4, fill=YELLOW)
            d.text((right - tw - 4, 8), txt, font=self.f_small, fill=BG)
            right -= tw + 16
        if self.upd_offer and self.screen != "update":
            # "↑ 0.2.1": a newer AirKeys is on offer (menu > Update to...).
            # Never over the title, whatever the version's length.
            txt = fit_text(d, self.t("upd_badge", self.upd_offer["version"]), self.f_small,
                           right - 8 - 120)
            tw = d.textlength(txt, font=self.f_small)
            d.rounded_rectangle((right - tw - 8, 6, right, 22), radius=4, fill=GREEN)
            d.text((right - tw - 4, 8), txt, font=self.f_small, fill=BG)
        d.line((0, 28, W, 28), fill=RULE)

        if self.screen == "menu":
            self.render_menu(d)
        elif self.screen == "pair_os":
            self.render_pair_os(d)
        elif self.screen == "pair":
            self.render_pair(d)
        elif self.screen == "setup":
            self.render_setup(d)
        elif self.screen == "update":
            self.render_update(d)
        elif self.screen == "coex_info":
            self.render_coex_info(d)
        else:
            self.render_main(d)
        return im

    def render_main(self, d):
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

        hint = None if self.toast else self.chip_hint()
        if self.toast:
            d.text((12, 112), fit_text(d, self.toast, self.f_bold, W - 22), font=self.f_bold,
                   fill=YELLOW)
        elif hint:
            # What to do about the chip (the status line says what is wrong).
            d.text((12, 112), hint, font=self.f_bold, fill=FG)
        elif not mouse and self.typed:
            d.text((12, 112), self.typed, font=self.f_mono, fill=MUTED)
        if mouse:
            d.text((10, 132), self.t("hint_mouse"), font=self.f_small, fill=FAINT)
            d.text((10, 149), self.t("hint_mouse2"), font=self.f_small, fill=FAINT)
        else:
            d.text((10, 149), self.t("hint_kb"), font=self.f_small, fill=FAINT)

    def render_menu(self, d):
        items = self.menu_items()
        index = self.menu_index
        visible = 5
        top = min(max(0, index - 2), len(items) - visible)
        y = 34
        for i in range(top, top + visible):
            key, label, value = items[i]
            sel = i == index
            if sel:
                d.rounded_rectangle((6, y - 2, W - 6, y + 20), radius=5, fill=ROW)
            colour = (RED if key in ("exit", "forget") else GREEN if key == "update"
                      else YELLOW if key in ("store", "chip") else FG if sel else MUTED)
            font = self.f_bold if sel else self.f_text
            # (fitted: "Update to X" and "AirKeys X is in the Store" carry a
            # version from the catalog, up to MAX_OFFER characters)
            d.text((14, y), fit_text(d, label, font, W - 28), font=font, fill=colour)
            if value:
                # ←→ change it ("PC system" only with a PC to change; not the
                # "…" of a check by hand, which is not a value to pick)
                cyclable = ((key in CHOICES or key in CYCLABLE) and value != CHECKING
                            and (key != "system" or self.pc_known()))
                txt = ("‹ %s ›" % value) if sel and cyclable else value
                d.text((W - 14 - d.textlength(txt, font=self.f_text), y), txt, font=self.f_text,
                       fill=BLUE if sel else MUTED)
            y += 23
        if self.toast:      # e.g. "Bluetooth ready" after the setup
            d.text((10, 150), fit_text(d, self.toast, self.f_bold, W - 20), font=self.f_bold,
                   fill=YELLOW)
        else:
            text, colour = self.menu_footer(d, items[index][0])
            d.text((10, 152), text, font=self.f_small, fill=colour)

    def render_pair_os(self, d):
        d.text((10, 33), self.t("m_pair"), font=self.f_bold, fill=PURPLE)
        d.text((10, 56), self.t("os_q"), font=self.f_text, fill=FG)
        for i, system in enumerate(SYSTEM_CHOICES):
            y = 82 + i * 23
            sel = i == self.pair_os_index
            if sel:
                d.rounded_rectangle((6, y - 2, W - 6, y + 20), radius=5, fill=ROW)
            d.text((14, y), self.t("sys_" + system), font=self.f_bold if sel else self.f_text,
                   fill=FG if sel else MUTED)
        d.text((10, 132), self.t("os_note"), font=self.f_small, fill=MUTED)
        d.text((10, 150), self.t("os_hint"), font=self.f_small, fill=FAINT)

    def render_pair(self, d):
        system = self.pair_system
        d.text((10, 33), self.t("pair_title", self.t("sys_" + system)), font=self.f_bold, fill=PURPLE)
        for i in range(3):
            d.text((10, 56 + i * 19), self.t("pair_%s_%d" % (system, i + 1)), font=self.f_text, fill=FG)
        passkey = self.status.get("passkey")
        if passkey:
            d.text((10, 116), self.t("pair_code", passkey), font=self.f_bold, fill=YELLOW)
        left = max(0, PAIR_SECONDS - int(time.monotonic() - self.pair_started))
        d.text((10, 150), self.t("pair_left", left), font=self.f_small, fill=FAINT)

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

    def loop_timeout(self):
        """How long the main loop may wait for a key or the daemon (s)."""
        # A delayed button release (mouse_button) only waits in mouse mode,
        # and leaving mouse mode sends it at once: release_due is a safety
        # net, so that it is never sent late.
        busy = (self.mode == "mouse" or self.screen == "pair" or bool(self.release_due)
                or self.esc_down_at is not None)        # the Esc hold's toast and exit on time
        # The update's progress needs no 100 Hz loop (dpkg needs the CPU);
        # its job's end is picked up within FRAME_MIN.
        working = self.screen == "update" and self.upd_step == "working"
        return TICK if busy else FRAME_MIN if working else 0.25

    def start_screen(self):
        """At start: the Bluetooth setup if it is needed, otherwise the
        one-time coexistence info if it is due, otherwise the main screen.
        Right after an update, "Updated to X" too."""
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
        self.start_screen()
        self.ensure_daemon()
        if self.daemon:
            self.command("status")
        last = time.monotonic()
        self.backlight.activity(last)      # the screen-off timer starts now
        first_status_checked = False
        try:
            while self.running:
                self.ensure_daemon()
                fds = [kbd] + ([self.daemon] if self.daemon else [])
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
                        if (self.screen == "main" and not self.status.get("last_host")
                                and self.status.get("state") != "connected"):
                            self.open_menu("pair")
                now = time.monotonic()
                self.tick(min(now - last, 0.05))
                last = now
                # Nothing is drawn while the backlight is off; dirty stays set
                # so the screen is brought up to date when it wakes.
                if self.dirty and not self.backlight.dark and now - self.last_frame >= FRAME_MIN:
                    self.dirty = False
                    self.last_frame = now
                    fb.draw(self.render())
        finally:
            self.stop_sudo()                # never leave a sudo prompt running behind us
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
