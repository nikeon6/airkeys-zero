import os
import sys
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys import hidp, ipc  # noqa: E402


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


class IpcTest(unittest.TestCase):
    def test_mouse_clamps(self):
        m = ipc.mouse(1, 500, -500, 1)
        self.assertEqual(m, b"M" + bytes([1, 127, 0x81, 1, 0]))

    def test_json_roundtrip(self):
        self.assertEqual(ipc.decode_json(ipc.command("pair", on=True)), {"cmd": "pair", "on": True})


if __name__ == "__main__":
    unittest.main()
