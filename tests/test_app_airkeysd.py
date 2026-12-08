"""The app and airkeysd together: the real App and the real Daemon, joined by a
real Unix socket. BlueZ, the radio and the devices around are stand-ins, which
answer (or do not) and come back by themselves as real ones do, and so is time:
a whole pairing window passes in a moment.

The other tests check each half against what it expects of the other one; these
check that both expect the same. Each is a story: what the user does, what the
screen says, and who gets the keys.

OtherVersionTest runs this app with another version's airkeysd, and this
airkeysd with its app. It needs that version's airkeys/ and tests/ folders:

    git archive --prefix=v0.3.0/ v0.3.0 | tar -x -C /tmp
    AIRKEYS_OTHER_TREE=/tmp/v0.3.0 python3 -m unittest tests.test_app_airkeysd
"""

import errno
import importlib.util
import os
import select
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

TESTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, TESTS)

import test_app  # noqa: E402
import test_daemon_logic  # noqa: E402
from test_app import app  # noqa: E402

OTHER_TREE = os.environ.get("AIRKEYS_OTHER_TREE")
PHONE, PC = "00:11:22:33:44:01", "00:11:22:33:44:02"
DOWN, UP = test_app.DOWN, test_app.UP
IO_IN = test_daemon_logic.FakeGLib.IO_IN
KEY_A, KEY_ENTER, KEY_ESC = 30, app.KEY_ENTER, app.KEY_ESC
KEY_DOWN, KEY_RIGHT = app.KEY_DOWN, app.KEY_RIGHT
STEP = 0.05             # s between two rounds of the app's loop
PAGE_TIMEOUT = 5.1      # s until a call to a device that is not there fails


def tearDownModule():
    test_app.tearDownModule()       # (make_app's folders)


def other_version(tree, name):
    """tests/<name>.py of another version, with that version's airkeys."""
    def drop():
        return {key: sys.modules.pop(key) for key in list(sys.modules)
                if key.split(".")[0] == "airkeys"}

    ours, path = drop(), list(sys.path)
    try:
        spec = importlib.util.spec_from_file_location("other_" + name,
                                                      os.path.join(tree, "tests", name + ".py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)     # (it puts its own tree first in sys.path)
    finally:
        drop()
        sys.modules.update(ours)
        sys.path[:] = path
    return module


class TimedGLib(test_daemon_logic.FakeGLib):
    """Timers that are due at a time of the story."""

    def __init__(self, world):
        super().__init__()
        self.world, self.due = world, {}

    def _add(self, kind, arg, cb, data):
        sid = super()._add(kind, arg, cb, data)
        if kind == "timer":
            self.due[sid] = self.world.now + arg / 1000.0
        return sid

    def run_timers(self):
        while True:
            self.due = {sid: when for sid, when in self.due.items() if sid in self.sources}
            sid = min(self.due, key=self.due.get, default=None)
            if sid is None or self.due[sid] > self.world.now:
                return
            every = self.sources[sid][1] / 1000.0
            if self.fire(sid):
                self.due[sid] += every


class Channel(test_daemon_logic.FakeSocket):
    """airkeysd's end of a keyboard channel with a Host (None yet: one it is
    about to call)."""

    def __init__(self, world, host=None):
        super().__init__()
        self.world, self.host = world, host
        self.open = False

    def connect_ex(self, where):
        self.host = self.world.hosts[where[0]]
        self.host.called(self)
        return errno.EINPROGRESS

    def send(self, data):
        self.host.received(bytes(data))
        return super().send(data)

    def close(self):
        super().close()
        if self.open:
            self.open = False
            self.host.let_go()


class Host:
    """A computer or phone: what it does when it pairs, is called or let go of."""

    def __init__(self, world, addr, name, **kw):
        self.world, self.addr, self.name = world, addr, name
        self.icon = "computer"
        self.on = True          # it is there, and answers
        self.takes = True       # its keyboard driver works: it takes our calls
        self.opens = True       # once paired it opens the keyboard channels itself
        self.back = ()          # s after we let go of it when it tries to connect again
        self.lists = False      # AirKeys Zero is on its list of devices
        self.refused = 0        # times we did not let it in
        self.keys = []          # keyboard reports it got
        for key, value in kw.items():
            assert hasattr(self, key), key
            setattr(self, key, value)
        world.hosts[addr] = self
        world.bluez(addr, Alias=name, Icon=self.icon, Paired=self.lists, Connected=False)

    def pair(self):
        """The user adds "AirKeys Zero" there. Returns False when bluetoothd
        refuses it: it already has it as paired (and tells nobody)."""
        assert self.world.h.adapter.get("Discoverable"), "AirKeys Zero is not visible"
        if self.world.h.props.get((self.addr, "Paired")):
            return False
        self.lists = True
        self.world.bluez(self.addr, Alias=self.name, Icon=self.icon)    # (after a "forget")
        self.world.tell(self.addr, Connected=True)
        self.world.bluez(self.addr, Paired=True)
        self.world.tell(self.addr, Bonded=True)
        if self.opens:
            self.world.after(0.5, self.connect)
        self.world.after(3, lambda: self.world.tell(self.addr, Paired=True))
        return True

    def connect(self):
        """It opens the keyboard channels by itself."""
        if not self.on or not self.lists or self.connected():
            return
        for psm in (test_daemon_logic.CTRL, test_daemon_logic.INTR):
            channel, server = Channel(self.world, self), test_daemon_logic.FakeServer()
            server.queue.append((channel, (self.addr, psm)))
            self.world.d._on_accept(None, IO_IN, server, psm)
            if channel.closed:
                self.refused += 1
                return
            channel.open = True

    def connected(self):
        return self.world.d.host == self.addr

    def called(self, channel):
        """airkeysd opens a channel to it."""
        if not self.on:
            err, seconds = errno.EHOSTDOWN, PAGE_TIMEOUT
        else:
            err, seconds = 0 if self.takes and self.lists else errno.ECONNREFUSED, 0.2
        self.world.calls.append(self.name)
        self.world.after(seconds, lambda: self.world.answered(channel, err))

    def received(self, msg):
        if msg[:2] == b"\xa1\x01":
            self.keys.append(msg[2:])
        elif msg == test_daemon_logic.hidp.VIRTUAL_CABLE_UNPLUG_MSG:
            self.lists = False              # it drops its pairing too

    def let_go(self):
        for seconds in self.back:
            self.world.after(seconds, self.connect)


class World:
    """The CardputerZero (the app and airkeysd, of any version) and the hosts
    around it."""

    def __init__(self, test, app_tests=test_app, daemon_tests=test_daemon_logic):
        self.test = test
        self.app_tests, self.daemon_tests = app_tests, daemon_tests
        self.hosts = {}
        self.calls = []             # the names of the hosts airkeysd called
        self.events = []            # [when, what happens then]
        self.frames = []            # what the screen showed, each change
        # airkeysd, on the stand-ins of its own tests.
        self.h = daemon_tests.DaemonHarness()
        test.addCleanup(self.h.doCleanups)
        self.h.setUp()
        self.d = self.h.d
        self.glib = daemon_tests.daemon.GLib = TimedGLib(self)
        self.d.device_alias = lambda addr: self.h.props.get((addr, "Alias")) or addr
        self.d.l2cap_socket = lambda: Channel(self)
        self.d._remove_device = self.remove_device
        patcher = mock.patch("time.monotonic", lambda: self.now)
        patcher.start()
        test.addCleanup(patcher.stop)

    @property
    def now(self):
        return self.h.now

    def start(self, *remembered, connected=None):
        """AirKeys is opened. remembered: the hosts paired with it, the last
        one used last (and connected, if it is)."""
        self.h.known(*(host.addr for host in remembered))
        for host in remembered:
            host.lists = True
        if remembered:
            self.d.saved["last_host"] = remembered[-1].addr
        if connected:
            connected.connect()
        self.a = self.app_tests.make_app({"lang": "en", "layout": "us"})
        for font in ("f_text", "f_bold", "f_small", "f_big", "f_title", "f_mono"):
            setattr(self.a, font, None)         # (RecordingDraw measures)
        self.a.hints_shown.add("pc_system")     # (one toast less)
        self.a.daemon, self.app_end = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.a.daemon.setblocking(False)
        self.test.addCleanup(self.a.drop_daemon)
        self.test.addCleanup(self.app_end.close)
        server = test_daemon_logic.FakeServer()
        server.queue.append((self.app_end, None))
        self.d._on_client(None, IO_IN, server)
        self.run(STEP)
        return self

    # --- BlueZ and the radio
    def bluez(self, addr, **props):
        for name, value in props.items():
            self.h.props[(addr, name)] = value

    def tell(self, addr, **props):
        """BlueZ changes these properties of a device, and says so."""
        self.bluez(addr, **props)
        changed = getattr(self.d, "_on_device_changed", None)       # (since 0.3.1)
        if changed:
            changed("org.bluez.Device1", props, [], path=self.path(addr))

    def radio(self, on):
        """Bluetooth is turned off or on in the system's Settings."""
        changed = {"Powered": on, "PowerState": "on" if on else "off"}
        self.h.adapter.update(changed)
        self.d._on_adapter_changed("org.bluez.Adapter1", changed, [], path=self.d.adapter_path)

    def path(self, addr):
        return self.daemon_tests.daemon.device_path(self.d.adapter_path, addr)

    def remove_device(self, addr):
        for key in [key for key in self.h.props if key[0] == addr]:
            del self.h.props[key]
        self.after(0, lambda: self.d._on_interfaces_removed(self.path(addr), ["org.bluez.Device1"]))
        return False

    def answered(self, channel, err):
        """What became of airkeysd's call on this channel."""
        sids = [sid for sid, (_, arg, cb, _) in self.glib.sources.items()
                if cb.__name__ == "_on_connected" and arg[0] == channel.fd]
        for sid in sids:                        # (none: it gave up before)
            channel.so_error, channel.open = err, not err
            self.glib.fire(sid, self.glib.IO_OUT)

    # --- time
    def after(self, seconds, what):
        self.events.append([self.now + seconds, what])

    def run(self, seconds):
        """The next seconds. (self.frames: what the screen showed in them.)"""
        self.frames = []
        for _ in range(round(seconds / STEP)):
            self.h.now += STEP
            self.round()

    def round(self):
        """Everything does what it has to do now."""
        due = sorted((e for e in self.events if e[0] <= self.now), key=lambda e: e[0])
        self.events = [e for e in self.events if e[0] > self.now]
        for _, what in due:
            what()
        self.glib.run_timers()
        if select.select([self.app_end], [], [], 0)[0]:
            self.glib.fire(next(sid for sid, (kind, arg, _, _) in self.glib.sources.items()
                                if kind == "io" and arg[0] == self.app_end.fileno()),
                           self.glib.IO_IN)
        # (App.run's loop)
        self.a.flush_daemon()
        self.a.read_daemon()
        self.a.tick(STEP)
        frame = self.shown()
        if not self.frames or frame != self.frames[-1]:
            self.frames.append(frame)

    # --- the user
    def press(self, *codes):
        for code in codes:
            self.a.handle_key(code, DOWN)
            self.run(STEP)
            self.a.handle_key(code, UP)
            self.run(STEP)

    def menu(self, *codes):
        """Ctrl+Alt+Esc, and these keys."""
        chord = (app.KEY_LEFTCTRL, app.KEY_LEFTALT, app.KEY_ESC)
        for code in chord:
            self.a.handle_key(code, DOWN)
        for code in chord[::-1]:
            self.a.handle_key(code, UP)
        self.run(STEP)
        self.press(*codes)

    def pair(self):
        """Menu > Pair a new PC > Windows (already selected)."""
        self.menu(KEY_ENTER, KEY_ENTER)

    def devices(self, *codes):
        """Menu > Devices, and these keys."""
        self.menu(KEY_DOWN, KEY_ENTER, *codes)

    def shown(self):
        """The texts on the screen."""
        d = Draw()
        getattr(self.a, "render_" + self.a.screen)(d)
        return "\n".join(d.texts)

    def line(self):
        """The main screen's status line."""
        return self.a.conn_line()[0]

    def list(self):
        """The devices airkeysd remembers: [(name, state)], in its order."""
        return [(dev["name"], dev["state"]) for dev in self.a.devices()]


class Draw(test_app.RecordingDraw):
    def ellipse(self, *args, **kw):
        pass


@unittest.skipUnless(os.name == "posix" and hasattr(socket, "AF_UNIX"), "needs Unix sockets")
class StoryHarness(unittest.TestCase):
    """What the stories share (no tests here)."""

    def around(self, remembered=True, **pc):
        """A phone, connected, that comes back by itself when it is let go of
        (Android does), and a PC, which AirKeys remembers too or not yet."""
        w = World(self)
        self.phone = Host(w, PHONE, "Phone", icon="phone", back=(0.5, 1.5, 4, 8))
        self.pc = Host(w, PC, "DESKTOP-PC", **pc)
        w.start(*[self.pc] * remembered, self.phone, connected=self.phone)
        self.assertEqual(w.line(), "Connected to Phone")
        return w

    def check_typing(self, w, host):
        """What is typed goes to this host, and to no other."""
        for other in w.hosts.values():
            other.keys.clear()
        w.press(KEY_A)
        self.assertEqual({h.name: len(h.keys) for h in w.hosts.values() if h.keys}, {host.name: 2})

    def old_airkeysd(self, w):
        """The plain way of 0.3.0: the connected, or else the last, device."""
        phone, pc = Host(w, PHONE, "Phone", icon="phone"), Host(w, PC, "DESKTOP-PC")
        w.start(phone, connected=phone)
        w.pair()
        w.run(4)
        self.assertEqual(w.a.screen, "pair")
        pc.pair()
        w.run(1)
        self.assertEqual((w.a.screen, w.line(), w.a.toast),
                         ("main", "Connected to DESKTOP-PC", "Connected to DESKTOP-PC"))
        self.assertEqual(w.list(), [("DESKTOP-PC", "connected")])
        w.devices(KEY_ENTER)
        w.run(1)
        self.assertEqual((w.a.toast, w.list()), ("Disconnected", [("DESKTOP-PC", None)]))
        w.run(8)
        w.press(KEY_A)
        w.run(1)
        self.assertEqual(w.line(), "Connected to DESKTOP-PC")
        w.devices(KEY_RIGHT, KEY_DOWN, KEY_ENTER)
        w.run(1)
        self.assertEqual((w.a.toast, w.list()), ("Forgotten: DESKTOP-PC", [("Phone", None)]))
        self.assertFalse(pc.lists)


class StoryTest(StoryHarness):
    """The stories the Devices page and the new pairing screen were made for
    (0.3.1), beginning with the owner's: a phone connected, and a PC that says
    it connected although its keyboard does not work."""

    # ------------------------------------------------------ pairing a new PC
    def test_a_pc_that_pairs_and_connects(self):
        w = self.around(remembered=False)
        w.pair()
        w.run(10)
        self.assertEqual(w.a.screen, "pair")
        self.assertIn("1. Windows: Settings > Bluetooth", w.shown())
        self.assertGreaterEqual(self.phone.refused, 4)      # it did not end pairing mode
        self.pc.pair()
        w.run(0.3)
        self.assertIn("Paired with DESKTOP-PC", w.shown())
        w.run(5)
        self.assertEqual((w.a.screen, w.line(), w.a.toast),
                         ("main", "Connected to DESKTOP-PC", "Connected to DESKTOP-PC"))
        self.assertEqual(w.calls, [])                       # it opened the keyboard itself
        self.assertEqual(w.list(), [("DESKTOP-PC", "connected"), ("Phone", None)])
        self.check_typing(w, self.pc)

    def test_a_pc_that_opens_nothing_is_called(self):
        w = self.around(remembered=False, opens=False)
        w.pair()
        w.run(1)
        self.pc.pair()
        w.run(3.5)
        self.assertIn("Paired with DESKTOP-PC\nOpening the keyboard…", w.shown())
        self.assertEqual((w.a.screen, w.calls), ("pair", []))
        w.run(2)
        self.assertEqual(set(w.calls), {"DESKTOP-PC"})
        self.assertEqual((w.a.screen, w.line(), w.a.toast),
                         ("main", "Connected to DESKTOP-PC", "Connected to DESKTOP-PC"))
        self.assertFalse([f for f in w.frames if "Phone" in f or "did not" in f], w.frames)
        w.run(10)                                           # nothing goes on
        self.assertEqual((w.line(), len(w.calls)), ("Connected to DESKTOP-PC", 2))
        self.check_typing(w, self.pc)

    def test_a_pc_that_never_opens_its_keyboard(self):
        w = self.around(remembered=False, opens=False, takes=False)
        w.pair()
        w.run(1)
        self.pc.pair()
        w.run(9)
        self.assertIn("Opening the keyboard…", w.shown())
        w.run(4)
        self.assertIn("DESKTOP-PC is paired, but its keyboard did not", w.shown())
        self.assertIn("Remove AirKeys Zero there and add it again.", w.shown())
        # The user gives up: the PC is called, never the phone, which is kept
        # out meanwhile although it tries.
        w.calls.clear()
        self.pc.on = False                                  # (it takes longer to say no)
        self.phone.refused = 0
        for seconds in (0.5, 2, 4):
            w.after(seconds, self.phone.connect)
        w.press(KEY_ESC)
        w.run(1)
        self.assertEqual((w.a.screen, w.a.toast), ("menu", ""))
        self.assertEqual(w.list(), [("DESKTOP-PC", "connecting"), ("Phone", None)])
        self.assertEqual(w.line(), "Connecting to DESKTOP-PC…")
        w.run(6)
        self.assertEqual((w.calls, self.phone.refused), (["DESKTOP-PC"], 3))
        self.assertEqual(w.list(), [("DESKTOP-PC", None), ("Phone", None)])
        # Its Bluetooth was restarted: a key press connects it.
        self.pc.on = self.pc.takes = True
        w.press(KEY_ESC, KEY_A)
        w.run(1)
        self.assertEqual((w.a.screen, w.line()), ("main", "Connected to DESKTOP-PC"))
        self.check_typing(w, self.pc)

    def test_time_is_up(self):
        for pairs in (True, False):
            w = self.around(remembered=False, opens=False, takes=False)
            w.pair()
            if pairs:
                self.pc.pair()
            w.run(179)
            self.assertEqual(w.a.screen, "pair")
            w.calls.clear()
            w.run(3)
            self.assertEqual((w.a.screen, w.a.toast),
                             ("menu", "Time is up: not connected to DESKTOP-PC" if pairs
                              else "Time is up: nothing connected"))
            self.assertEqual(set(w.calls), {"DESKTOP-PC" if pairs else "Phone"})
            self.assertFalse(w.h.adapter["Discoverable"])

    def test_forget_it_and_pair_it_again(self):
        w = self.around(remembered=False, opens=False, takes=False)
        w.pair()
        self.pc.pair()
        w.run(15)
        w.press(KEY_ESC)
        w.run(1)
        # bluetoothd would refuse it: it still has the pairing that did not work.
        w.press(KEY_DOWN, KEY_ENTER)
        self.assertEqual(w.list()[0], ("DESKTOP-PC", None))
        w.press(KEY_RIGHT, KEY_DOWN, KEY_ENTER)
        w.run(1)
        self.assertEqual(w.list(), [("Phone", None)])
        self.assertEqual(w.a.toast, "Forgotten. Remove AirKeys Zero on DESKTOP-PC too")
        w.press(KEY_ESC, KEY_ESC)
        self.pc.opens = self.pc.takes = True
        w.pair()
        self.assertTrue(self.pc.pair())
        w.run(1)
        self.assertEqual((w.a.screen, w.line()), ("main", "Connected to DESKTOP-PC"))

    def test_a_pc_that_already_uses_it_as_a_speaker(self):
        # airkeysd only guesses that this is the one, and the user may be
        # adding another: the steps stay until it connects, or till the end.
        for takes in (True, False):
            w = self.around(remembered=False, takes=takes)
            w.bluez(PC, Paired=True, Connected=True)        # (not through AirKeys)
            self.pc.lists = True
            w.pair()
            w.run(3)
            self.assertEqual((w.a.screen, w.list()), ("pair", [("Phone", None)]))
            w.run(3 if takes else 170)
            for frame in w.frames[:-1]:
                self.assertIn("1. Windows: Settings > Bluetooth", frame)
            if takes:
                self.assertEqual((w.a.screen, w.line(), w.a.toast),
                                 ("main", "Connected to DESKTOP-PC", "Connected to DESKTOP-PC"))
                self.assertEqual(w.list(), [("DESKTOP-PC", "connected"), ("Phone", None)])
            else:
                self.assertEqual(w.a.screen, "pair")
                w.run(8)
                self.assertEqual((w.a.screen, w.a.toast), ("menu", "Time is up: nothing connected"))
                self.assertEqual(w.list()[0][0], "Phone")   # it was never remembered

    # ---------------------------------------------------- choosing a device
    def test_switch_to_the_other_one_and_back(self):
        w = self.around(takes=True)
        self.pc.back = (0.2, 1)
        for chosen, other in ((self.pc, self.phone), (self.phone, self.pc)):
            w.devices(KEY_DOWN)
            self.assertEqual(w.list(), [(other.name, "connected"), (chosen.name, None)])
            self.assertIn("Enter connect · → more · Esc back", w.shown())
            other.refused = 0
            w.after(0.1, other.connect)                     # at once, while we call
            w.press(KEY_ENTER)
            self.assertEqual((w.a.screen, w.line()), ("main", "Connecting to %s…" % chosen.name))
            w.run(12)
            self.assertEqual(w.list(), [(chosen.name, "connected"), (other.name, None)])
            self.assertGreaterEqual(other.refused, 3)
            self.assertFalse([f for f in w.frames if other.name in f or "Disconnected" in f],
                             w.frames)
            self.check_typing(w, chosen)

    def test_one_that_is_off(self):
        w = self.around(on=False)
        w.devices(KEY_DOWN, KEY_ENTER)
        w.run(4)
        self.assertEqual((w.line(), w.a.toast), ("Connecting to DESKTOP-PC…", ""))
        self.assertGreaterEqual(self.phone.refused, 2)
        w.run(1.5)
        self.assertEqual(w.a.toast, "DESKTOP-PC does not answer: is it on and near?")
        self.assertIn("Disconnected", w.line())
        w.run(7)                                            # then the phone may come back
        self.assertEqual((w.line(), w.a.toast), ("Connected to Phone", ""))

    def test_ask_again_for_the_last_one(self):
        # Ctrl+Alt+Esc, ↓, Enter, Enter calls it. (Ctrl and Alt called it
        # first, and so Enter hung up.)
        w = self.around(on=False)
        self.phone.back = ()
        w.devices(KEY_DOWN, KEY_ENTER)
        w.run(12)
        for _ in range(2):                                  # each time it is told again
            w.calls.clear()
            w.devices()
            self.assertEqual((w.list()[0], w.calls), (("DESKTOP-PC", None), []))
            w.press(KEY_ENTER)
            self.assertEqual(w.line(), "Connecting to DESKTOP-PC…")
            w.run(6)
            self.assertEqual((w.a.toast, w.calls),
                             ("DESKTOP-PC does not answer: is it on and near?", ["DESKTOP-PC"]))
            w.run(8)
        self.pc.on = True
        w.devices(KEY_ENTER)
        w.run(1)
        self.assertEqual((w.line(), w.a.toast), ("Connected to DESKTOP-PC", ""))
        w.devices(KEY_ENTER)                                # and now it lets go of it
        w.run(1)
        self.assertEqual((w.list()[0], w.line()), (("DESKTOP-PC", None), "Disconnected"))

    def test_disconnected_and_left_alone(self):
        # The owner's: after "Disconnect" any key called the phone back, even
        # the ones to leave AirKeys. And Android comes back within a second.
        w = self.around()
        self.phone.back = (0.5, 1.5)
        w.devices(KEY_ENTER)
        w.run(3)
        self.assertEqual((w.a.screen, w.line()), ("main", "Disconnected"))
        self.assertGreaterEqual(self.phone.refused, 2)
        self.assertIn("Enter connect · Esc menu", w.shown())
        w.press(KEY_A, app.KEY_SPACE, 115)                  # (115: the volume)
        w.menu(KEY_ESC)                                     # Ctrl+Alt+Esc, and closed again
        w.run(20)
        w.press(KEY_A, KEY_ESC)
        self.assertEqual((w.a.screen, w.calls, w.list()[0]), ("menu", [], ("Phone", None)))
        w.press(KEY_ESC)
        self.assertEqual((w.a.screen, w.line()), ("main", "Disconnected"))
        w.press(KEY_ENTER)
        self.assertEqual(w.line(), "Connecting to Phone…")
        w.run(1)
        self.assertEqual((w.line(), set(w.calls)), ("Connected to Phone", {"Phone"}))
        self.check_typing(w, self.phone)
        # Much later the phone connects by itself: that ends it too.
        self.phone.back = ()
        w.devices(KEY_ENTER)
        w.run(30)
        self.assertEqual(w.line(), "Disconnected")
        self.phone.connect()
        w.run(1)
        self.assertEqual(w.line(), "Connected to Phone")
        self.check_typing(w, self.phone)

    def test_one_that_goes_away_by_itself(self):
        # As ever: any key calls it, but not the ones to leave AirKeys.
        w = self.around()
        self.phone.back = ()
        w.d.detach()
        w.run(1)
        self.assertEqual(w.line(), "Disconnected · press any key")
        w.menu(KEY_ESC)
        w.run(1)
        self.assertEqual((w.line(), w.calls), ("Disconnected · press any key", []))
        w.press(KEY_A)
        w.run(1)
        self.assertEqual((w.line(), set(w.calls)), ("Connected to Phone", {"Phone"}))

    def test_bluetooth_off(self):
        w = World(self)
        pc = Host(w, PC, "DESKTOP-PC")
        w.start(pc, connected=pc)
        w.radio(False)
        w.d.detach()                                        # (its channels close)
        w.run(2)
        off = "Bluetooth is off: turn it on in Settings"
        self.assertEqual(w.line(), off)
        w.press(KEY_A)
        for keys in ((KEY_ENTER,), (KEY_DOWN, KEY_ENTER, KEY_ENTER)):       # pair; that PC
            w.menu(*keys)
            self.assertEqual((w.a.screen, w.a.toast, w.calls), ("menu", off, []))
            w.run(6)
            w.press(*[KEY_ESC] * (1 if len(keys) == 1 else 2))
        w.radio(True)
        w.run(5)                                            # the last PC is called then
        self.assertEqual((w.a.screen, w.line()), ("main", "Connected to DESKTOP-PC"))

    def test_one_that_refuses_or_is_no_longer_paired(self):
        w = self.around(takes=False)
        self.phone.back = ()
        w.devices(KEY_DOWN, KEY_ENTER)
        w.run(1)
        self.assertEqual(w.a.toast, "DESKTOP-PC refused: open its Bluetooth settings")
        w.tell(PC, Paired=False)                            # (removed with bluetoothctl)
        w.run(8)
        w.devices(KEY_ENTER)
        w.run(1)
        self.assertEqual(w.a.toast, "DESKTOP-PC is no longer paired: forget it and pair it again")
        self.assertEqual(w.list(), [("DESKTOP-PC", None), ("Phone", None)])

    # --------------------------------------------------------------- forget
    def test_forget_one_that_is_not_connected(self):
        w = self.around()
        w.devices(KEY_DOWN, KEY_RIGHT, KEY_DOWN, KEY_ENTER)
        w.run(1)
        self.assertEqual((w.a.screen, w.a.toast),
                         ("menu", "Forgotten. Remove AirKeys Zero on DESKTOP-PC too"))
        self.assertEqual(w.list(), [("Phone", "connected")])    # it stays connected
        self.assertIn("Phone\nConnected", w.shown())
        self.assertNotIn((PC, "Paired"), w.h.props)
        w.d.detach()
        self.pc.connect()
        self.assertEqual(self.pc.refused, 1)
        self.assertEqual((w.d.saved["hosts"], w.d.saved["last_host"]), ([PHONE], PHONE))

    def test_forget_the_connected_one(self):
        w = self.around()
        w.devices(KEY_RIGHT, KEY_DOWN, KEY_ENTER)
        w.run(1)
        self.assertEqual((w.a.screen, w.a.toast), ("menu", "Forgotten: Phone"))
        self.assertFalse(self.phone.lists)                  # it was told
        self.assertEqual(w.list(), [("DESKTOP-PC", None)])
        w.run(10)                                           # nobody comes or is called
        self.assertEqual((w.list(), w.calls), ([("DESKTOP-PC", None)], []))
        w.press(KEY_RIGHT, KEY_DOWN, KEY_ENTER)             # and the last one left
        w.run(1)
        self.assertEqual(w.list(), [])
        self.assertIn("None yet: pair one", w.shown())
        w.run(8)
        w.press(KEY_ENTER, KEY_ENTER)
        self.pc.pair()
        w.run(1)
        self.assertEqual(w.line(), "Connected to DESKTOP-PC")

    def test_the_connected_one_drops_us(self):
        # The user removes AirKeys Zero on it, with its page open here.
        w = self.around()
        w.devices(KEY_RIGHT)
        self.assertEqual(w.a.menu_title()[1], "Phone")
        w.d.ctrl.inbox.append(test_daemon_logic.hidp.VIRTUAL_CABLE_UNPLUG_MSG)
        w.glib.fire(w.glib.one("_on_ctrl"), IO_IN)
        w.run(1)
        self.assertEqual((w.a.menu_page(), w.list()), ("connection", [("DESKTOP-PC", None)]))

    # ------------------------------------------- what stands in for airkeysd
    def test_the_fake_daemon_says_the_same(self):
        # scripts/fake_daemon.py is the smoke test's airkeysd: every key and
        # its type (what it does with them is in test_ipc and test_packaging).
        w = self.around()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "s")
            script = os.path.join(TESTS, "..", "scripts", "fake_daemon.py")
            with subprocess.Popen([sys.executable, script, path, "30"]) as proc,                     socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as sock:
                try:
                    while sock.connect_ex(path) and proc.poll() is None:
                        time.sleep(0.02)
                    sock.settimeout(10)
                    fake = app.ipc.decode_json(sock.recv(4096))
                finally:
                    proc.kill()
        real = app.ipc.decode_json(app.ipc.fitted_status(w.d.status()))

        def shape(st):
            return {k: sorted(v[0]) if k == "devices" else type(v) for k, v in st.items()}

        self.assertEqual(shape(fake), shape(real))
        self.assertEqual(fake["features"], real["features"])

    # ---------------------------------------------- an airkeysd before 0.3.1
    def test_without_the_devices_feature(self):
        w = World(self)
        status = w.d.status

        def old_status():
            new = ("devices", "pair_info", "connect_failed", "let_go")
            return dict({k: v for k, v in status().items() if k not in new}, features=["type"])

        w.d.status = old_status
        w.d.hang_up = w.d.disconnect        # (any key called the PC again)
        # (It took no addresses: the app must not send any.)
        w.d.connect_device = w.d.remembered = mock.Mock(side_effect=AssertionError("addr"))
        self.old_airkeysd(w)


@unittest.skipUnless(OTHER_TREE, "needs another version's tree in AIRKEYS_OTHER_TREE")
class OtherVersionTest(StoryHarness):
    """A package update restarts airkeysd, but the app goes on until it is
    closed: for a while the old app talks to the new airkeysd."""

    def test_its_airkeysd_with_this_app(self):
        self.old_airkeysd(World(self, daemon_tests=other_version(OTHER_TREE, "test_daemon_logic")))

    def test_its_app_with_this_airkeysd(self):
        w = World(self, app_tests=other_version(OTHER_TREE, "test_app"))
        phone = Host(w, PHONE, "Phone", icon="phone", back=(0.5, 1.5, 4, 8))
        pc = Host(w, PC, "DESKTOP-PC", opens=False)
        w.start(phone, connected=phone)
        self.assertIn("Connected to Phone", w.shown())
        w.pair()
        w.run(10)
        self.assertEqual((w.a.screen, w.line()), ("pair", "Pairing mode"))
        pc.pair()
        w.run(5)                                            # (it waits without a word)
        self.assertEqual((w.a.screen, w.line()), ("main", "Connected to DESKTOP-PC"))
        self.check_typing(w, pc)
        for line in ("Disconnected", "Connected to DESKTOP-PC"):
            w.menu(KEY_DOWN, KEY_ENTER, KEY_ENTER)          # Connection > Disconnect, Reconnect
            w.run(8)
            self.assertIn(line, w.shown())
        w.d.forget(PC)                                      # (its row moved since then)
        w.run(1)
        self.assertIn("Disconnected", w.shown())
        w.press(KEY_A)
        w.run(1)
        self.assertIn("Connected to Phone", w.shown())
        w.pair()                                            # and one that never connects
        pc.takes = False
        pc.pair()
        w.run(183)
        self.assertEqual((w.a.screen, w.d.saved["last_host"]), ("menu", PC))


if __name__ == "__main__":
    unittest.main()
