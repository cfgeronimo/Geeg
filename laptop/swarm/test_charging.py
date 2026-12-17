"""Charging rotation rule, charge readings and the USB drop log (no phones)."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import charging as c
import phonelog


class RotationTest(unittest.TestCase):
    def ph(self, **levels):
        return [{"id": k, "level": v} for k, v in levels.items()]

    def test_lowest_first_up_to_three(self):
        self.assertEqual(c.plan(self.ph(P1=50, P2=30, P3=45, P4=35, P5=55), 3), {"P2", "P4", "P3"})

    def test_under_25_always_charges_even_past_the_limit(self):
        self.assertEqual(c.plan(self.ph(P1=10, P2=20, P3=22, P4=24, P5=30), 3), {"P1", "P2", "P3", "P4"})

    def test_above_60_yields(self):
        self.assertEqual(c.plan(self.ph(P1=61, P2=79, P3=40), 3), {"P3"})

    def test_unknown_level_is_left_alone(self):
        self.assertEqual(c.plan([{"id": "P1", "level": None}], 3), set())

    def test_rotation_is_off_by_default(self):
        self.assertFalse(c.ROTATION_ON)


class ReadingTest(unittest.TestCase):
    def test_parse_and_draw_line(self):
        r1 = c.parse("l=31 s=Charging i=-13000 u=")
        r2 = c.parse("l=78 s=Charging i=-582000 u=509945")
        r3 = c.parse("l=80 s=NotCharging i=120000 u=0")
        self.assertEqual((r1["battery_ma"], r1["usb_ma"]), (13, None))
        self.assertEqual((r2["battery_ma"], r2["usb_ma"]), (582, 509))
        line = c.draw_line({"P1": r1, "P7": r2, "P5": r3})
        self.assertIn("total 522 mA", line)
        self.assertIn("low and barely charging: P1 31% 13 mA", line)

    def test_usb_drops_and_returns_are_logged(self):
        w = c.UsbWatch()
        self.assertEqual(w.update({"P1", "P2"}), [])
        ev = w.update({"P1"}, now=0)
        self.assertTrue(ev[0].startswith("P2 gone"))
        self.assertTrue(w.update({"P1", "P2"})[0].startswith("P2 back"))

    def test_once_reads_only_connected_phones(self):
        workers = {"P1": {"serial": "a"}, "P2": {"serial": "b"}}
        logs = []

        def adb(serial, *args):
            if serial is None:
                return "List of devices attached\na\tdevice\nb\toffline\n"
            return "l=50 s=Charging i=-400000 u=450000"
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(phonelog, "ROOT", Path(tmp) / "workers"):
            out = c.once(workers, adb, c.UsbWatch(), log=logs.append)       # phone logs go to a temp dir only
        self.assertEqual(list(out), ["P1"])
        self.assertTrue(logs[0].startswith("usb: 1 phones (P1)"))
        self.assertIn("total 450 mA", logs[1])


if __name__ == "__main__":
    unittest.main()
