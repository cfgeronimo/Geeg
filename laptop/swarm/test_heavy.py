import os
import tempfile
import time
import unittest
from pathlib import Path

import heavy


class Heavy(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = Path(self.tmp.name) / "heavy.lock"
        os.environ["GEEG_HEAVY_LOCK"] = str(self.p)

    def tearDown(self):
        os.environ.pop("GEEG_HEAVY_LOCK", None)
        self.tmp.cleanup()

    def test_one_holder_at_a_time(self):
        self.assertTrue(heavy.take("benchmark", "bench"))
        self.assertFalse(heavy.take("swarm job"))
        self.assertEqual(heavy.other()["what"], "benchmark")
        self.assertTrue(heavy.take("benchmark, chunk 2", "bench"))       # the holder may refresh its own lock
        self.assertFalse(heavy.release())                                 # not ours to remove
        self.assertTrue(heavy.release("bench"))
        self.assertIsNone(heavy.holder())
        self.assertTrue(heavy.take("swarm job"))
        self.assertIsNone(heavy.other())

    def test_a_lock_left_by_a_crash_goes_stale(self):
        heavy.take("build", "n30", now=time.time() - heavy.STALE_S - 5)
        self.assertIsNone(heavy.holder())
        self.assertTrue(heavy.take("swarm job"))

    def test_a_lock_in_another_format_still_counts(self):
        self.p.write_text("gradle build by the N30 session")
        self.assertEqual(heavy.holder()["who"], "unknown")
        self.assertFalse(heavy.take("swarm job"))

    def test_a_free_lock_is_left_for_a_session_that_is_waiting(self):
        import json
        w = self.p.with_suffix(".wait")
        w.write_text(json.dumps({"who": "n30", "what": "install", "at": time.time()}))
        self.assertFalse(heavy.take("benchmark", "bench"))
        self.assertTrue(heavy.take("install", "n30"))                    # the waiter itself may take it
        heavy.release("n30")
        w.write_text(json.dumps({"who": "n30", "what": "install", "at": time.time() - heavy.WAIT_STALE_S - 5}))
        self.assertTrue(heavy.take("benchmark", "bench"))                # a wait note left behind does not block forever

    def test_turn_and_memory(self):
        with heavy.Turn("reflection", ram=lambda: 8.0) as ok:
            self.assertTrue(ok)
            self.assertEqual(heavy.holder()["what"], "reflection")
        self.assertIsNone(heavy.holder())
        with heavy.Turn("reflection", ram=lambda: 1.2) as ok:
            self.assertFalse(ok)
        self.assertIn("1.2 GB", heavy.room(lambda: 1.2))


if __name__ == "__main__":
    unittest.main()
