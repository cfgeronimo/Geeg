import unittest

from split import registry


class FakeAdapter:
    def __init__(self, id, size_b, phone=True, cost="free_local", roles=("step", "check")):
        self.id, self.size_b, self.phone, self.cost, self.roles = id, size_b, phone, cost, set(roles)
        self.family, self.leaves_home, self.simulated = "qwen", not phone, False


def make(now=None):
    t = now or [1_000_000.0]
    devs = registry.from_adapters([FakeAdapter("P1", 2), FakeAdapter("P3", 4), FakeAdapter("P7", 4),
                                   FakeAdapter("groq", 70, phone=False, cost="free_cloud"),
                                   FakeAdapter("opus", 200, phone=False, cost="paid")])
    reg = registry.Registry(devices=devs, now=lambda: t[0])
    return reg, t


class DevicesTest(unittest.TestCase):
    def test_from_adapters_reads_attributes(self):
        devs = {d["id"]: d for d in registry.from_adapters([FakeAdapter("P1", 2), FakeAdapter("groq", 70, phone=False)])}
        self.assertTrue(devs["P1"]["high_draw"])
        self.assertFalse(devs["P1"]["virtual"])
        self.assertTrue(devs["groq"]["virtual"])
        self.assertFalse(devs["groq"]["high_draw"])
        self.assertEqual(devs["groq"]["roles"], {"step", "check"})


class ModelStateTest(unittest.TestCase):
    def test_new_hash_probation_then_active_after_five_good(self):
        reg, _ = make()
        self.assertEqual(reg.observe_model("P3", "qwen4b", "aaa"), "probation")
        self.assertEqual(reg.candidates("extract", "S"), [])
        for i in range(4):
            reg.record("P3", None, "extract", True, 3.0)
        self.assertEqual(reg.calibrated(), [])
        self.assertEqual(reg.state("P3"), "probation")
        reg.record("P3", None, "extract", False, 3.0)       # 4 of 5 = 0.8
        self.assertEqual(reg.calibrated(), [("P3", "qwen4b", "extract")])
        self.assertEqual(reg.state("P3"), "active")
        self.assertEqual(reg.candidates("extract", "S"), ["P3"])
        self.assertEqual(reg.candidates("summarize", "M"), [])     # not calibrated for that kind yet

    def test_poor_calibration_stays_probation(self):
        reg, _ = make()
        reg.observe_model("P3", "qwen4b", "aaa")
        for ok in (True, True, False, False, False):
            reg.record("P3", None, "extract", ok, 3.0)
        self.assertEqual(reg.calibrated(), [])
        self.assertEqual(reg.state("P3"), "probation")

    def test_same_hash_keeps_state_new_hash_keeps_old_rows(self):
        reg, t = make()
        reg.observe_model("P3", "qwen4b", "aaa")
        for _ in range(5):
            reg.record("P3", None, "extract", True, 3.0)
        reg.calibrated()
        t[0] += 10
        self.assertEqual(reg.observe_model("P3", "qwen4b", "aaa"), "active")
        t[0] += 10
        self.assertEqual(reg.observe_model("P3", "gemma4b", "bbb"), "probation")
        self.assertEqual(reg.skill("P3", "extract")["n"], 0)
        old = reg.db.execute("SELECT n FROM skills WHERE device='P3' AND model='qwen4b'").fetchone()
        self.assertEqual(old[0], 5)
        t[0] += 10
        self.assertEqual(reg.observe_model("P3", "gemma4b", "ccc"), "probation")
        self.assertEqual(reg.current("P3")[0], "gemma4b#ccc")

    def test_virtual_activate_and_paid_held(self):
        reg, _ = make()
        self.assertEqual(reg.activate("groq"), "active")
        self.assertEqual(reg.activate("opus"), "held")
        self.assertEqual(reg.candidates("reason", "XL"), ["groq"])
        reg.activate("opus", picked=True)
        self.assertEqual(reg.candidates("reason", "XL"), ["groq", "opus"])


class ScoresTest(unittest.TestCase):
    def test_pass_rate_prior_and_learned(self):
        reg, _ = make()
        reg.observe_model("P3", "q", "a")
        self.assertAlmostEqual(reg.pass_rate("P3", "extract"), 0.7)
        self.assertAlmostEqual(registry.size_prior(70), 0.9)
        for _ in range(5):
            reg.record("P3", None, "extract", False, 1)
        self.assertEqual(reg.pass_rate("P3", "extract"), 0.0)

    def test_decay_fades_counts_daily(self):
        reg, t = make()
        reg.observe_model("P3", "q", "a")
        reg.record("P3", None, "extract", True, 1)
        t[0] += 2 * 86400 + 5
        reg.record("P3", None, "extract", True, 1)
        self.assertAlmostEqual(reg.skill("P3", "extract")["ok"], 0.98 ** 2 + 1)
        self.assertEqual(reg.skill("P3", "extract")["n"], 2)

    def test_expected_seconds_default_and_measured(self):
        reg, _ = make()
        reg.observe_model("P3", "q", "a")
        reg.activate("groq")
        step = {"est_tokens": {"out": 60}}
        self.assertAlmostEqual(reg.expected_seconds("P3", step), 12.0)
        self.assertAlmostEqual(reg.expected_seconds("groq", step), 4.0)
        reg.record("P3", None, "extract", True, 5.0, tokens_out=100)
        self.assertAlmostEqual(reg.expected_seconds("P3", step), 5.0)


class CandidatesTest(unittest.TestCase):
    def setUp(self):
        self.reg, self.t = make()
        for p in ("P1", "P3", "P7"):
            self.reg.observe_model(p, "m" + p, "sha" + p)
            for _ in range(5):
                self.reg.record(p, None, "extract", True, 1)
        self.reg.calibrated()

    def test_all_fit(self):
        self.assertEqual(self.reg.candidates("extract", "S"), ["P1", "P3", "P7"])
        self.assertEqual(self.reg.candidates("extract", "L"), ["P3", "P7"])     # P1 is 2B
        self.assertEqual(self.reg.candidates("extract", "S", role="merge"), [])

    def test_hot_low_battery_ram_offline_excluded(self):
        self.reg.update_live("P1", cpu_c=86)
        self.reg.update_live("P3", batt_c=45)
        self.assertEqual(self.reg.candidates("extract", "S"), ["P7"])
        self.reg.update_live("P1", cpu_c=60)
        self.reg.update_live("P3", batt_c=30, batt_pct=15, charging=False)
        self.assertEqual(self.reg.candidates("extract", "S"), ["P1", "P7"])
        self.reg.update_live("P3", charging=True)
        self.reg.update_live("P7", free_mb=200)
        self.assertEqual(self.reg.candidates("extract", "S"), ["P1", "P3"])
        self.reg.update_live("P1", online=False)
        self.assertEqual(self.reg.candidates("extract", "S"), ["P3"])

    def test_p8_dead_battery_only_while_charging(self):
        self.reg.add(registry.device("P8", size_b=2))
        self.reg.observe_model("P8", "mP8", "shaP8")
        for _ in range(5):
            self.reg.record("P8", None, "extract", True, 1)
        self.reg.calibrated()
        self.assertNotIn("P8", self.reg.candidates("extract", "S"))            # no charge reading yet
        self.reg.update_live("P8", charging=False, batt_pct=90)
        self.assertEqual(self.reg.why_not("P8"), "dead battery: only while charging")
        self.reg.update_live("P8", charging=True)
        self.assertIn("P8", self.reg.candidates("extract", "S"))
        self.assertFalse(registry.device("P8", virtual=True)["charge_only"])  # a stand-in named P8 is not a phone

    def test_held_and_leased_excluded_until_expiry(self):
        self.reg.hold("P1", 600, "dead link")
        self.reg.lease("P3", "s1", 90)
        self.assertEqual(self.reg.candidates("extract", "S"), ["P7"])
        self.assertEqual(self.reg.candidates("extract", "S", include_leased=True), ["P3", "P7"])
        self.assertEqual(self.reg.leased(), {"P3": "s1"})
        self.reg.release("P3")
        self.assertEqual(self.reg.candidates("extract", "S", exclude=("P7",)), ["P3"])
        self.t[0] += 601
        self.assertEqual(self.reg.candidates("extract", "S"), ["P1", "P3", "P7"])

    def test_table(self):
        rows = {r["device"]: r for r in self.reg.table()}
        self.assertEqual(rows["P3"]["state"], "active")
        self.assertEqual(rows["P3"]["skills"]["extract"]["pass"], 1.0)
        self.assertIsNone(rows["groq"]["state"])


if __name__ == "__main__":
    unittest.main()
