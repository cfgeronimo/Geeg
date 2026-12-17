import json
import tempfile
import time
import unittest
from pathlib import Path

import phonelog as pl


class PhoneLogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_events_append_screen_text_and_skip_non_workers(self):
        import privacy
        old = privacy.screen
        privacy.screen = lambda t, names=None: "deny" if "Zebulon" in t else None
        try:
            pl.event("P3", "failure", self.root, test="A#b", stack="Zebulon was here")
            pl.event("P3", "case", self.root, case="c1", ms=1200, ok=True, nothing=None)
            pl.event("N30", "case", self.root, case="c1")
        finally:
            privacy.screen = old
        rows = [json.loads(l) for l in pl.path("P3", self.root).read_text().splitlines()]
        self.assertEqual(rows[0]["stack"], "[withheld]")
        self.assertNotIn("nothing", rows[1])
        self.assertFalse((self.root / "N30").exists())

    def test_phone_lines_become_events_once(self):
        log = ["Wed Dec 16 05:19:32 EST 2026 geeg-worker starting",
               "Wed Dec 16 05:19:33 EST 2026 starting M.gguf on 0.0.0.0:8092 threads=4",
               "Wed Dec 16 05:21:55 EST 2026 heat guard: cpu 89900 m°C battery 310 d°C, model server paused"]
        tune = ["Wed Dec 16 05:30:00 EST 2026 profile idle"]
        adb = lambda s, *a: "\n".join(log) + "\n=====\n" + "\n".join(tune) + "\n"  # noqa: E731
        self.assertEqual(pl.pull("P8", "x", adb, self.root), 4)
        self.assertEqual(pl.pull("P8", "x", adb, self.root), 0)
        log.append("Wed Dec 16 05:22:12 EST 2026 heat guard: cpu 49800 m°C battery 310 d°C, resumed")
        self.assertEqual(pl.pull("P8", "x", adb, self.root), 1)
        kinds = [json.loads(l)["event"] for l in pl.path("P8", self.root).read_text().splitlines()]
        self.assertEqual(kinds, ["worker_start", "model_loaded", "guard_pause", "profile", "guard_resume"])

    def test_summary_counts_and_since(self):
        now = time.time()
        pl.event("P1", "adb_drop", self.root, now=now - 7200)
        pl.event("P1", "crash", self.root, now=now - 60, why="SIGILL")
        pl.event("P1", "case", self.root, now=now - 30, case="slow", ms=90000, ok=False)
        pl.event("P1", "battery", self.root, now=now - 10, level=77, ma=300, status="Charging")
        s = pl.summary("P1", 3600, self.root, now)
        self.assertEqual((s["crashes"], s["adb_drops"], s["failures"]), (1, 0, 1))
        self.assertEqual(s["last_state"]["level"], 77)
        self.assertEqual(pl.summary("P1", None, self.root, now)["adb_drops"], 1)
        self.assertIn("slow 90.0 s", pl.summary_lines(["P1"], None, self.root)[0])

    def test_every(self):
        self.assertTrue(pl.every("P2", "x", 300, 1000))
        self.assertFalse(pl.every("P2", "x", 300, 1200))
        self.assertTrue(pl.every("P2", "x", 300, 1301))


if __name__ == "__main__":
    unittest.main()


class WindowTest(unittest.TestCase):
    def test_counts_inside_the_window_only(self):
        import json as j
        import tempfile
        import time as t
        import phonelog as pl
        d = Path(tempfile.mkdtemp())
        f = pl.path("P1", d)
        f.parent.mkdir(parents=True, exist_ok=True)
        at = lambda s: t.strftime("%Y-%m-%dT%H:%M:%S", t.localtime(s))  # noqa: E731
        f.write_text("\n".join(j.dumps(r) for r in [
            {"at": at(1000), "event": "crash"},
            {"at": at(2000), "event": "crash", "why": "SIGILL"}, {"at": at(2001), "event": "adb_drop"},
            {"at": at(2002), "event": "guard_pause"}, {"at": at(2003), "event": "memory_guard"},
            {"at": at(9000), "event": "crash"}]) + "\n", encoding="utf-8")
        self.assertEqual(pl.run_window(["P1"], 1500, 3000, d)["P1"],
                         {"crashes": 1, "adb_drops": 1, "guard_pauses": 1, "memory_stops": 1, "sigill": 1})
