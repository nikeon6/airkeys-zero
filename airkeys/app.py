"""AirKeys Zero screen app (launched from APPLaunch, runs as the desktop user).

Owns the LCD and the built-in keyboard while open: keys are turned into HID
reports and sent to airkeysd, which forwards them to the paired PC.

Hotkeys (any mode):  Ctrl+Alt+M  keyboard <-> mouse
                     Ctrl+Alt+Esc  menu (pairing, settings, exit)

The first time, bluetoothd usually still has its "input" plugin, which keeps
PCs from connecting to AirKeys: the app explains this and, only if the user
agrees, applies the change through sudo (see btsetup.py).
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
import time

from PIL import Image, ImageDraw, ImageFont

from . import APP_NAME, __version__, btsetup, ipc, keymap
from .i18n import tr
from .motion import Imu, Pointer, find_bmi270

CONFIG_DIR = os.environ.get("AIRKEYS_CONFIG_DIR") or os.path.join(
    os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), "airkeys-zero")
SETTINGS_FILE = os.path.join(CONFIG_DIR, "settings.json")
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
DEFAULTS = {"layout": "es" if _LANG == "es" else "us", "motion": "air", "sensitivity": 5,
            "invert": "none", "lang": _LANG}
# Allowed values, in menu order (sensitivity is an int 1..10).
CHOICES = {"motion": ["air", "tilt", "off"], "invert": ["none", "x", "y", "xy"],
           "layout": ["es", "us"], "lang": ["es", "en"]}
LANG_NAMES = {"es": "Español", "en": "English"}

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
WHEEL_KEYS = {KEY_E: 1, KEY_D: -1}

TICK = 0.01             # 100 Hz motion/mouse loop
FRAME_MIN = 0.1         # redraw at most 10 times a second
PAIR_SECONDS = 180      # same as the daemon's pairing window
PAIR_GRACE = 3          # seconds for the daemon to report "pairing"
IMU_MAX_FAILS = 20      # failed reads in a row before the IMU counts as gone
IMU_RETRY = 5.0         # seconds between attempts to reopen a lost IMU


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


# ----------------------------------------------------------------------- app
class App:
    def __init__(self):
        self.settings = load_settings()
        self.running = True
        self.mode = "keyboard"          # keyboard | mouse
        self.screen = "main"            # main | menu | pair | setup
        self.menu_index = 0
        self.pair_started = 0.0
        self.pair_seen = False          # daemon reported "pairing" since the pair screen opened
        self.daemon = None
        self.outbox = ipc.Outbox()      # messages waiting for a busy daemon
        self.status = {}
        self.last_daemon_try = 0.0
        self.held = set()               # physical keys down
        self.kb = keymap.KeyboardState(self.settings["layout"])
        self.consumer_down = None
        self.buttons = 0
        self.button_keys = set()        # mouse-button keys held (Space/Enter share a bit)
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
        self.setup_action = "enable"    # Bluetooth setup screen: enable | disable
        self.setup_step = "ask"         # ask | password | working | error
        self.setup_back = "main"        # screen to return to
        self.setup_msg = ""             # i18n key of the error shown
        self.password = ""              # typed on the password step, never kept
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
                    self.status = st
                    self.dirty = True
                    if self.screen == "pair":
                        self.pair_progress(st.get("state"))

    # ----------------------------------------------------------- pairing
    # While pairing mode is on the daemon reports "pairing" (it drops the
    # current PC first), and "connected" once the new PC has connected. A
    # "connected" seen before "pairing" is the old PC (a status sent before
    # the daemon handled our command), not a success.
    def start_pair(self):
        self.command("pair", on=True)
        self.screen = "pair"
        self.pair_started = time.monotonic()
        self.pair_seen = False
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
        """Typing on the password step (raw key codes: F/Z/X/C are letters here)."""
        self.dirty = True
        if code == KEY_ESC:
            self.leave_setup()
        elif code == KEY_ENTER:
            if self.password:
                password, self.password = self.password, ""
                self.run_setup(password)
        elif code == KEY_BACKSPACE:
            self.password = self.password[:-1]
            self.setup_msg = ""
        elif not (KEY_LEFTCTRL in self.held or KEY_LEFTALT in self.held):
            ch = keymap.local_char(code, any(k in self.held for k in SHIFT_KEYS))
            if ch and len(self.password) < btsetup.MAX_PASSWORD:
                self.password += ch
                self.setup_msg = ""

    def run_setup(self, password=None):
        """Apply (or undo) the Bluetooth change: first without a password, then
        with the one typed. Blocks for the few seconds sudo and the Bluetooth
        restart take; the screen says so meanwhile."""
        self.setup_step, self.setup_msg = "working", ""
        self.draw_now()
        # (A SIGTERM meanwhile only ends the main loop once this returns.)
        result = self.bt_helper(self.setup_action, password)
        password = None
        self.discard_pending_keys()
        self.dirty = True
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
                self.say(self.t("bt_saved" if self.bt_state == "stopped" else "bt_done"))
                if self.status.get("last_host"):
                    self.screen = "main"
                else:
                    self.open_menu(0)       # next step: pair a PC
            else:
                self.say(self.t("bt_restored_saved" if self.bt_state == "stopped" else "bt_restored"))
                self.screen = "main"
        elif result in ("password", "badpass"):
            self.setup_step = "password"
            self.setup_msg = "e_badpass" if result == "badpass" else ""
        else:
            log("bluetooth setup:", result)
            self.setup_step, self.setup_msg = "error", "e_" + result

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
        if self.buttons:
            self.buttons = 0
            self.send(ipc.mouse(0))
        self.button_keys.clear()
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

    def open_menu(self, index=0):
        self.release_to_pc()
        self.refresh_bt()               # its "Bluetooth setup" value
        self.screen = "menu"
        self.menu_index = index
        self.dirty = True

    def handle_key(self, code, value):
        # Every key wakes the screen. On the main screen it is then handled as
        # usual (typing on the PC must never be lost); on the menu and pair
        # screens the waking press only wakes, so a blind Enter can't pick
        # e.g. "Forget this PC" on a screen the user could not see.
        woke = self.note_activity(time.monotonic())
        if value == 1:
            self.held.add(code)
        elif value == 0:
            self.held.discard(code)
        chord = KEY_LEFTCTRL in self.held and KEY_LEFTALT in self.held

        if self.screen != "main":
            if woke:
                return
            if self.screen == "setup" and self.setup_step == "password":
                if value == 1 or (value == 2 and code == KEY_BACKSPACE):
                    self.password_key(code)
                return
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

        if value == 2:
            return          # the PC repeats held keys itself

        if code in keymap.UNMAPPED_SPECIAL and value == 1:
            self.say(self.t("key_unknown", "%s (%d)" % (keymap.UNMAPPED_SPECIAL[code], code)))
            log("unmapped key", code)
            return

        # (While disconnected, the daemon reconnects to the last PC on its own
        # when it receives a report, like a real Bluetooth keyboard.)
        if self.mode == "mouse" and self.mouse_key(code, value):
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

    def remember(self, code):
        label = keymap.key_label(code)
        if len(label) > 1:
            label = "‹%s›" % label
        self.typed = (self.typed + label)[-34:]
        self.dirty = True

    def mouse_key(self, code, value):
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
                self.move_keys[code] = time.monotonic()
            else:
                self.move_keys.pop(code, None)
            return True
        if code in MOUSE_BUTTONS:
            # Space and Enter are both the left button: it goes up only when
            # neither is held, so releasing one does not end a drag.
            if value:
                self.button_keys.add(code)
            else:
                self.button_keys.discard(code)
            buttons = 0
            for c in self.button_keys:
                buttons |= MOUSE_BUTTONS[c]
            if buttons != self.buttons:
                self.buttons = buttons
                self.send(ipc.mouse(buttons))
            return True
        if code in WHEEL_KEYS:
            if value == 1:
                self.send(ipc.mouse(self.buttons, wheel=WHEEL_KEYS[code]))
                self.wheel_keys[code] = time.monotonic() + 0.35
            else:
                self.wheel_keys.pop(code, None)
            return True
        if code == KEY_R:
            if value == 1 and self.pointer:
                self.pointer.reset()
                self.say("OK")
            return True
        return False

    # -------------------------------------------------------------- menu
    def menu_items(self):
        s = self.settings
        inv = {"none": self.t("inv_none"), "x": "X", "y": "Y", "xy": "X+Y"}
        items = [
            ("pair", self.t("m_pair"), ""),
            ("connect", self.t("m_connect"), ""),
            ("motion", self.t("m_motion"), self.t(s["motion"])),
            ("sensitivity", self.t("m_sens"), "%d" % s["sensitivity"]),
            ("invert", self.t("m_invert"), inv.get(s["invert"], s["invert"])),
            ("layout", self.t("m_layout"), self.t("lay_" + s["layout"])),
            ("lang", self.t("m_lang"), LANG_NAMES.get(s["lang"], s["lang"])),
            ("disconnect", self.t("m_disconnect"), ""),
            ("forget", self.t("m_forget"), ""),
            ("bt", self.t("m_bt"), self.t({"ready": "bt_ready_v", "needed": "bt_needed_v"}
                                         .get(self.bt_state, "bt_stopped_v"))),
            ("exit", self.t("m_exit"), ""),
        ]
        return items

    def cycle(self, key, step):
        s = self.settings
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

    def local_key(self, code):
        self.dirty = True
        if self.screen == "pair":
            if code in (KEY_ESC, KEY_BACKSPACE):
                self.leave_pair()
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
            elif key == "pair":
                self.start_pair()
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
        now = time.monotonic()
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
                self.note_activity(now)     # pointer use keeps the screen on
        if now - self.battery_time > 30:
            self.battery_time = now
            b = battery_percent()
            if b != self.battery:
                self.battery = b
                self.dirty = True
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
    def conn_line(self):
        st = self.status
        if not self.daemon:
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
        d.line((0, 28, W, 28), fill=RULE)

        if self.screen == "menu":
            self.render_menu(d)
        elif self.screen == "pair":
            self.render_pair(d)
        elif self.screen == "setup":
            self.render_setup(d)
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

        if self.toast:
            d.text((12, 112), self.toast[:42], font=self.f_bold, fill=YELLOW)
        elif not mouse and self.typed:
            d.text((12, 112), self.typed, font=self.f_mono, fill=MUTED)
        if mouse:
            d.text((10, 132), self.t("hint_mouse"), font=self.f_small, fill=FAINT)
            d.text((10, 149), self.t("hint_mouse2"), font=self.f_small, fill=FAINT)
        else:
            d.text((10, 149), self.t("hint_kb"), font=self.f_small, fill=FAINT)

    def render_menu(self, d):
        items = self.menu_items()
        visible = 5
        top = min(max(0, self.menu_index - 2), len(items) - visible)
        y = 34
        for i in range(top, top + visible):
            key, label, value = items[i]
            sel = i == self.menu_index
            if sel:
                d.rounded_rectangle((6, y - 2, W - 6, y + 20), radius=5, fill=ROW)
            colour = RED if key in ("exit", "forget") else (FG if sel else MUTED)
            d.text((14, y), label, font=self.f_bold if sel else self.f_text, fill=colour)
            if value:
                cyclable = key in CHOICES or key == "sensitivity"     # ←→ change it
                txt = ("‹ %s ›" % value) if sel and cyclable else value
                d.text((W - 14 - d.textlength(txt, font=self.f_text), y), txt, font=self.f_text,
                       fill=BLUE if sel else MUTED)
            y += 23
        if self.toast:      # e.g. "Bluetooth ready" after the setup
            d.text((10, 150), self.toast[:44], font=self.f_bold, fill=YELLOW)
        else:
            d.text((10, 152), self.t("menu_hint"), font=self.f_small, fill=FAINT)

    def render_pair(self, d):
        d.text((10, 33), self.t("pair_title"), font=self.f_bold, fill=PURPLE)
        for i, k in enumerate(("pair_1", "pair_2", "pair_3")):
            d.text((10, 56 + i * 19), self.t(k), font=self.f_text, fill=FG)
        passkey = self.status.get("passkey")
        if passkey:
            d.text((10, 116), self.t("pair_code", passkey), font=self.f_bold, fill=YELLOW)
        left = max(0, PAIR_SECONDS - int(time.monotonic() - self.pair_started))
        d.text((10, 150), self.t("pair_left", left), font=self.f_small, fill=FAINT)

    def render_setup(self, d):
        enable = self.setup_action == "enable"
        step = self.setup_step
        if step == "password":
            room = W - 20 - d.textlength(self.t("pw_title", ""), font=self.f_bold)
            name = fit_text(d, user_name(), self.f_bold, room)
            d.text((10, 33), self.t("pw_title", name), font=self.f_bold, fill=YELLOW)
            d.text((10, 56), self.t("pw_1"), font=self.f_text, fill=FG)
            d.rounded_rectangle((10, 80, W - 10, 106), radius=6, fill=ROW)
            dots = "\u2022" * min(len(self.password), 24) + "_"
            d.text((20, 85), dots, font=self.f_mono, fill=FG)
            if self.setup_msg:
                d.text((10, 116), self.t(self.setup_msg), font=self.f_bold, fill=RED)
            d.text((10, 150), self.t("pw_hint"), font=self.f_small, fill=FAINT)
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
        signal.signal(signal.SIGTERM, lambda *_: setattr(self, "running", False))
        signal.signal(signal.SIGINT, lambda *_: setattr(self, "running", False))
        # Drop keys queued while the launcher was in front (e.g. the Enter that opened us).
        try:
            while os.read(kbd, EVENT.size * 64):
                pass
        except BlockingIOError:
            pass
        self.refresh_bt()
        if self.bt_state == "needed":
            self.open_setup("enable")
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
                busy = self.mode == "mouse" or self.screen == "pair"
                timeout = TICK if busy else 0.25
                ready, writable, _ = select.select(fds, wfds, [], timeout)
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
                            self.open_menu(0)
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


def main():
    App().run()


if __name__ == "__main__":
    main()
