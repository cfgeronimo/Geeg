"""Design 3.13, owed to step 5: a mutation sweep holding heavy.lock blocks a practice start on the shared gate,
and the phone can start again once the sweep lets go. Fakes only: temp GEEG_ROOT, no phones, no models."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import heavylock
import waves
import workergrade


class HeavyLockBlocksPractice(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for name, path in (("LOCK", root / "heavy.lock"), ("WAIT", root / "heavy.wait")):
            p = mock.patch.object(heavylock, name, path)
            p.start()
            self.addCleanup(p.stop)
        self.gate = waves.SharedGate(root=root / "gate", heavy=waves.heavy_any)

    def test_a_mutation_sweep_holding_heavy_lock_blocks_a_practice_start(self):
        with workergrade.heavy_job("mutation sweep (test)"):
            self.assertTrue(heavylock.held())
            lease, why = self.gate.try_acquire("P5", "hub-practice", job="practice-1")
            self.assertIsNone(lease)
            self.assertEqual(why, "heavy")
        self.assertFalse(heavylock.held())
        lease, why = self.gate.try_acquire("P5", "hub-practice", job="practice-1")
        self.assertIsNone(why)
        self.assertEqual(lease["phone"], "P5")
        self.gate.release("P5", "hub-practice", job="practice-1")


if __name__ == "__main__":
    unittest.main()
