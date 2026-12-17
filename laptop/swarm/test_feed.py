import time
import unittest

import feed


class FeedTest(unittest.TestCase):
    def test_lines_are_batched_per_device_trimmed_and_gated(self):
        sent = []
        f = feed.Feed("eval", "r1", http=lambda m, u, b, t, timeout=2: sent.append((m, u, b)) or {}, tok="x",
                      base="http://h")
        import privacy
        old = privacy.screen
        privacy.screen = lambda t, names=None: "deny" if "Zebulon" in t else None
        try:
            f.line("P1", "start", of=3, model="m", junk=1)
            f.line("P1", "answer", text="a" * 5000, n=1)
            f.line("P1", "answer", text="Zebulon here", n=2)
            f.line("P2", "case", case="c", run="other")
            f.done("P1", n=1, of=3)
            f.close()
        finally:
            privacy.screen = old
        lines = {u.rsplit("/", 2)[1]: [] for _, u, _ in sent}
        for _, u, b in sent:
            lines[u.rsplit("/", 2)[1]] += b["lines"]
        p1 = lines["P1"]
        self.assertEqual([l["kind"] for l in p1], ["start", "answer", "done"])
        self.assertNotIn("junk", p1[0])
        self.assertEqual(len(p1[1]["text"]), 4000)
        self.assertEqual(lines["P2"][0]["run"], "other")
        self.assertTrue(all(m == "POST" for m, _, _ in sent))

    def test_a_dead_app_never_slows_or_breaks_a_run(self):
        def boom(*a, **k):
            raise OSError("down")
        f = feed.Feed("eval", "r1", http=boom, tok="x")
        t = time.time()
        for i in range(50):
            f.line("P1", "answer", text="x", n=i)
        self.assertLess(time.time() - t, 0.5)
        self.assertEqual(f.ask("P1"), {})
        f.close()

    def test_steer(self):
        class F:
            def __init__(s, a):
                s.a = a

            def ask(s, d, run=None):
                return s.a
        self.assertEqual(feed.steer(F({"stop": True}), "P1", "c1"), "stop")
        self.assertEqual(feed.steer(F({"skip": "c1"}), "P1", "c1"), "skip")
        self.assertIsNone(feed.steer(F({"skip": "c2"}), "P1", "c1"))
        self.assertIsNone(feed.steer(F({}), "P1", "c1"))
        sk = set()
        self.assertIsNone(feed.steer(F({"skip": ["c3", "c4"]}), "P1", "c1", None, sk))   # later cases: kept
        self.assertIsNone(feed.steer(F({}), "P1", "c2", None, sk))
        self.assertEqual(feed.steer(F({}), "P1", "c3", None, sk), "skip")
        self.assertEqual(feed.steer(F({}), "P1", "c4", None, sk), "skip")
        self.assertEqual(sk, set())


if __name__ == "__main__":
    unittest.main()
