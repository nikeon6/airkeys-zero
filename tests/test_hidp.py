import os
import struct
import sys
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys import hidp, ipc  # noqa: E402

A, B = "AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02"


def event(code, params):
    """An HCI event as a raw socket gives it."""
    return bytes([0x04, code, len(params)]) + bytes(params)


def ba(addr):
    return bytes(int(x, 16) for x in reversed(addr.split(":")))


def calls(addr, link=1):                        # Connection Request (a computer; ACL)
    return event(0x04, ba(addr) + bytes([0x0C, 0x01, 0x40, link]))


def up(addr, handle=42, status=0):              # Connection Complete (ACL, not encrypted)
    return event(0x03, bytes([status]) + struct.pack("<H", handle) + ba(addr) + b"\x01\x00")


def down(handle=42, reason=0x13):               # Disconnection Complete
    return event(0x05, b"\x00" + struct.pack("<H", handle) + bytes([reason]))


def no_key(addr, status=0):                     # Command Complete: Link Key Request Negative Reply
    return event(0x0E, b"\x01\x0c\x04" + bytes([status]) + ba(addr))


def refused(addr, status=0):                    # the same of User Confirmation Request
    return event(0x0E, bytes([1, 0x2D, 0x04, status]) + ba(addr))


def io_response(addr):                          # DisplayYesNo, dedicated bonding with MITM
    return event(0x32, ba(addr) + b"\x01\x00\x03")


def io_request(addr):
    return event(0x31, ba(addr))


def key_missing(handle=42, status=6):           # Authentication Complete: it has no key
    return event(0x06, bytes([status]) + struct.pack("<H", handle))


def encrypted(handle=42, on=1, status=0):       # Encryption Change
    return event(0x08, bytes([status]) + struct.pack("<H", handle) + bytes([on]))


def pin_request(addr):
    return event(0x16, ba(addr))


def paired(addr, status=0):                     # Simple Pairing Complete
    return event(0x36, bytes([status]) + ba(addr))


class HidpTest(unittest.TestCase):
    def test_sdp_record_is_valid_xml_with_descriptor(self):
        root = ET.fromstring(hidp.sdp_record("Test & <Name>"))
        ids = {a.get("id") for a in root.findall("attribute")}
        self.assertIn("0x0206", ids)
        hexes = [t.get("value") for t in root.iter("text") if t.get("encoding") == "hex"]
        self.assertEqual(bytes.fromhex(hexes[0]), hidp.REPORT_DESCRIPTOR)

    def test_descriptor_collections_balanced(self):
        d = hidp.REPORT_DESCRIPTOR
        opens = closes = i = 0
        while i < len(d):
            prefix = d[i]
            size = {0: 0, 1: 1, 2: 2, 3: 4}[prefix & 0x03]
            if prefix & 0xFC == 0xA0:
                opens += 1
            elif prefix == 0xC0:
                closes += 1
            i += 1 + size
        self.assertEqual(i, len(d))
        self.assertEqual(opens, closes)

    def test_set_protocol_handshake(self):
        c = hidp.ControlState()
        self.assertEqual(c.handle_control(bytes([0x70])), bytes([0x00]))
        self.assertEqual(c.protocol, 0)

    def test_get_report_input(self):
        c = hidp.ControlState()
        c.current[1] = bytes([2, 0, 4, 0, 0, 0, 0, 0])
        r = c.handle_control(bytes([0x41, 0x01]))
        self.assertEqual(r, bytes([0xA1, 0x01, 2, 0, 4, 0, 0, 0, 0, 0]))

    def test_set_report_leds(self):
        c = hidp.ControlState()
        self.assertEqual(c.handle_control(bytes([0x52, 0x01, 0x02])), bytes([0x00]))
        self.assertEqual(c.leds, 0x02)

    def test_output_on_interrupt(self):
        c = hidp.ControlState()
        self.assertTrue(c.handle_output(bytes([0xA2, 0x01, 0x01])))
        self.assertEqual(c.leds, 1)

    def test_virtual_cable_unplug(self):
        c = hidp.ControlState()
        self.assertIsNone(c.handle_control(hidp.VIRTUAL_CABLE_UNPLUG_MSG))
        self.assertEqual(hidp.VIRTUAL_CABLE_UNPLUG_MSG, bytes([0x15]))
        self.assertTrue(c.unplugged)

    def test_get_protocol_and_idle_reply_with_report_type_other(self):
        c = hidp.ControlState()
        self.assertEqual(c.handle_control(bytes([0x60])), bytes([0xA0, 0x01]))
        c.handle_control(bytes([0x90, 0x05]))
        self.assertEqual(c.handle_control(bytes([0x80])), bytes([0xA0, 0x05]))

    def test_clear_reports(self):
        c = hidp.ControlState()
        c.current[hidp.REPORT_KEYBOARD] = bytes([0, 0, 4, 0, 0, 0, 0, 0])
        c.leds = 2
        c.clear_reports()
        self.assertFalse(any(c.current[hidp.REPORT_KEYBOARD]))
        self.assertEqual(len(c.current[hidp.REPORT_KEYBOARD]), 8)
        self.assertEqual(c.leds, 2)

    def test_unknown_request(self):
        self.assertEqual(hidp.ControlState().handle_control(bytes([0x30])), bytes([0x03]))


K, M, C = hidp.REPORT_KEYBOARD, hidp.REPORT_MOUSE, hidp.REPORT_CONSUMER


def drain(box):
    out = []
    while box:
        out.append(box.pop())
    return out


class OutboxTest(unittest.TestCase):
    def test_keyboard_changes_kept_in_order(self):
        box = hidp.Outbox()
        press, release = bytes([0, 0, 4, 0, 0, 0, 0, 0]), bytes(8)
        box.put(K, press)
        box.put(K, release)
        self.assertEqual(drain(box), [(K, press), (K, release)])

    def test_mouse_movement_coalesced_but_clicks_kept(self):
        box = hidp.Outbox()
        box.put(M, bytes([0, 5, 0, 0, 0]))
        box.put(M, bytes([0, 7, 1, 0, 0]))        # same buttons: replaces
        box.put(M, bytes([1, 0, 0, 0, 0]))        # button down: kept
        box.put(M, bytes([0, 0, 0, 0, 0]))        # button up: kept
        self.assertEqual(drain(box), [(M, bytes([0, 7, 1, 0, 0])), (M, bytes([1, 0, 0, 0, 0])),
                                      (M, bytes([0, 0, 0, 0, 0]))])

    def test_mouse_not_merged_across_other_reports(self):
        box = hidp.Outbox()
        box.put(M, bytes([0, 5, 0, 0, 0]))
        box.put(K, bytes(8))
        box.put(M, bytes([0, 6, 0, 0, 0]))
        self.assertEqual([rid for rid, _ in drain(box)], [M, K, M])

    def test_overflow_keeps_latest_state_of_each_report(self):
        box = hidp.Outbox(limit=4)
        box.put(C, bytes([0xE9, 0]))
        box.put(M, bytes([1, 0, 0, 0, 0]))
        for key in range(4, 8):
            box.put(K, bytes([0, 0, key, 0, 0, 0, 0, 0]))
            self.assertLessEqual(len(box), 4)
        box.put(C, bytes(2))
        self.assertLessEqual(len(box), 4)
        # In the order of each report's last change.
        self.assertEqual(drain(box), [(M, bytes([1, 0, 0, 0, 0])),
                                      (K, bytes([0, 0, 7, 0, 0, 0, 0, 0])), (C, bytes(2))])

    def test_peek_and_clear(self):
        box = hidp.Outbox()
        box.put(C, bytes([0xE9, 0]))
        self.assertEqual(box.peek(), (C, bytes([0xE9, 0])))
        self.assertEqual(len(box), 1)
        box.clear()
        self.assertFalse(box)


class PairWatchTest(unittest.TestCase):
    """The event sequences are those of BlueZ 5.82 and Linux 6.12 with an
    emulated controller (both sides), except where it says so."""
    ANEW, FAILED, OLD = hidp.PairWatch.ANEW, hidp.PairWatch.FAILED, hidp.PairWatch.OLD_KEY
    PAIRS = io_response(A), io_request(A)               # A starts a new pairing
    NO = refused(A), paired(A, 5)                       # ... and bluetoothd refuses it

    def all_told(self, *packets):
        """What is certain long after these events."""
        watch = hidp.PairWatch()
        for p in packets:
            watch.feed(p, 100.0)
        news = watch.news(1000.0)
        self.assertEqual(watch.news(2000.0), [])            # each one is told once
        return news

    def told(self, *packets):
        """The same, without the new pairings that begin."""
        return [n for n in self.all_told(*packets) if n[0] != self.ANEW]

    def test_the_key_itself_is_never_asked_for(self):
        self.assertNotIn(0x18, hidp.PAIR_EVENTS)            # Link Key Notification
        types, low, high, opcode = struct.unpack("<IIIH2x", hidp.hci_event_filter(
            hidp.PAIR_EVENTS))
        self.assertEqual((types, opcode), (1 << 4, 0))      # events only: no commands, no data
        self.assertFalse((low | high << 32) & (1 << 0x18))

    # ------------------------------------------------------ a new pairing
    def test_a_new_pairing(self):
        self.assertEqual(self.told(up(A), *self.PAIRS, paired(A), encrypted(), down()), [])

    def test_a_pairing_that_this_side_refuses(self):
        self.assertEqual(self.told(up(A), *self.PAIRS, *self.NO, down()), [(self.FAILED, A)])
        self.assertEqual(self.told(up(A), *self.PAIRS, refused(A), down(reason=8)),
                         [(self.FAILED, A)])                # (out of range in the middle)

    def test_a_pairing_that_the_pc_refuses(self):
        # It may have a good key and want a better one, which we cannot give
        # (seen: a Linux PC that asks for BT_SECURITY_HIGH). bluetoothd had not
        # said no: our pairing is not in the way.
        self.assertEqual(self.told(up(A), *self.PAIRS, paired(A, 5), down()), [])
        self.assertEqual(self.told(up(A), *self.PAIRS, down()), [])
        self.assertEqual(self.told(up(A), *self.PAIRS, refused(A, status=2), paired(A, 5)), [])
        self.assertEqual(self.told(up(A), up(B, 43), *self.PAIRS, refused(B), paired(A, 5)), [])
        # What was refused before says nothing of this one.
        self.assertEqual(self.told(up(A), refused(A), paired(A, 5), *self.PAIRS, paired(A, 5)), [])

    def test_both_are_told_at_once(self):
        watch = hidp.PairWatch()
        watch.feed(up(A), 100)
        self.assertEqual(watch.news(100), [])
        for p in self.PAIRS:
            watch.feed(p, 100)
        self.assertEqual(watch.news(100), [(self.ANEW, A)])
        watch.feed(refused(A), 100)
        self.assertEqual(watch.news(100), [])
        watch.feed(paired(A, 5), 100)
        self.assertEqual(watch.news(100), [(self.FAILED, A)])

    def test_a_link_whose_end_was_missed(self):
        # B's link has the handle A's had: what happens on it is about B.
        self.assertEqual(self.told(calls(A), up(A), calls(B), up(B), key_missing(), down()),
                         [(self.FAILED, B)])

    def test_our_call_in_the_middle_of_its_pairing(self):
        # It calls us to pair anew, but our own call to it, with the key we
        # have, goes first on that link.
        self.assertEqual(self.told(calls(A), up(A), key_missing(), down()), [(self.FAILED, A)])
        self.assertEqual(self.told(calls(A), up(A), *self.PAIRS, refused(A), key_missing()),
                         [(self.FAILED, A)])
        # We called it: it does not have a key, but nobody is adding it now.
        self.assertEqual(self.told(up(A), key_missing(), down()), [])
        self.assertEqual(self.told(calls(A), up(A, status=4), up(A), key_missing()), [])
        self.assertEqual(self.told(calls(A), up(A), down(), up(A), key_missing()), [])
        self.assertEqual(self.told(calls(B), calls(A, link=0), up(A), key_missing()), [])
        # It has another key (5), or a good one; or that was about another link.
        for other in (key_missing(status=5), key_missing(status=0), key_missing(43)):
            self.assertEqual(self.told(calls(A), up(A), other, down()), [])
        # And then it pairs.
        self.assertEqual(self.told(calls(A), up(A), key_missing(), down(), calls(A), up(A), *self.PAIRS,
                                   paired(A)), [])

    def test_who_begins_to_pair_anew(self):
        self.assertEqual(self.all_told(up(A), *self.PAIRS), [(self.ANEW, A)])
        self.assertEqual(self.all_told(up(A), no_key(A), *self.PAIRS, down()), [(self.ANEW, A)])
        self.assertEqual(self.all_told(up(A), no_key(A), io_request(A), io_response(A)), [])     # we do
        self.assertEqual(self.all_told(up(A), *self.PAIRS, down(), up(A), no_key(A)), [(self.OLD, A)])

    def test_only_the_last_try_counts(self):
        # They may all be read at once, after something kept airkeysd busy: the
        # pairing that bluetoothd has by then is the new one, a good one.
        first = (up(A),) + self.PAIRS + self.NO + (down(),)
        self.assertEqual(self.told(*first, up(A, 43), *self.PAIRS, paired(A), encrypted(43)), [])
        self.assertEqual(self.told(*first, up(A, 43), *self.PAIRS), [])     # it goes on
        self.assertEqual(self.told(*first, up(A, 43), *self.PAIRS, *self.NO), [(self.FAILED, A)])

    def test_a_device_that_just_used_its_key_did_not_lose_it(self):
        # It wants a better one, and bluetoothd says no: ours is still good.
        self.assertEqual(self.all_told(up(A), encrypted(), *self.PAIRS, *self.NO, down()), [])
        self.assertEqual(self.told(up(A), encrypted(), *self.PAIRS, refused(A), down()), [])
        # Nor does the one that paired a moment ago.
        self.assertEqual(self.told(up(A), *self.PAIRS, paired(A), encrypted(), *self.PAIRS,
                                   *self.NO), [])
        # On another link, or if that did not work, it says nothing.
        for other in (encrypted(43), encrypted(on=0), encrypted(status=5)):
            self.assertEqual(self.told(up(A), up(B, 43), other, *self.PAIRS, *self.NO),
                             [(self.FAILED, A)])

    def test_pairings_we_start(self):
        # E.g. headphones, from the desktop's settings: the kernel has no key
        # for them either, and asks us first.
        ours = up(A), no_key(A), io_request(A), io_response(A)
        for rest in ((paired(A), down()), self.NO + (down(),), (down(),)):
            self.assertEqual(self.all_told(*ours, *rest), [])
        self.assertEqual(self.told(up(A), no_key(A), io_request(A), *self.NO, down()), [])

    # ------------------------------------------------------ an old key
    def test_an_old_key(self):
        self.assertEqual(self.told(up(A), no_key(A), down()), [(self.OLD, A)])
        self.assertEqual(self.told(up(A), no_key(A)), [(self.OLD, A)])      # the link stays

    def test_an_old_key_is_certain_once_nothing_follows(self):
        watch = hidp.PairWatch()
        for p in (up(A), no_key(A), down()):
            watch.feed(p, 100)
        self.assertEqual(watch.news(100 + hidp.OLD_KEY_WAIT - 0.1), [])
        for p in (up(A), no_key(A), down()):                # it tries again
            watch.feed(p, 101)
        self.assertEqual(watch.news(100 + hidp.OLD_KEY_WAIT), [(self.OLD, A)])

    def test_an_old_key_then_a_new_pairing(self):
        # A device that gives its old key up by itself and pairs, on the same
        # link (Android up to 15) or on a new one: nothing to tell the user.
        # (From Android's source, not seen.)
        self.assertEqual(self.told(up(A), no_key(A), *self.PAIRS, paired(A), down()), [])
        self.assertEqual(self.told(up(A), no_key(A), down(), up(A), *self.PAIRS, paired(A)), [])
        self.assertEqual(self.told(up(A), no_key(A), pin_request(A), down()), [])

    def test_a_known_pc_that_reconnects(self):              # (its key is here: no negative reply)
        self.assertEqual(self.told(up(A), encrypted(), down()), [])

    # ------------------------------------------------------ the rest
    def test_links_from_before_do_not_count(self):
        # How they began is not known (they may have used a good key).
        self.assertEqual(self.told(no_key(A), down()), [])
        self.assertEqual(self.all_told(encrypted(), *self.PAIRS, *self.NO, down()), [])

    def test_two_devices_at_once(self):
        self.assertEqual(self.told(up(A, 42), up(B, 43), no_key(A), io_response(B), io_request(B),
                                   down(42), refused(B), paired(B, 5), down(43)),
                         [(self.FAILED, B), (self.OLD, A)])

    def test_a_handle_used_again(self):
        self.assertEqual(self.told(up(A), down(), up(B), encrypted(), up(A, 43), *self.PAIRS,
                                   refused(A), down(), down(43)), [(self.FAILED, A)])

    def test_an_audio_link_is_another_one(self):
        sco = event(0x03, bytes([0, 43, 0]) + ba(A) + bytes([0, 0]))
        self.assertEqual(self.told(up(A), encrypted(), sco, *self.PAIRS, *self.NO), [])
        self.assertEqual(self.told(up(A), sco, *self.PAIRS, down(43), *self.NO), [(self.FAILED, A)])

    def test_what_is_not_about_it(self):
        self.assertEqual(self.told(
            b"", b"\x04", b"\x04\x36\x07", up(A, status=4), no_key(A), down(), up(B), no_key(B, status=2),
            event(0x0E, b"\x01\x01\x10\x00" + bytes(8)),      # another command's answer
            event(0x36, b""), event(0x32, b"\x01"), event(0x05, b"\x00"), event(0x08, b"\x00"),
            event(0x04, b"\x00"), event(0x06, b"\x06"),
            event(0x05, b"\x0c\x2a\x00\x13"), b"\x02" + up(A)[1:]), [])


class IpcTest(unittest.TestCase):
    def test_mouse_clamps(self):
        m = ipc.mouse(1, 500, -500, 1)
        self.assertEqual(m, b"M" + bytes([1, 127, 0x81, 1, 0]))

    def test_json_roundtrip(self):
        self.assertEqual(ipc.decode_json(ipc.command("pair", on=True)), {"cmd": "pair", "on": True})


if __name__ == "__main__":
    unittest.main()
