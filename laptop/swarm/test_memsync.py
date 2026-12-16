"""Memory sync: the phone writes, the laptop copies, forgets too, and only ever suggests."""
import tempfile
import unittest

from memsync import Sync
from mind import Mind


def put(seq, rid, v, text, cat="FACT", **kw):
    return {"seq": seq, "op": "put", "id": rid, "v": v, "category": cat, "text": text, **kw}


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.m = Mind(tempfile.mkdtemp())
        self.s = Sync(self.m, now=lambda: 1797400000)

    def call(self, **b):
        return self.s.apply({"format": 1, "device": "n30", **b})

    def full(self, *items, head=0, **kw):
        return self.call(since=0, full=True, head=head, changes=[dict(i) for i in items], **kw)

    def texts(self):
        return sorted(m["text"] for m in self.m.list())

    def test_first_contact_asks_for_everything(self):
        code, a = self.call(since=0, changes=[put(1, "1", 1, "Parks on level 3")])
        self.assertEqual((code, a["need_full"], a["ack"]), (200, True, 0))
        self.assertEqual(self.texts(), [])
        code, a = self.full(put(0, "1", 1, "Parks on level 3"), put(0, "2", 1, "Prefers metric units", "PREF"), head=7)
        self.assertEqual((a["need_full"], a["ack"], a["items"]), (False, 7, 2))
        self.assertEqual(self.m.search("where do I park")[0]["source"], "n30")       # the laptop's answers can find it

    def test_changes_edits_and_forget(self):
        self.full(put(0, "1", 1, "Parks on level 3"), head=1)
        code, a = self.call(since=1, changes=[put(2, "1", 2, "Parks on level 5"), put(3, "9", 1, "Dentist is Dr. Okafor")])
        self.assertEqual(a["ack"], 3)
        self.assertEqual(self.texts(), ["Dentist is Dr. Okafor", "Parks on level 5"])
        self.call(since=3, changes=[{"seq": 4, "op": "forget", "id": "9", "v": 2}])
        self.assertEqual(self.texts(), ["Parks on level 5"])
        self.assertEqual(self.m.search("dentist"), [])                               # gone from search too
        self.assertEqual(self.m.q("SELECT COUNT(*) AS n FROM memory WHERE text LIKE '%Okafor%'")[0]["n"], 0)
        _, a = self.call(since=4, changes=[put(5, "9", 1, "Dentist is Dr. Okafor")])   # an older put cannot bring it back
        self.assertEqual((a["ack"], self.texts()), (5, ["Parks on level 5"]))
        _, a = self.call(since=4, changes=[put(5, "9", 1, "Dentist is Dr. Okafor")])   # a repeat or a gap: start over
        self.assertTrue(a["need_full"])
        _, a = self.call(since=5, changes=[put(7, "3", 1, "x")])
        self.assertTrue(a["need_full"])

    def test_a_superseded_item_is_kept_but_never_found(self):
        self.full(put(0, "1", 1, "Parks on level 3"), put(0, "2", 1, "Parks on level 5 now"), head=1)
        self.call(since=1, changes=[put(2, "1", 2, "Parks on level 3", superseded=1797300000000)])     # milliseconds from the phone
        found = [m["text"] for m in self.m.search("where do I park")]
        self.assertEqual(found, ["Parks on level 5 now"])
        old = self.m.q("SELECT superseded, forgotten FROM memory WHERE text='Parks on level 3'")[0]
        self.assertEqual((old["superseded"], old["forgotten"]), (1797300000, 0))                    # kept, shown on the page
        self.call(since=2, changes=[put(3, "1", 3, "Parks on level 3", superseded=False)])          # the phone took it back
        self.assertEqual(len(self.m.search("where do I park level 3")), 2)

    def test_full_sync_in_pages_drops_what_the_phone_no_longer_has(self):
        self.full(put(0, "1", 1, "one fact"), put(0, "2", 1, "two fact"), put(0, "3", 1, "three fact"), head=3)
        self.full(put(0, "1", 1, "one fact"), head=9, more=True)
        self.assertEqual(len(self.texts()), 3)
        _, a = self.full(put(0, "3", 2, "three fact, edited"), head=9)
        self.assertEqual((a["ack"], self.texts()), (9, ["one fact", "three fact, edited"]))

    def test_full_sync_with_the_seq_on_each_put(self):
        _, a = self.call(since=0, full=True, more=True, changes=[put(12, "1", 1, "one fact", "PREFERENCE")])
        _, a = self.call(since=0, full=True, changes=[put(12, "2", 1, "two fact", "PERSON")])
        self.assertEqual((a["ack"], a["items"]), (12, 2))
        self.assertEqual(sorted(m["category"] for m in self.m.list()), ["PERSON", "PREFERENCE"])
        _, a = self.call(since=12, changes=[put(13, "3", 1, "three fact")])
        self.assertEqual((a["ack"], a["need_full"]), (13, False))

    def test_bad_bodies_change_nothing(self):
        self.full(put(0, "1", 1, "one fact"), head=1)
        for b in ({"since": 1, "changes": [put(2, "2", 1, "ok"), {"seq": 3, "op": "put", "id": "3", "v": 1}]},
                  {"since": "1", "changes": []}, {"since": 1, "changes": [put(2, "2", 1, "x" * 2001)]}):
            self.assertEqual(self.call(**b)[0], 400)
        self.assertEqual(self.texts(), ["one fact"])
        self.assertEqual(self.s.apply({"format": 2, "device": "n30"})[0], 409)

    def test_suggestions_go_out_until_handled(self):
        self.full(head=0)
        s1 = self.s.suggest("LESSON", "Short answers work better in calls", "3 chats")
        s2 = self.s.suggest(None, "Parks on level 3", "cfg asked on the laptop", explicit=True)
        self.s.suggest(None, "humor 0.05", "joked back", kind="trait")
        _, a = self.call(since=0, changes=[])
        self.assertEqual([(x["kind"], x.get("explicit", False)) for x in a["suggestions"]], [("memory", False), ("memory", True), ("trait", False)])
        self.assertEqual((a["suggestions"][2]["trait"], a["suggestions"][2]["delta"]), ("humor", 0.05))
        self.assertEqual(self.texts(), [])                                           # never applied on the laptop
        _, a = self.call(since=0, changes=[put(1, "40", 1, "Parks on level 3")],
                         handled=[{"sid": s2["id"], "accepted": True, "id": "40"}, {"sid": s1["id"], "accepted": False}])
        self.assertEqual([x["kind"] for x in a["suggestions"]], ["trait"])
        self.assertEqual(self.texts(), ["Parks on level 3"])
        st = self.s.status()
        self.assertEqual((st["devices"][0]["ack"], st["devices"][0]["items"]), (1, 1))

    def test_a_local_copy_of_the_same_words_is_replaced(self):
        self.m.add("FACT", "Parks on level 3")
        self.full(put(0, "1", 1, "Parks on level 3"), head=1)
        self.assertEqual([(m["text"], m["source"]) for m in self.m.list()], [("Parks on level 3", "n30")])

    def test_origin_is_kept_and_decides_whose_lesson_it_is(self):
        import lessons
        self.full(put(0, "1", 1, "Answer in one line when asked the time", "LESSON", origin="laptop"),
                  put(0, "2", 1, "Call me cfg", "LESSON", origin="cfg"), put(0, "3", 1, "Old lesson", "LESSON", origin="nobody"), head=3)
        got = {l["text"]: (l["origin"], l["state"]) for l in lessons.listing(self.m, "qwen")}
        self.assertEqual(got["Answer in one line when asked the time"], ("laptop", "trial"))
        self.assertEqual(got["Call me cfg"], ("cfg", "cfg"))
        self.assertEqual(got["Old lesson"][0], None)
        self.call(since=3, changes=[put(4, "1", 2, "Answer in one line when asked the time, always", "LESSON")])
        self.assertEqual(lessons.listing(self.m, "qwen")[0]["origin"], "laptop")      # an edit without the field keeps it

    def test_use_counts_go_to_the_phone_once_and_only_what_is_new(self):
        import lessons
        self.full(put(0, "7", 1, "Answer in one line when asked the time", "LESSON", origin="laptop"), head=1)
        mid = self.m.q("SELECT mid FROM synced WHERE rid='7'")[0]["mid"]
        code, a = self.call(since=1, changes=[])
        self.assertFalse([s for s in a["suggestions"] if s["kind"] == "uses"])
        lessons.record(self.m, [mid], "qwen", True)
        lessons.record(self.m, [mid], "gemma", False)
        code, a = self.call(since=1, changes=[])
        u = [s for s in a["suggestions"] if s["kind"] == "uses"]
        self.assertEqual(u[0]["counts"], {"7": 2})
        lessons.record(self.m, [mid], "qwen", True)
        code, b = self.call(since=1, changes=[])
        self.assertEqual([s for s in b["suggestions"] if s["kind"] == "uses"], u)      # the same report until the phone has it
        code, c = self.call(since=1, changes=[], handled=[{"sid": u[0]["sid"], "accepted": True}])
        u2 = [s for s in c["suggestions"] if s["kind"] == "uses"]
        self.assertEqual(u2[0]["counts"], {"7": 1})
        self.assertNotEqual(u2[0]["sid"], u[0]["sid"])
        code, d = self.call(since=1, changes=[], handled=[{"sid": u2[0]["sid"], "accepted": True}])
        self.assertFalse([s for s in d["suggestions"] if s["kind"] == "uses"])

    def test_forgetting_on_the_phone_hides_the_old_chats_that_say_it(self):
        import recall
        r = recall.Recall(self.m)
        self.full(put(0, "1", 1, "Locker code is plum tango seven"), head=1)
        r.put("n30", "chat1/1", "", "cfg: my locker code is plum tango seven\nassistant: noted", 1.0)
        self.assertEqual(len(r.search("locker code plum tango", 5, sources=("n30",))), 1)
        self.call(since=1, changes=[{"seq": 2, "op": "forget", "id": "1", "v": 2}])
        self.assertEqual(r.search("locker code plum tango", 5, sources=("n30",)), [])


if __name__ == "__main__":
    unittest.main()
