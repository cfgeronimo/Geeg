"""Token counts per model call, for the test reports."""
import json
import os
import tempfile
import threading
import unittest

import tokenlog


class TokenLogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["GEEG_TOKEN_LOG"] = self.tmp.name
        self.addCleanup(os.environ.pop, "GEEG_TOKEN_LOG", None)

    def test_counts_from_llama_server_claude_and_openai_shapes_with_tags(self):
        with tokenlog.tag(source="n30", kind="chat"):
            tokenlog.from_timings("L1", {"prompt_n": 120, "predicted_n": 40, "cache_n": 900}, seconds=1.234)
            with tokenlog.tag(case="chat-d01"):
                tokenlog.from_usage("helm", {"input": 500, "output": 80})
        tokenlog.from_usage("C1", {"prompt_tokens": 10, "completion_tokens": 3})
        tokenlog.from_timings("P3", {})                 # nothing to count: no row
        rs = tokenlog.rows()
        self.assertEqual([(r["brain"], r["prompt"], r["completion"]) for r in rs], [("L1", 120, 40), ("helm", 500, 80), ("C1", 10, 3)])
        self.assertEqual((rs[0]["source"], rs[0]["cached"], rs[0]["seconds"]), ("n30", 900, 1.23))
        self.assertEqual(rs[1]["case"], "chat-d01")
        self.assertNotIn("source", rs[2])

    def test_totals_by_brain_and_source_biggest_first(self):
        for b, p, c in (("L1", 100, 50), ("P3", 10, 5), ("L1", 200, 20)):
            tokenlog.record(b, None, p, c)
        tot = tokenlog.total(tokenlog.rows())
        self.assertEqual([(g["brain"], g["calls"], g["prompt"], g["completion"]) for g in tot], [("L1", 2, 300, 70), ("P3", 1, 10, 5)])

    def test_tags_stay_with_their_thread(self):
        seen = {}
        with tokenlog.tag(source="desktop"):
            th = threading.Thread(target=lambda: seen.update(tokenlog.tags()))
            th.start(), th.join()
        self.assertEqual(seen, {})

    def test_a_broken_folder_never_fails_the_call(self):
        os.environ["GEEG_TOKEN_LOG"] = os.path.join(self.tmp.name, "file")
        open(os.environ["GEEG_TOKEN_LOG"], "w").close()
        tokenlog.record("L1", None, 1, 1)               # no exception

    def test_no_text_is_ever_kept(self):
        tokenlog.record("L1", None, 1, 1, source="n30")
        row = json.loads(open(os.path.join(self.tmp.name, os.listdir(self.tmp.name)[0])).read())
        self.assertEqual(set(row) - {"at", "brain", "model", "prompt", "completion", "cached", "seconds", "source"}, set())


if __name__ == "__main__":
    unittest.main()
