import tempfile
import unittest

import lessons
from mind import Mind


class LessonsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.m = Mind(self.tmp.name)

    def tearDown(self):
        self.m.db.close()

    def state(self, mid, fam="qwen"):
        return next(l["state"] for l in lessons.listing(self.m, fam) if l["id"] == mid)

    def test_a_bad_learned_lesson_is_retired_within_five_uses_and_leaves_the_block(self):
        bad = self.m.add("LESSON", "Always answer in rhyming couplets", source="reflection")
        own = self.m.add("LESSON", "Always give lengths in centimetres", source="chat")
        self.assertEqual((self.state(bad["id"]), self.state(own["id"])), ("trial", "cfg"))
        self.assertIn(bad["id"], [x["id"] for x in lessons.core(self.m, "qwen")])
        for _ in range(5):
            lessons.record(self.m, [bad["id"], own["id"]], "qwen", False)
        self.assertEqual(self.state(bad["id"]), "retired")
        ids = [x["id"] for x in lessons.core(self.m, "qwen")]
        self.assertNotIn(bad["id"], ids)
        self.assertIn(own["id"], ids)                                    # cfg's own words are never counted out
        self.assertEqual(self.state(bad["id"], "gemma"), "trial")        # counts are kept per model family

    def test_proven_after_two_helps_that_outweigh_the_hurts(self):
        l = self.m.add("LESSON", "Show the unit after every number", source="evidence")
        lessons.record(self.m, [l["id"]], "qwen", True)
        self.assertEqual(self.state(l["id"]), "trial")
        lessons.record(self.m, [l["id"]], "qwen", False)
        lessons.record(self.m, [l["id"]], "qwen", True)
        self.assertEqual(self.state(l["id"]), "proven")

    def test_forty_lessons_stay_under_the_cap_and_the_lines_about_cfg_stay(self):
        me = self.m.add("SELF", "cfg lives in the Pacific time zone and likes short answers")
        for i in range(40):
            self.m.add("LESSON", f"Lesson number {i}: when a list has more than {i + 3} items, group them under short headings",
                       source="chat" if i % 2 else "reflection")
        block = lessons.core(self.m, "qwen")
        self.assertIn(me["id"], [x["id"] for x in block])
        ls = [x for x in block if x["category"] == "LESSON"]
        self.assertLessEqual(sum(len(x["text"]) // 4 + 6 for x in ls), lessons.CAP_TOKENS)
        self.assertTrue(0 < len(ls) < 40)

    def test_a_correction_becomes_a_lesson_only_when_seen_twice(self):
        self.assertEqual(lessons.evidence(self.m, "Use metric units in recipes")["saved"], "evidence")
        self.assertEqual(self.m.list("LESSON"), [])
        self.assertIsNone(lessons.evidence(self.m, "No, thanks.")["saved"])
        self.assertIsNone(lessons.evidence(self.m, "ok")["saved"])
        r = lessons.evidence(self.m, "please use metric units in the recipes")
        self.assertEqual((r["saved"], r["seen"]), ("lesson", 2))
        self.assertEqual([m["source"] for m in self.m.list("LESSON")], ["evidence"])
        self.assertEqual(lessons.evidence(self.m, "use metric units in recipes")["saved"], "evidence")      # not saved a second time
        self.assertEqual(len(self.m.list("LESSON")), 1)

    def test_a_lesson_the_laptop_proposed_and_the_phone_saved_is_still_on_trial(self):
        from memsync import Sync
        s = Sync(self.m)
        s.suggest("LESSON", "Offer a next step after a plan", "nightly reflection")
        back = self.m.add("LESSON", "Offer a next step after a plan", source="n30")
        own = self.m.add("LESSON", "Never use the word synergy", source="n30")
        self.assertEqual((self.state(back["id"]), self.state(own["id"])), ("trial", "cfg"))


if __name__ == "__main__":
    unittest.main()
