import tempfile
import time
import unittest

import reflect
from memsync import Sync
from mind import Mind


class FakeHub:
    def __init__(self, rows):
        self.rows = rows

    def recent(self, limit=100, source=None):
        return self.rows


def rows(n, now):
    return [{"at": now - 60 * i, "text": f"plan my day {i}", "route": "direct", "worker": "L1", "seconds": 4, "ok": i % 3 != 0,
             "note": "cut off" if i % 3 == 0 else None} for i in range(n)]


class Clean(unittest.TestCase):
    def test_limits(self):
        raw = {"lessons": [{"text": "When cfg asks for a plan, give numbered steps.", "why": "3 plans failed"},
                           {"text": "when cfg asks for a plan give numbered steps", "why": "dup"}, {"text": "short", "why": ""}],
               "traits": [{"name": "brevity", "delta": 0.7, "why": "x"}, {"name": "evil", "delta": 1, "why": ""},
                          {"name": "brevity", "delta": -1, "why": ""}, {"name": "warmth", "delta": -3, "why": ""},
                          {"name": "caution", "delta": 1, "why": ""}]}
        lessons, traits = reflect.clean(raw, [])
        self.assertEqual(len(lessons), 1)
        self.assertEqual([(t["name"], t["delta"]) for t in traits], [("brevity", 0.1), ("warmth", -0.1)])

    def test_known_lessons_are_not_repeated(self):
        raw = {"lessons": [{"text": "Give numbered steps for plans.", "why": ""}], "traits": []}
        self.assertEqual(reflect.clean(raw, ["give numbered steps for plans"])[0], [])

    def test_record_puts_failures_first(self):
        text, n = reflect.day_record(rows(6, 1000.0), ["be shorter"])
        self.assertEqual(n, 7)
        self.assertIn("FAILED", text.splitlines()[0])
        self.assertIn("cfg said: be shorter", text)


class Run(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.mind = Mind(self.tmp.name)
        self.sync = Sync(self.mind)
        self.now = time.mktime((2026, 12, 16, 4, 0, 0, 0, 0, -1))
        self.asked = []

    def tearDown(self):
        self.mind.db.close()      # Windows will not delete an open database file
        self.tmp.cleanup()

    def make(self, answer, n=8, linked=True, idle=True):
        def ask(prompt, schema, max_tokens):
            self.asked.append(prompt)
            return answer
        if linked:
            self.sync.linked = lambda: True
        return reflect.Reflection(self.mind, FakeHub(rows(n, self.now)), self.sync, ask, idle=lambda: idle, now=lambda: self.now)

    def test_suggests_and_runs_once_a_day(self):
        r = self.make({"lessons": [{"text": "Give numbered steps when cfg asks for a plan.", "why": "plans were cut off"}],
                       "traits": [{"name": "brevity", "delta": 0.1, "why": "cfg said be shorter"}]})
        cid = self.mind.new_conversation("t")["id"]
        self.mind.add_message(cid, "user", "be shorter please")
        self.mind.x("UPDATE message SET at=?", (self.now - 100,))
        self.assertEqual(r.run(), {"ran": True, "lessons": 1, "traits": 1})
        got = self.mind.q("SELECT category, text, kind, state FROM suggestion ORDER BY id")
        self.assertEqual([(g["category"], g["text"], g["kind"], g["state"]) for g in got],
                         [("LESSON", "Give numbered steps when cfg asks for a plan.", "memory", "open"), ("NOTE", "brevity +0.1", "trait", "open")])
        self.assertEqual(self.mind.list("LESSON"), [])           # nothing is saved here; the phone decides
        self.assertEqual(r.run()["why"], "not due")
        self.assertEqual(len(self.asked), 1)

    def test_test_traffic_is_left_out_and_traits_need_cfgs_words(self):
        r = self.make({"lessons": [], "traits": [{"name": "patience", "delta": -0.1, "why": "slow jobs"}]})
        self.assertEqual(r.run()["traits"], 0)                    # nothing cfg typed today: no trait change
        self.now += 86400
        r = self.make({"lessons": [], "traits": []})
        for row in r.hub.rows:
            row["source"] = "bench"
        self.assertEqual(r.run()["why"], "quiet day")

    def test_waits_when_busy_unlinked_or_early(self):
        self.assertEqual(self.make({}, linked=False).run()["why"], "no phone linked")
        self.assertEqual(self.make({}, idle=False).run()["why"], "busy")
        r = self.make({})
        r.now = lambda: time.mktime((2026, 12, 16, 1, 0, 0, 0, 0, -1))
        self.assertEqual(r.run()["why"], "not due")
        self.assertEqual(self.asked, [])

    def test_quiet_day_and_model_down(self):
        self.assertEqual(self.make({}, n=2).run()["why"], "quiet day")
        self.assertEqual(self.asked, [])
        self.now += 86400
        r = self.make(None)
        self.assertEqual(r.run()["why"], "the laptop model is down")
        self.assertTrue(r.due())                                  # tries again later


if __name__ == "__main__":
    unittest.main()
