import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys import ipc  # noqa: E402


class FakeSock:
    """Takes messages until `room` runs out, then raises EAGAIN."""

    def __init__(self, room=1000):
        self.room = room
        self.sent = []
        self.dead = False

    def send(self, msg):
        if self.dead:
            raise BrokenPipeError()
        if self.room <= 0:
            raise BlockingIOError()
        self.room -= 1
        self.sent.append(msg)
        return len(msg)


class OutboxTest(unittest.TestCase):
    def test_sends_directly_when_there_is_room(self):
        box, sock = ipc.Outbox(), FakeSock()
        box.send(sock, ipc.keyboard(bytes(8)))
        self.assertEqual(sock.sent, [ipc.keyboard(bytes(8))])
        self.assertEqual(len(box), 0)

    def test_eagain_queues_in_order_and_flush_sends_later(self):
        box, sock = ipc.Outbox(), FakeSock(room=0)
        down = ipc.keyboard(bytes([0, 0, 4, 0, 0, 0, 0, 0]))
        up = ipc.keyboard(bytes(8))
        box.send(sock, down)             # EAGAIN is not an error
        box.send(sock, up)
        self.assertEqual(sock.sent, [])
        self.assertEqual(len(box), 2)
        sock.room = 10
        box.flush(sock)
        self.assertEqual(sock.sent, [down, up])
        self.assertEqual(len(box), 0)

    def test_new_message_waits_behind_the_backlog(self):
        box, sock = ipc.Outbox(), FakeSock(room=0)
        box.send(sock, b"K1")
        sock.room = 1                    # room for one more, but K1 goes first
        box.send(sock, b"K2")
        self.assertEqual(sock.sent, [b"K1"])
        box.flush(sock)
        self.assertEqual(sock.sent, [b"K1"])
        sock.room = 1
        box.flush(sock)
        self.assertEqual(sock.sent, [b"K1", b"K2"])

    def test_motion_is_dropped_while_backed_up_but_buttons_and_wheel_kept(self):
        box, sock = ipc.Outbox(), FakeSock(room=0)
        box.send(sock, ipc.mouse(1))                 # button down: kept
        box.send(sock, ipc.mouse(1, 5, 5))           # motion: dropped
        box.send(sock, ipc.mouse(1, wheel=1))        # wheel: kept
        box.send(sock, ipc.mouse(0, 3, 0))           # button change with motion: kept
        self.assertEqual(list(box.queue), [ipc.mouse(1), ipc.mouse(1, wheel=1), ipc.mouse(0, 3, 0)])

    def test_first_motion_is_queued(self):
        box, sock = ipc.Outbox(), FakeSock(room=0)
        box.send(sock, ipc.mouse(0, 1, 0))
        self.assertEqual(len(box), 1)

    def test_too_long_backlog_counts_as_dead(self):
        box, sock = ipc.Outbox(), FakeSock(room=0)
        with self.assertRaises(OSError):
            for _ in range(ipc.Outbox.LIMIT + 1):
                box.send(sock, b"K")
        self.assertEqual(len(box), 0)

    def test_dead_socket_raises(self):
        box, sock = ipc.Outbox(), FakeSock()
        sock.dead = True
        with self.assertRaises(OSError) as cm:
            box.send(sock, b"K")
        self.assertNotIsInstance(cm.exception, BlockingIOError)

    def test_flush_stops_at_deadline(self):
        box, sock = ipc.Outbox(), FakeSock(room=0)
        box.send(sock, b"K")
        sock.room = 5
        box.flush(sock, deadline=0)      # already past: nothing sent
        self.assertEqual(sock.sent, [])


@unittest.skipUnless(hasattr(socket, "AF_UNIX") and hasattr(socket, "SOCK_SEQPACKET"),
                     "needs Unix SOCK_SEQPACKET sockets")
class ConnectTest(unittest.TestCase):
    def test_connect_is_non_blocking(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "s")
            server = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            server.bind(path)
            server.listen(1)
            try:
                s = ipc.connect(path)
                self.assertEqual(s.gettimeout(), 0.0)
                s.close()
            finally:
                server.close()

    def test_the_largest_typing_message_is_one_packet(self):
        a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        try:
            msg = ipc.typing(1, [press(4), bytes(8)] * (ipc.MAX_TYPE_REPORTS // 2))
            a.send(msg)
            self.assertEqual(b.recv(4096), msg)
        finally:
            a.close()
            b.close()

    def test_connect_failure_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(OSError):
                ipc.connect(os.path.join(tmp, "missing"))


class MessageTest(unittest.TestCase):
    def test_mouse_clamps(self):
        self.assertEqual(ipc.mouse(1, 500, -500), b"M\x01\x7f\x81\x00\x00")

    def test_command_round_trip(self):
        self.assertEqual(ipc.decode_json(ipc.command("pair", on=False)), {"cmd": "pair", "on": False})

    def test_pc_system_commands_round_trip(self):
        self.assertEqual(ipc.decode_json(ipc.command("pair", on=True, system="linux")),
                         {"cmd": "pair", "on": True, "system": "linux"})
        self.assertEqual(ipc.decode_json(ipc.command("system", value="linux")),
                         {"cmd": "system", "value": "linux"})

    def test_status_round_trip(self):
        st = {"state": "idle", "last_host": "PC", "system": "linux", "pcs": 2}
        self.assertEqual(ipc.decode_json(ipc.status(**st)), st)
        self.assertEqual(ipc.decode_json(ipc.status(state="idle", system=None))["system"], None)

    def test_garbage_is_none(self):
        for msg in (b"J{", b"J\xff", b"J"):
            self.assertIsNone(ipc.decode_json(msg))


def press(usage, mods=0):
    return bytes([mods, 0, usage, 0, 0, 0, 0, 0])


class TypingMessageTest(unittest.TestCase):
    def test_encoding(self):
        reports = [press(4), bytes(8), press(5, 2), bytes(8)]
        msg = ipc.typing(0x1234, reports)
        self.assertEqual(msg, b"T\x34\x12" + b"".join(reports))
        self.assertEqual(len(msg), 3 + 8 * 4)

    def test_reports_may_be_any_bytes_like(self):
        self.assertEqual(ipc.typing(1, [bytearray(8), list(press(4))]),
                         b"T\x01\x00" + bytes(8) + press(4))

    def test_500_reports_fit_in_4003_bytes(self):
        msg = ipc.typing(7, [press(4)] * ipc.MAX_TYPE_REPORTS)
        self.assertEqual(ipc.MAX_TYPE_REPORTS, 500)
        self.assertEqual(len(msg), 4003)
        self.assertLessEqual(len(msg), 4096)      # both ends recv(4096)

    def test_bad_lists_raise(self):
        for reports in ([], [press(4)] * 501, [bytes(7)], [bytes(9)],
                        [press(4), bytes(8), b""]):
            with self.subTest(n=len(reports)), self.assertRaises(ValueError):
                ipc.typing(1, reports)

    def test_bad_batch_ids_raise(self):
        for batch_id in (-1, 0x10000, 1.5, "1", None):
            with self.subTest(batch_id=batch_id), self.assertRaises(ValueError):
                ipc.typing(batch_id, [press(4)])
        self.assertEqual(ipc.typing(0, [press(4)])[1:3], b"\x00\x00")
        self.assertEqual(ipc.typing(0xFFFF, [press(4)])[1:3], b"\xff\xff")

    def test_errors_never_carry_the_reports(self):
        # The reports are the dictated text: an error message (which may be
        # logged) must not show them.
        secret = bytes([0x00, 0x00, 0x16, 0x08, 0x06, 0x15, 0x08, 0x17])   # s e c r e t
        for reports in ([secret] * 501, [secret, secret[:5]]):
            with self.assertRaises(ValueError) as cm:
                ipc.typing(1, reports)
            text = str(cm.exception)
            self.assertNotIn(repr(secret), text)
            self.assertNotIn(secret.hex(), text)

    def test_decode_round_trip(self):
        reports = [press(i) for i in range(4, 40)]
        self.assertEqual(ipc.decode_typing(ipc.typing(65535, reports)), (65535, reports))
        self.assertEqual(ipc.decode_typing(ipc.typing(3, [bytes(8)] * 500)),
                         (3, [bytes(8)] * 500))

    def test_decode_refuses_malformed(self):
        for msg in (b"", b"T", b"T\x01", b"T\x01\x00", b"T\x01\x00" + bytes(7),
                    b"T\x01\x00" + bytes(9), b"T\x01\x00" + bytes(8 * 501),
                    b"K\x01\x00" + bytes(8)):
            with self.subTest(n=len(msg)):
                self.assertIsNone(ipc.decode_typing(msg))

    def test_typed_event(self):
        ev = ipc.decode_json(ipc.typed(9, ipc.TYPED_LOST, 3))
        self.assertEqual(ev, {"ev": "typed", "id": 9, "result": "lost", "sent": 3})
        self.assertTrue(ipc.is_event(ev))
        self.assertEqual(ipc.TYPED_RESULTS, ("done", "cancelled", "lost", "nolink"))

    def test_statuses_are_not_events(self):
        self.assertFalse(ipc.is_event({"state": "idle", "features": ["type"]}))
        self.assertFalse(ipc.is_event(None))
        self.assertFalse(ipc.is_event(["ev"]))

    def test_type_stop_command(self):
        self.assertEqual(ipc.decode_json(ipc.command(ipc.TYPE_STOP)), {"cmd": "type_stop"})
        self.assertEqual(ipc.FEATURE_TYPE, "type")

    def test_app_outbox_keeps_typing_messages(self):
        # A T message waits in the app's outbox like a key (never dropped as
        # stale motion).
        box, sock = ipc.Outbox(), FakeSock(room=0)
        msg = ipc.typing(1, [press(4), bytes(8)])
        box.send(sock, msg)
        box.send(sock, ipc.mouse(0, 3, 0))
        sock.room = 10
        box.flush(sock)
        self.assertEqual(sock.sent[0], msg)


def full_status(name):
    """The largest status airkeysd has: every device there can be, all with
    this name, and everything else in use."""
    addr = "00:11:22:33:44:%02X"
    return {"state": "connecting", "host": name, "addr": addr % 0, "last_host": name,
            "system": "windows", "pcs": 100, "leds": 255, "passkey": "9" * 16,
            "error": "hid_listen", "adapter": name, "version": "10.10.10~beta10",
            "features": [ipc.FEATURE_TYPE, ipc.FEATURE_DEVICES],
            "devices": [{"addr": addr % i, "state": ipc.DEVICE_CONNECTING, "name": name[:ipc.MAX_NAME]}
                        for i in range(ipc.MAX_DEVICES)],
            "pair_info": {"stage": ipc.PAIR_NO_KEYBOARD, "addr": addr % 1, "name": name[:ipc.MAX_NAME]},
            "connect_failed": {"addr": addr % 2, "why": ipc.FAILED_UNPAIRED,
                               "name": name[:ipc.MAX_NAME]}, "let_go": False}


def names(st):
    return ([st["host"], st["last_host"], st["adapter"], st["pair_info"]["name"],
             st["connect_failed"]["name"]] + [d["name"] for d in st["devices"]])


class DevicesMessageTest(unittest.TestCase):
    def test_the_words_of_the_contract(self):
        self.assertEqual((ipc.FEATURE_DEVICES, ipc.MAX_DEVICES, ipc.MAX_NAME), ("devices", 12, 48))
        self.assertEqual(ipc.PAIR_STAGES, ("paired", "opening", "no_keyboard", "stale_pc", "retry"))
        self.assertEqual(ipc.FAILED_WHYS, ("away", "refused", "unpaired"))
        self.assertEqual((ipc.DEVICE_CONNECTED, ipc.DEVICE_CONNECTING), ("connected", "connecting"))
        self.assertEqual(ipc.MAX_STATUS, 4096)        # every app's recv()

    def test_commands_with_an_address_round_trip(self):
        for cmd in ("connect", "forget"):
            self.assertEqual(ipc.decode_json(ipc.command(cmd, addr="00:11:22:33:44:55")),
                             {"cmd": cmd, "addr": "00:11:22:33:44:55"})

    def test_a_status_that_fits_is_left_alone(self):
        for name in ("DESKTOP-PC", "Port\u00e1til de la oficina", "x" * 120):
            st = full_status(name)
            self.assertEqual(ipc.fitted_status(st), ipc.status(**st))
            self.assertLessEqual(len(ipc.fitted_status(st)), ipc.MAX_STATUS)
        self.assertEqual(ipc.decode_json(ipc.fitted_status({"state": "idle"})), {"state": "idle"})

    def test_every_status_fits_whatever_the_names_are(self):
        # A BlueZ name has up to 248 bytes: as JSON, a character takes up to 12.
        for char in ("\U0001F600", "\u4f60", "\u00f1", "\x01", '"', "\\", "x"):
            name = char * (248 // len(char.encode()))
            st = full_status(name)
            msg = ipc.fitted_status(st)
            self.assertLessEqual(len(msg), 4096, ascii(char))
            out = ipc.decode_json(msg)
            for cut in names(out):
                self.assertTrue(name.startswith(cut) and len(cut) >= 12, ascii(cut))
            # Only names are cut, and the status given is not changed.
            self.assertEqual(st, full_status(name))
            self.assertEqual([d["addr"] for d in out["devices"]], [d["addr"] for d in st["devices"]])
            for key in set(st) - {"host", "last_host", "adapter", "pair_info", "connect_failed",
                                  "devices"}:
                self.assertEqual(out[key], st[key])
        self.assertGreater(len(ipc.status(**full_status("\U0001F600" * 62))), 4096)

    def test_names_are_cut_no_more_than_needed(self):
        st = full_status("\u4f60" * 82)               # 6 bytes a character
        out = ipc.decode_json(ipc.fitted_status(st))
        n = {len(name) for name in names(out)}
        self.assertEqual(n, {24})
        st["devices"] = st["devices"][:5]
        out = ipc.decode_json(ipc.fitted_status(st))
        self.assertEqual({len(name) for name in names(out)}, {48})

    def test_statuses_without_devices_or_a_name(self):
        name = "\U0001F600" * 400                     # (a damaged state file)
        st = {"state": "idle", "host": None, "last_host": name, "adapter": None,
              "devices": [], "pair_info": None, "connect_failed": None}
        out = ipc.decode_json(ipc.fitted_status(st))
        self.assertEqual(out, dict(st, last_host=name[:48]))
        self.assertLessEqual(len(ipc.fitted_status({"last_host": name})), 4096)


@unittest.skipUnless(hasattr(socket, "AF_UNIX") and hasattr(socket, "SOCK_SEQPACKET")
                     and os.name == "posix", "needs Unix seqpacket sockets")
class FakeDaemonDevicesTest(unittest.TestCase):
    """scripts/fake_daemon.py (the smoke test's airkeysd) has the devices and
    the pairing stages. (Its typing is tested in test_packaging.)"""

    def setUp(self):
        script = os.path.join(os.path.dirname(__file__), "..", "scripts", "fake_daemon.py")
        with open(script) as f:
            source = f.read()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # The same one, a few times faster.
        for line, fast in (("CALL_SECONDS = 2 ", "CALL_SECONDS = 0.2 "),
                           ("STAGE_SECONDS = 3 ", "STAGE_SECONDS = 0.3 ")):
            self.assertEqual(source.count(line), 1)
            source = source.replace(line, fast)
        copy, path = os.path.join(tmp.name, "fake.py"), os.path.join(tmp.name, "s")
        self.path = path
        with open(copy, "w") as f:
            f.write(source)
        proc = subprocess.Popen([sys.executable, copy, path, "30"])
        self.addCleanup(proc.wait, 5)
        self.addCleanup(proc.kill)
        for _ in range(100):
            if os.path.exists(path):
                break
            time.sleep(0.05)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(self.sock.close)
        self.sock.connect(path)
        self.sock.settimeout(5)
        self.first = self.receive()

    def receive(self):
        return json.loads(self.sock.recv(4096)[1:])

    def until(self, test):
        """The next status that passes test."""
        while True:
            st = self.receive()
            if test(st):
                return st

    def ask(self, cmd, **kw):
        self.sock.send(ipc.command(cmd, **kw))

    def test_the_devices_page(self):
        st = self.first
        self.assertEqual(st["features"], [ipc.FEATURE_TYPE, ipc.FEATURE_DEVICES])
        self.assertEqual([(d["name"], d["state"]) for d in st["devices"]],
                         [("DESKTOP-PC", "connected"), ("LAPTOP", None), ("PHONE", None)])
        desktop, laptop, phone = [d["addr"] for d in st["devices"]]
        self.assertEqual((st["addr"], st["pair_info"], st["connect_failed"]), (desktop, None, None))
        self.ask("connect", addr=laptop)
        st = self.receive()
        self.assertEqual((st["state"], st["host"], st["devices"][0]["state"]),
                         ("connecting", None, "connecting"))
        st = self.until(lambda st: st["state"] != "connecting")
        self.assertEqual((st["state"], st["addr"]), ("connected", laptop))
        self.ask("connect", addr=phone)
        st = self.until(lambda st: st["connect_failed"])
        self.assertEqual(st["connect_failed"], {"addr": phone, "name": "PHONE", "why": "away"})
        self.assertEqual(st["state"], "idle")
        self.ask("connect", addr="nonsense")
        self.assertEqual(self.receive(), st)
        self.ask("forget", addr=phone)
        st = self.receive()
        self.assertEqual([d["addr"] for d in st["devices"]], [laptop, desktop])
        self.assertIsNone(st["connect_failed"])
        # A key press brings the last one back, Ctrl and Alt alone do not.
        self.sock.send(ipc.keyboard(bytes([5, 0, 0, 0, 0, 0, 0, 0])))
        self.ask("status")
        self.assertEqual(self.receive()["state"], "idle")
        self.sock.send(ipc.keyboard(bytes([0, 0, 4, 0, 0, 0, 0, 0])))
        self.until(lambda st: st["addr"] == laptop)
        self.ask("disconnect")
        self.assertEqual(self.receive()["state"], "idle")

    def test_after_disconnect_no_key_calls_a_device(self):
        self.assertIs(self.first["let_go"], False)

        def key():
            self.sock.send(ipc.keyboard(bytes([0, 0, 4, 0, 0, 0, 0, 0])))
            self.ask("status")
            st = self.receive()
            return st["state"], st["let_go"]

        self.ask("disconnect")
        self.assertIs(self.receive()["let_go"], True)
        self.assertEqual(key(), ("idle", True))
        self.ask("pair", on=True, system="android")
        self.assertEqual(self.receive()["let_go"], False)
        self.ask("pair", on=False)
        st = self.until(lambda st: st["state"] != "pairing")
        self.assertEqual((st["state"], st["let_go"]), ("idle", True))     # not called back
        self.ask("connect")
        st = self.until(lambda st: st["state"] == "connecting")
        self.assertIs(st["let_go"], False)
        self.until(lambda st: st["state"] == "connected")
        self.ask("disconnect")
        self.assertIs(self.receive()["let_go"], True)
        self.sock.close()                             # AirKeys is closed and opened again
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(self.sock.close)
        time.sleep(0.2)
        self.sock.connect(self.path)
        self.sock.settimeout(5)
        self.assertIs(self.receive()["let_go"], False)
        self.sock.send(ipc.keyboard(bytes([0, 0, 4, 0, 0, 0, 0, 0])))
        self.assertEqual(self.receive()["state"], "connecting")

    def test_every_pairing_stage(self):
        self.ask("pair", on=True, system="linux")
        stages = []
        while True:
            st = self.receive()
            if st["state"] != "pairing":
                break
            stage = st["pair_info"] and st["pair_info"]["stage"]
            if stage not in stages:
                stages.append(stage)
        self.assertEqual(stages, [None] + list(ipc.PAIR_STAGES))
        self.assertEqual((st["state"], st["host"], st["system"], len(st["devices"])),
                         ("connected", "NEW-PC", "linux", 4))
        self.ask("pair", on=True)
        self.assertEqual(self.receive()["state"], "pairing")
        self.ask("pair", on=False)
        self.until(lambda st: st["state"] == "connected")


if __name__ == "__main__":
    unittest.main()
