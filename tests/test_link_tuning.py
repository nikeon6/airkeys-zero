"""airkeysd's optional mouse-link tuning (AIRKEYS_MOUSE_MIN_MS, AIRKEYS_QOS_US):
the pure pieces in hidp.py. The daemon's use of them is in test_daemon_logic."""

import os
import random
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys import hidp  # noqa: E402


def mouse(dx=0, dy=0, buttons=0, wheel=0, pan=0):
    return struct.pack("<Bbbbb", buttons, dx, dy, wheel, pan)


def fields(reports):
    return [hidp.mouse_fields(r) for r in reports]


def totals(reports):
    return [sum(f[i] for f in fields(reports)) for i in (1, 2, 3, 4)]


class MouseReportsTest(unittest.TestCase):
    def test_nothing_to_move_is_no_report(self):
        self.assertEqual(hidp.mouse_reports(0, 0, 0), [])
        self.assertEqual(hidp.mouse_reports(1, 0, 0, 0, 0), [])

    def test_in_range_is_one_report(self):
        self.assertEqual(hidp.mouse_reports(1, 127, -127, 3, -2), [mouse(127, -127, 1, 3, -2)])

    def test_large_sums_split_in_equal_steps_without_loss(self):
        for motion in [(128, 0, 0, 0), (-128, 5, 0, 0), (200, -300, 5, 0), (1000, -1000, 0, 130),
                       (-381, 381, -1, 1), (254, 0, 0, 0), (255, 0, 0, 0)]:
            out = hidp.mouse_reports(4, *motion)
            self.assertEqual(totals(out), list(motion), motion)
            self.assertTrue(all(abs(v) <= hidp.MOUSE_MAX for f in fields(out) for v in f[1:]), motion)
            self.assertTrue(all(f[0] == 4 for f in fields(out)))
            biggest = max(abs(v) for v in motion)
            self.assertEqual(len(out), -(-biggest // hidp.MOUSE_MAX), motion)   # as few as possible
            for axis in range(1, 5):
                steps = [f[axis] for f in fields(out)]
                self.assertLessEqual(max(steps) - min(steps), 1, motion)        # equal steps

    def test_add_mouse(self):
        self.assertEqual(hidp.add_mouse(mouse(5, 1, 1), mouse(-2, 3, 1, wheel=1)), mouse(3, 4, 1, 1))
        self.assertEqual(hidp.add_mouse(mouse(100), mouse(27)), mouse(127))
        self.assertIsNone(hidp.add_mouse(mouse(100), mouse(28)))
        self.assertIsNone(hidp.add_mouse(mouse(pan=-100), mouse(pan=-28)))


class MouseCoalescerTest(unittest.TestCase):
    def setUp(self):
        self.c = hidp.MouseCoalescer(0.020)

    def test_first_report_goes_at_once_then_one_per_interval(self):
        self.assertEqual(self.c.add(mouse(5, 1), 10.000), [mouse(5, 1)])
        self.assertEqual(self.c.add(mouse(3), 10.008), [])
        self.assertEqual(self.c.add(mouse(4, -2), 10.012), [])
        self.assertAlmostEqual(self.c.deadline(), 10.020)
        self.assertEqual(self.c.due(10.015), [])
        self.assertEqual(self.c.due(10.0195), [mouse(7, -2)])          # within the slack
        self.assertIsNone(self.c.deadline())
        self.assertEqual(self.c.add(mouse(1), 10.030), [])             # 10.5 ms after: held
        self.assertEqual(self.c.add(mouse(1), 10.040), [mouse(2)])     # due on its own

    def test_button_change_sends_held_motion_first(self):
        self.c.add(mouse(5), 1.0)
        self.c.add(mouse(10), 1.005)
        self.assertEqual(self.c.add(mouse(1, 1, buttons=1), 1.006),
                         [mouse(10), mouse(1, 1, buttons=1)])
        self.assertIsNone(self.c.deadline())
        self.assertEqual(self.c.add(mouse(2, buttons=1), 1.010), [])   # dragging: merged too
        self.assertEqual(self.c.add(mouse(buttons=0), 1.011), [mouse(2, buttons=1), mouse()])

    def test_out_of_range_change_is_split(self):
        # -128 is outside the report's range (an odd client): still all of it.
        self.assertEqual(self.c.add(mouse(-128, buttons=1), 1.0), [mouse(-64, buttons=1)] * 2)

    def test_zero_motion_sends_nothing(self):
        self.assertEqual(self.c.add(mouse(), 1.0), [])
        self.assertIsNone(self.c.deadline())
        self.assertEqual(self.c.take(1.0), [])

    def test_take_hands_over_everything_now(self):
        self.c.add(mouse(1), 1.0)
        self.c.add(mouse(100), 1.001)
        self.c.add(mouse(100), 1.002)
        out = self.c.take(1.002)
        self.assertEqual(fields(out), [(0, 100, 0, 0, 0)] * 2)
        self.assertEqual(self.c.add(mouse(1), 1.010), [])               # a new interval from now

    def test_reset_forgets_buttons_and_motion(self):
        self.c.add(mouse(buttons=1), 1.0)
        self.c.add(mouse(9, buttons=1), 1.001)
        self.c.reset()
        self.assertIsNone(self.c.deadline())
        self.assertEqual(self.c.add(mouse(buttons=1), 1.002), [mouse(buttons=1)])

    def test_random_sequences_lose_and_reorder_nothing(self):
        rng = random.Random(20261202)
        for _ in range(300):
            interval = rng.choice([0.008, 0.016, 0.020, 0.030])
            c = hidp.MouseCoalescer(interval)
            now, buttons, given = 0.0, 0, [0, 0, 0, 0]
            sent, events = [], []                 # events: (time, how, reports)
            changes_in = []                       # (buttons, motion given before the change)
            for _ in range(rng.randint(1, 80)):
                now += rng.choice([0.001, 0.004, 0.012, 0.012, 0.025])
                due = c.deadline()
                if due is not None and due <= now:        # the daemon's timer
                    events.append((due, "timer", c.due(due)))
                if rng.random() < 0.15:
                    buttons = rng.randint(0, 3)
                motion = [rng.randint(-128, 127), rng.randint(-128, 127), rng.randint(-3, 3), 0]
                if buttons != (changes_in[-1][0] if changes_in else 0):
                    changes_in.append((buttons, list(given)))
                given = [g + m for g, m in zip(given, motion)]
                events.append((now, "add", c.add(mouse(motion[0], motion[1], buttons, motion[2]), now)))
            events.append((now, "end", c.take(now)))
            for _, _, out in events:
                sent += out
            # No motion lost, every report in range.
            self.assertEqual(totals(sent), given)
            self.assertTrue(all(abs(v) <= hidp.MOUSE_MAX for f in fields(sent) for v in f[1:]))
            # Button changes in order, each after exactly the motion given before it.
            changes_out, before, state = [], [0, 0, 0, 0], 0
            for f in fields(sent):
                if f[0] != state:
                    changes_out.append((f[0], list(before)))
                    state = f[0]
                before = [b + v for b, v in zip(before, f[1:])]
            self.assertEqual(changes_out, changes_in)
            # Motion alone never goes out sooner than an interval after the last report.
            last = None
            for t, how, out in events:
                if not out:
                    continue
                change = any(f[0] != (fields(out)[0][0]) for f in fields(out)) or (
                    how == "add" and last is not None and fields(out)[-1][0] != last[1])
                if not change and how != "end" and last is not None:
                    self.assertGreaterEqual(t + c.SLACK, last[0] + interval - 1e-9)
                last = (t, fields(out)[-1][0])


class OutboxAddMotionTest(unittest.TestCase):
    def test_default_replaces_queued_motion_as_before(self):
        box = hidp.Outbox()
        box.put(hidp.REPORT_MOUSE, mouse(5))
        box.put(hidp.REPORT_MOUSE, mouse(3))
        self.assertEqual(box.queue, [(hidp.REPORT_MOUSE, mouse(3))])

    def test_add_motion_merges_without_loss(self):
        box = hidp.Outbox(add_motion=True)
        box.put(hidp.REPORT_MOUSE, mouse(5, 1))
        box.put(hidp.REPORT_MOUSE, mouse(3, -4))
        self.assertEqual(box.queue, [(hidp.REPORT_MOUSE, mouse(8, -3))])
        box.put(hidp.REPORT_MOUSE, mouse(120))                 # would not fit: queued after
        box.put(hidp.REPORT_MOUSE, mouse(buttons=1))           # a click is its own report
        box.put(hidp.REPORT_MOUSE, mouse(2, buttons=1))        # (merged into it, as before)
        self.assertEqual([p for _, p in box.queue], [mouse(8, -3), mouse(120), mouse(2, buttons=1)])
        self.assertEqual(totals([p for _, p in box.queue]), [130, -3, 0, 0])
        box.put(hidp.REPORT_KEYBOARD, bytes(8))
        box.put(hidp.REPORT_MOUSE, mouse(1, buttons=1))        # not across another report
        self.assertEqual(len(box), 5)

    def test_overflow_keeps_all_the_motion(self):
        # A link stalled for seconds: past the limit the queue collapses to
        # the latest report of each kind, and the mouse's carries everything
        # queued, so the pointer still ends where it was moved.
        box = hidp.Outbox(limit=4, add_motion=True)
        for key in range(10):
            box.put(hidp.REPORT_KEYBOARD, bytes([0, 0, 4 + key, 0, 0, 0, 0, 0]))
            box.put(hidp.REPORT_MOUSE, mouse(10, -3, wheel=1))
            self.assertLessEqual(len(box), 4)
        self.assertEqual(totals([p for rid, p in box.queue if rid == hidp.REPORT_MOUSE]),
                         [100, -30, 10, 0])
        self.assertEqual(box.queue[0], (hidp.REPORT_KEYBOARD, bytes([0, 0, 13, 0, 0, 0, 0, 0])))

    def test_overflow_motion_beyond_one_report(self):
        box = hidp.Outbox(limit=4, add_motion=True)
        for _ in range(6):
            box.put(hidp.REPORT_MOUSE, mouse(100, buttons=1))   # each one its own entry
            box.put(hidp.REPORT_KEYBOARD, bytes(8))
        mice = [p for rid, p in box.queue if rid == hidp.REPORT_MOUSE]
        self.assertEqual(totals(mice), [600, 0, 0, 0])
        self.assertTrue(all(abs(f[1]) <= hidp.MOUSE_MAX and f[0] == 1 for f in fields(mice)))
        # Still bounded by the movement, and collapsing again keeps it.
        box.put(hidp.REPORT_CONSUMER, bytes(2))
        self.assertEqual(totals([p for rid, p in box.queue if rid == hidp.REPORT_MOUSE]),
                         [600, 0, 0, 0])

    def test_overflow_with_no_net_motion_keeps_the_buttons(self):
        box = hidp.Outbox(limit=2, add_motion=True)
        box.put(hidp.REPORT_MOUSE, mouse(5))
        box.put(hidp.REPORT_KEYBOARD, bytes(8))
        box.put(hidp.REPORT_MOUSE, mouse(-5, buttons=2))
        self.assertEqual(box.queue, [(hidp.REPORT_KEYBOARD, bytes(8)),
                                     (hidp.REPORT_MOUSE, mouse(buttons=2))])

    def test_overflow_without_add_motion_is_unchanged(self):
        box = hidp.Outbox(limit=4)
        for _ in range(10):
            box.put(hidp.REPORT_KEYBOARD, bytes(8))
            box.put(hidp.REPORT_MOUSE, mouse(10))
        self.assertEqual(box.queue, [(hidp.REPORT_KEYBOARD, bytes(8)),
                                     (hidp.REPORT_MOUSE, mouse(10))])


class QosPacketsTest(unittest.TestCase):
    # Captured on the device: the command "hcitool cmd 0x02 0x0007 0B 00 00 01
    # 00 00 00 00 00 00 00 00 10 27 00 00 ff ff ff ff" sent, and the answers.
    COMMAND = bytes.fromhex("01 07 08 14 0b 00 00 01 00 00 00 00 00 00 00 00 10 27 00 00 ff ff ff ff")
    STATUS = bytes.fromhex("04 0f 04 00 01 07 08")
    COMPLETE = bytes.fromhex("04 0d 15 00 0b 00 00 01 00 23 00 00 00 00 00 00 10 27 00 00 ff ff ff ff")

    def test_qos_setup_command_matches_the_tested_one(self):
        self.assertEqual(hidp.qos_setup_command(0x000B, 10000), self.COMMAND)
        self.assertEqual(hidp.OP_QOS_SETUP, 0x0807)
        other = hidp.qos_setup_command(0x0F0B, 12500)
        self.assertEqual(other[4:6], bytes([0x0B, 0x0F]))
        self.assertEqual(other[16:20], struct.pack("<I", 12500))
        self.assertEqual(len(other), 4 + 20)
        self.assertEqual(hidp.qos_setup_command(0xF00B, 1)[4:6], bytes([0x0B, 0x00]))   # 12 bits

    def test_conn_info_request(self):
        buf = hidp.conn_info_request("12:34:56:78:9a:BC")
        self.assertIsInstance(buf, bytearray)
        self.assertEqual(len(buf), 8 + 16)
        self.assertEqual(bytes(buf[:8]), bytes.fromhex("bc 9a 78 56 34 12 01 00"))
        self.assertEqual(bytes(buf[8:]), bytes(16))
        for bad in ("12:34:56", "12:34:56:78:9A:BC:DE", "nope"):
            with self.assertRaises(ValueError):
                hidp.conn_info_request(bad)

    def test_conn_info_handle(self):
        buf = hidp.conn_info_request("12:34:56:78:9A:BC")
        buf[8:10] = bytes([0x0B, 0x30])          # handle 0x000b with flag bits above
        self.assertEqual(hidp.conn_info_handle(buf), 0x000B)

    def test_event_filter(self):
        f = hidp.hci_event_filter((hidp.EVT_CMD_STATUS, hidp.EVT_QOS_SETUP_COMPLETE), hidp.OP_QOS_SETUP)
        self.assertEqual(len(f), 16)
        self.assertEqual(struct.unpack("<IIIH2x", f), (1 << 4, (1 << 0x0F) | (1 << 0x0D), 0, 0x0807))
        self.assertEqual(struct.unpack("<IIIH2x", hidp.hci_event_filter([0x3E]))[1:3], (0, 1 << 30))

    def test_qos_reply(self):
        self.assertEqual(hidp.qos_reply(self.STATUS, 0x0B), ("status", 0))
        kind, done = hidp.qos_reply(self.COMPLETE, 0x0B)
        self.assertEqual(kind, "done")
        self.assertEqual(done, {"status": 0, "service_type": 1, "token_rate": 8960,
                                "peak_bandwidth": 0, "latency": 10000,
                                "delay_variation": 0xFFFFFFFF})
        self.assertIsNone(hidp.qos_reply(self.COMPLETE, 0x0C))                    # another link
        self.assertEqual(hidp.qos_reply(bytes.fromhex("04 0f 04 0c 01 07 08"), 0x0B), ("status", 0x0C))
        for other in (bytes.fromhex("04 0f 04 00 01 05 04"),   # another command's status
                      bytes.fromhex("04 0e 04 01 07 08 00"),   # a Command Complete
                      self.COMPLETE[:-1],                      # cut short
                      self.COMMAND, b"", b"\x04", b"\x04\x0d"):
            self.assertIsNone(hidp.qos_reply(other, 0x0B), other.hex())


if __name__ == "__main__":
    unittest.main()
