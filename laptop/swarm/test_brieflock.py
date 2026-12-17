"""heavy.lock held only for the laptop/USB steps: steps join a hold, the lock is given back between them, a free gap
of at least 60 s before the next hold, no hold joined after ~10 min, one step at a time."""
import contextlib
import threading
import time
import unittest

import heavylock as hl


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


class BriefTest(unittest.TestCase):
    def setUp(self):
        self.c = Clock()
        self.events = []

        @contextlib.contextmanager
        def take(what):
            self.events.append(("take", self.c.t, what))
            yield
            self.events.append(("give", self.c.t))
        self.b = hl.Brief("eval loop run r1", clock=self.c, sleep=self.c.sleep, take=take, log=lambda m: None)

    def test_each_step_takes_and_gives_back_with_a_60s_gap(self):
        for what in ("install P1", "cases to P1", "results from P1"):
            with self.b.step(what):
                self.c.t += 5
            self.c.t += 1  # the phone answers on its own: nothing held
        takes = [e for e in self.events if e[0] == "take"]
        self.assertEqual(len(takes), 3)
        gives = [e for e in self.events if e[0] == "give"]
        for g, t in zip(gives, takes[1:]):
            self.assertGreaterEqual(t[1] - g[1], 60)
        self.assertEqual(self.events[-1][0], "give")

    def test_steps_that_overlap_join_one_hold_and_run_one_at_a_time(self):
        inside, most = [0], [0]
        start = threading.Barrier(3)

        def go(p):
            start.wait()
            with self.b.step(f"cases to {p}"):
                inside[0] += 1
                most[0] = max(most[0], inside[0])
                time.sleep(0.05)
                inside[0] -= 1
        ts = [threading.Thread(target=go, args=(p,)) for p in ("P1", "P2", "P3")]
        for t in ts:
            t.start()
        for t in ts:
            t.join(5)
        self.assertEqual(most[0], 1)                                   # never two adb steps (installs) at once
        self.assertLessEqual(sum(1 for e in self.events if e[0] == "take"), 3)
        self.assertEqual(self.b.users, 0)
        self.assertIsNone(self.b.cm)

    def test_a_hold_is_not_joined_after_the_cap(self):
        go_on = threading.Event()

        def long_step():
            with self.b.step("install P1"):
                self.c.t += 700                                        # over the 10 min cap
                go_on.set()
                time.sleep(0.2)
        t = threading.Thread(target=long_step)
        t.start()
        go_on.wait(2)
        with self.b.step("cases to P2"):
            pass
        t.join(5)
        takes = [e for e in self.events if e[0] == "take"]
        self.assertEqual(len(takes), 2)                                # P2 waited and took a new hold

    def test_the_lock_is_given_back_when_a_step_fails(self):
        with self.assertRaises(RuntimeError):
            with self.b.step("install P1"):
                raise RuntimeError("adb")
        self.assertEqual(self.events[-1][0], "give")
        self.assertIsNone(self.b.cm)


if __name__ == "__main__":
    unittest.main()
