import unittest

import charge as c


class DecideTest(unittest.TestCase):
    def test_rule(self):
        r = {"P1": {"level": 45}, "P2": {"level": 42}, "P4": {"level": 30}, "P5": {"level": 79},
             "P7": {"level": 48}, "P8": {"level": 49}, "P3": {"level": None}}
        d = c.decide(r)
        self.assertTrue(d["P4"])                  # under 40: always
        self.assertFalse(d["P5"])                 # 50 %+: paused
        self.assertNotIn("P3", d)                 # unread: left alone
        on = [p for p, v in d.items() if v]
        self.assertLessEqual(sum(c.DRAW_MA.get(p, c.DEFAULT_DRAW_MA) for p in on if r[p]["level"] >= 40),
                             c.BUDGET_MA)
        self.assertFalse(d["P1"] and d["P2"])     # never two 1.5 A phones in the 40-50 band with P4 on

    def test_low_phones_charge_even_over_budget(self):
        d = c.decide({"P1": {"level": 20}, "P2": {"level": 25}, "P4": {"level": 30}})
        self.assertEqual(set(p for p, v in d.items() if v), {"P1", "P2", "P4"})


class SwitchTest(unittest.TestCase):
    def test_parse_and_switches(self):
        r = c.parse("l=79 i=40000 e=0 s=Not charging")
        self.assertEqual((r["level"], r["ma"], r["enabled"]), (79, 40, 0))
        self.assertFalse(c.charging("oneplus", r))
        self.assertTrue(c.charging("pixel", c.parse("l=60 i=-400000 stop=80 s=Charging")))
        self.assertFalse(c.charging("moto", c.parse("l=77 i=0 up=79 s=Discharging")))  # paused, drained 2 %
        self.assertFalse(c.charging("moto", c.parse("l=79 i=0 up=79 s=Full")))
        cmd, undo = c.switch_cmds("pixel", False, 79)
        self.assertIn("echo 79 >", cmd)
        self.assertIn("echo 80 >", undo)
        cmd, undo = c.switch_cmds("oneplus", True, 30)
        self.assertIn("charging_enabled", cmd)
        cmd, _ = c.switch_cmds("moto", False, 30)
        self.assertIn("echo 40 >", cmd)          # never holds a phone below 40 %

    def test_resume_with_no_phone_or_all_resumes_every_phone(self):
        from unittest import mock
        for argv in (["resume"], ["resume", "all"]):
            with mock.patch.object(c, "Phones", return_value=mock.Mock(ws={})), \
                    mock.patch.object(c, "resume_all") as ra:
                self.assertEqual(c.main(argv), 0)
                ra.assert_called_once()

    def test_n30_never_listed(self):
        self.assertNotIn("N30", c.KIND)


if __name__ == "__main__":
    unittest.main()
