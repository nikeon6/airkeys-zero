import os
import socket
import sys
import tempfile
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


if __name__ == "__main__":
    unittest.main()
