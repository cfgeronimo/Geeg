import threading
import unittest

import waves


class PlanTest(unittest.TestCase):
    def test_all_eight_in_waves_of_three_one_high_draw_each(self):
        ids = ["P1", "P2", "P3", "P4", "P5", "P6", "P7", "P8"]
        w = waves.plan(ids, 3)
        self.assertEqual(sorted(p for x in w for p in x), sorted(ids))
        self.assertTrue(all(len(x) <= 3 for x in w))
        self.assertTrue(all(sum(p in waves.HIGH_DRAW for p in x) <= 1 for x in w))
        self.assertEqual(len(w), 3)

    def test_small_lists(self):
        self.assertEqual(waves.plan(["P7"], 3), [["P7"]])
        self.assertEqual(waves.plan(["P1", "P2"], 3), [["P1"], ["P2"]])
        self.assertEqual(waves.rounds(8, 3), 3)


class GateTest(unittest.TestCase):
    def test_limits_gap_high_draw_and_gpu(self):
        t = [0.0]
        gpu = [None]
        g = waves.Gate(max_active=2, gap_s=20, gpu=lambda: gpu[0], clock=lambda: t[0])
        self.assertTrue(g._may_start("P3"))
        g.active, g.last_start = {"P1"}, 0.0
        self.assertFalse(g._may_start("P3"))              # 20 s gap
        t[0] = 25
        self.assertTrue(g._may_start("P3"))
        self.assertFalse(g._may_start("P2"))              # one high-draw phone at a time
        g.active = {"P1", "P3"}
        self.assertFalse(g._may_start("P5"))              # max active

    def test_slot_waits_for_gpu_work_and_frees(self):
        gpu = ["l1 load loading the 9B"]
        g = waves.Gate(max_active=3, gap_s=0, gpu=lambda: gpu[0])
        done = []

        def run():
            with g.slot("P5"):
                done.append("P5")
        th = threading.Thread(target=run)
        th.start()
        th.join(1.5)
        self.assertEqual(done, [])
        gpu[0] = None
        th.join(5)
        self.assertEqual(done, ["P5"])
        self.assertEqual(g.active, set())

    def test_gpu_busy_reads_heavy_lock(self):
        import json
        import tempfile
        from pathlib import Path
        f = Path(tempfile.mkdtemp()) / "heavy.lock"
        self.assertIsNone(waves.gpu_busy(f))
        f.write_text(json.dumps({"who": "n30-thread", "what": "gradle lint"}))
        self.assertIsNone(waves.gpu_busy(f))
        f.write_text(json.dumps({"who": "l1 load", "what": "loading the 9B"}))
        self.assertTrue(waves.gpu_busy(f))


if __name__ == "__main__":
    unittest.main()
