import json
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


class DeadHolderTest(unittest.TestCase):
    """A cut or a crash must not keep every heavy job out for 45 minutes."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.p = Path(self.tmp.name) / "heavy.lock"

    def write(self, **d):
        self.p.write_text(json.dumps(d), encoding="utf-8")

    def test_a_lock_from_before_the_last_start_is_free_at_once(self):
        self.write(who="swarm", what="eval probe", at=1000.0)
        self.assertIsNone(heavy.holder(now=1100.0, p=self.p, boot=lambda now: 1050.0))
        self.assertEqual(heavy.holder(now=1100.0, p=self.p, boot=lambda now: 900.0, proc=lambda pid: None)["who"], "swarm")

    def test_a_lock_whose_process_is_gone_or_replaced_is_free_at_once(self):
        boot = lambda now: 0.0
        self.write(who="n30", what="build", at=1000.0, pid=4242, started=990.0)
        self.assertEqual(heavy.holder(now=1100.0, p=self.p, boot=boot, proc=lambda pid: 990.5)["who"], "n30")
        self.assertIsNone(heavy.holder(now=1100.0, p=self.p, boot=boot, proc=lambda pid: None))
        self.assertIsNone(heavy.holder(now=1100.0, p=self.p, boot=boot, proc=lambda pid: 1090.0))       # the number was reused
        self.write(who="n30", what="build", at=1000.0)                                                   # no pid: only time decides
        self.assertEqual(heavy.holder(now=1100.0, p=self.p, boot=boot, proc=lambda pid: None)["who"], "n30")

    def test_our_own_lock_names_this_process_and_is_alive(self):
        self.assertTrue(heavy.take("swarm job", p=self.p))
        d = json.loads(self.p.read_text())
        self.assertEqual(d["pid"], os.getpid())
        self.assertEqual(heavy.holder(p=self.p)["who"], heavy.ME)
        self.assertTrue(heavy.release(p=self.p))

    def test_recover_clears_what_a_cut_left_and_says_so(self):
        self.write(who="swarm", what="eval probe", at=1000.0)
        wait, writing = self.p.with_suffix(".wait"), self.p.parent / "l1.writing"
        wait.write_text("{}"), writing.write_text("x")
        os.utime(wait, (1000, 1000)), os.utime(writing, (1000, 1000))
        out = heavy.recover(now=1100.0, p=self.p, boot=lambda now: 1050.0)
        self.assertEqual(len(out), 3)
        self.assertIn("swarm", out[0])
        self.assertIn("before the laptop last started", out[0])
        self.assertFalse(self.p.exists() or wait.exists() or writing.exists())
        self.assertEqual(heavy.recover(now=1100.0, p=self.p, boot=lambda now: 1050.0), [])

    def test_recover_leaves_a_live_lock_alone(self):
        self.write(who="n30", what="build", at=1090.0, pid=7, started=1080.0)
        self.assertEqual(heavy.recover(now=1100.0, p=self.p, boot=lambda now: 500.0, proc=lambda pid: 1080.0), [])
        self.assertTrue(self.p.exists())

    def test_this_machine_can_tell_its_start_and_this_process(self):
        self.assertLess(heavy.boot_time(), time.time())
        self.assertLess(abs(heavy.started(os.getpid()) - time.time()), 3600)
        self.assertIsNone(heavy.started(2 ** 22 + 12345))


if __name__ == "__main__":
    unittest.main()
