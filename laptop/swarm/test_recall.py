import json
import os
import tempfile
import unittest
from pathlib import Path

import recall
from mind import Mind

TOPICS = {"money": [1, 0, 0], "budget": [1, 0, 0], "spend": [1, 0, 0], "savings": [1, 0, 0], "dollars": [1, 0, 0],
          "dog": [0, 1, 0], "puppy": [0, 1, 0], "vet": [0, 1, 0], "pet": [0, 1, 0],
          "trip": [0, 0, 1], "flight": [0, 0, 1], "japan": [0, 0, 1], "travel": [0, 0, 1], "holiday": [0, 0, 1]}


def fake_embed(texts):
    """Three made-up meanings, so words that never match can still be close."""
    out = []
    for t in texts:
        v = [0.01, 0.01, 0.01]
        for w, d in TOPICS.items():
            if w in t.lower():
                v = [a + b for a, b in zip(v, d)]
        out.append(v)
    return out


class RecallTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["GEEG_HEAVY_LOCK"] = str(Path(self.tmp.name) / "heavy.lock")
        self.mind = Mind(self.tmp.name)
        self.r = recall.Recall(self.mind, fake_embed)

    def tearDown(self):
        os.environ.pop("GEEG_HEAVY_LOCK", None)
        self.mind.db.close()
        self.tmp.cleanup()

    def test_chunks_keep_whole_sentences_and_cut_long_runs(self):
        text = "First thought here. " * 80
        cs = recall.chunks(text, 300)
        self.assertTrue(all(len(c) <= 300 for c in cs))
        self.assertTrue(all(c.endswith(".") for c in cs))
        self.assertEqual(" ".join(cs), text.strip())
        self.assertTrue(all(len(c) <= 100 for c in recall.chunks("x" * 950, 100)))
        self.assertEqual(recall.chunks(""), [])

    def test_meaning_finds_it_without_the_words(self):
        self.r.put("n30", "c1/0", "Weekend", "cfg: let's cap what we spend on eating out at 200 dollars a month\nassistant: Noted.")
        self.r.put("n30", "c2/0", "Rex", "cfg: the puppy goes to the vet on Friday\nassistant: Ok.")
        self.assertEqual(self.r.embed_pending()["left"], 0)
        got = self.r.search("what did I decide about my budget")
        self.assertEqual(got[0]["ref"], "c1/0")
        self.assertEqual(got[0]["by"], "meaning")
        self.assertEqual(self.r.search("pet appointment")[0]["ref"], "c2/0")

    def test_words_still_work_when_the_embedding_model_is_down(self):
        r = recall.Recall(self.mind, None)
        r.put("import", "old/1/0", "Garage", "cfg: the shelves should be 16 inches deep")
        self.assertEqual(r.embed_pending()["why"], "no embedding model is set up")
        got = r.search("how deep are the shelves")
        self.assertEqual((got[0]["ref"], got[0]["by"]), ("old/1/0", "words"))

    def test_word_only_scores_follow_how_much_of_the_question_matches(self):
        r = recall.Recall(self.mind, None)
        r.put("n30", "a", "", "cfg: we decided the garage shelves are 16 inches deep")
        r.put("n30", "b", "", "cfg: spaced review works best a day later")
        r.put("n30", "c", "", "cfg: what a day at the beach")
        got = r.search("what did I decide about the garage shelves")
        self.assertEqual(got[0]["ref"], "a")
        self.assertGreaterEqual(got[0]["score"], recall.GOOD)
        weak = r.search("beach day trip planning ideas")
        self.assertTrue(all(h["score"] < recall.GOOD or h["ref"] == "c" for h in weak))
        self.assertLess(next(h["score"] for h in weak if h["ref"] == "b"), recall.GOOD)      # one shared word of five is a guess

    def test_put_again_is_free_and_a_change_replaces(self):
        self.assertEqual(self.r.put("n30", "c1/0", "t", "the trip to Japan is in May"), 1)
        self.assertEqual(self.r.put("n30", "c1/0", "t", "the trip to Japan is in May"), 0)
        self.assertEqual(self.r.put("n30", "c1/0", "t", "the trip to Japan moved to June"), 1)
        self.assertEqual(len(self.r.search("Japan", sources=("n30",))), 1)
        self.assertIn("June", self.r.search("Japan")[0]["text"])

    def test_synced_memory_follows_saves_and_forgets(self):
        m = self.mind.add("FACT", "cfg's savings goal is 5,000 dollars by June")
        self.assertEqual(self.r.sync_memory(), 1)
        self.assertEqual(self.r.sync_memory(), 0)
        self.r.embed_pending()
        self.assertEqual(self.r.search("budget target")[0]["source"], "memory")
        self.mind.x("UPDATE memory SET forgotten=1 WHERE id=?", (m["id"],))
        self.r.sync_memory()
        self.assertEqual(self.r.search("budget target"), [])

    def test_reads_claude_and_chatgpt_exports(self):
        d = Path(self.tmp.name) / "imports"
        (d / "claude").mkdir(parents=True)
        (d / "chatgpt").mkdir()
        (d / "claude" / "conversations.json").write_text(json.dumps([{"uuid": "a1", "name": "Holiday", "chat_messages": [
            {"sender": "human", "text": "Should the Japan trip be in May?", "created_at": "2025-03-01T10:00:00Z"},
            {"sender": "assistant", "text": "May is good: mild weather."},
            {"sender": "human", "text": "Ok, May it is."}]}]))
        (d / "chatgpt" / "conversations.json").write_text(json.dumps([{"id": "g1", "title": "Dog", "mapping": {
            "n1": {"message": {"author": {"role": "user"}, "content": {"parts": ["Which vet for the puppy?"]}, "create_time": 1.0}},
            "n2": {"message": {"author": {"role": "assistant"}, "content": {"parts": ["Try the one on Main St."]}, "create_time": 2.0}},
            "n0": {"message": None}}}]))
        self.assertEqual(self.r.import_folder(d), {"files": 2, "exchanges": 3, "new": 3})
        self.assertEqual(self.r.import_folder(d), {"files": 0, "exchanges": 0, "new": 0})      # unchanged files are not read again
        import zipfile
        with zipfile.ZipFile(d / "export-2026.zip", "w") as z:                                  # an export as it arrives
            z.writestr("conversations.json", json.dumps([{"uuid": "z9", "name": "Zip", "chat_messages": [
                {"sender": "human", "text": "what should the savings target be"}, {"sender": "assistant", "text": "5,000 dollars."}]}]))
            z.writestr("users.json", "[]")
        (d / "half.zip").write_bytes(b"PK not finished")
        self.assertEqual(self.r.import_folder(d), {"files": 1, "exchanges": 1, "new": 1})
        self.r.embed_pending()
        self.assertEqual(self.r.search("holiday plans")[0]["title"], "Holiday")
        self.assertIn("Main St", self.r.search("pet doctor")[0]["text"])

    def test_indexing_waits_for_the_heavy_turn(self):
        import heavy
        self.r.put("n30", "c1/0", "t", "the trip to Japan is in May")
        heavy.take("build", "n30")
        self.assertIn("busy", self.r.embed_pending()["why"])
        heavy.release("n30")
        self.assertEqual(self.r.embed_pending()["done"], 1)
        self.assertIsNone(heavy.holder())

    def test_phone_history_lines_become_exchanges(self):
        lines = [{"id": 1, "c": 1, "role": "USER", "text": "how much should we spend on the holiday", "via": "CHAT", "at": 1000},
                 {"id": 2, "c": 1, "role": "ASSISTANT", "text": "You said 2,000 dollars.", "via": "CHAT", "at": 2000},
                 {"id": 3, "c": 1, "role": "USER", "text": "book the vet for the puppy", "via": "CALL", "at": 3000},
                 {"id": 4, "c": 2, "role": "USER", "text": "flight to Japan in May", "via": "CHAT", "at": 4000}]
        self.assertEqual(self.r.take_lines(lines[:3]), 3)
        self.assertEqual(self.r.take_lines(lines[2:] + [{"id": 5, "c": 1, "role": "ASSISTANT", "text": "Booked for Friday.", "at": 5000}]), 5)
        self.assertEqual(self.r.status()["chunks"], {"n30": 3})
        self.r.embed_pending()
        hit = self.r.search("pet doctor")[0]
        self.assertEqual(hit["ref"], "chat1/3")
        self.assertIn("Booked for Friday", hit["text"])          # the answer joined its question when it arrived later

    def test_ingest_from_the_phone(self):
        n = self.r.ingest([{"ref": "p/1", "title": "x", "text": "we spend too much", "at": 5}, {"ref": 3, "text": "bad"}, {"ref": "p/2", "text": " "}])
        self.assertEqual(n, 1)
        self.assertEqual(self.r.status()["chunks"], {"n30": 1})

    def test_a_reranker_reorders_the_best_matches_and_a_dead_one_is_skipped(self):
        self.r.put("n30", "chat1/1", "", "cfg: which shelves for the garage\nassistant: you were comparing steel and pine shelves", 1.0)
        self.r.put("n30", "chat1/2", "", "cfg: garage shelves decision\nassistant: you decided on the steel shelves for the garage", 2.0)
        recall.RERANK_CLEAR, clear = 9, recall.RERANK_CLEAR      # here every pair gets a second opinion
        self.addCleanup(setattr, recall, "RERANK_CLEAR", clear)
        before = self.r.search("what did I decide about the garage shelves", 2)
        asked = []

        def rerank(q, texts):
            asked.append(texts)
            return [1.0 if "decided on the steel" in t else 0.1 for t in texts]
        self.r.rerank = rerank
        after = self.r.search("what did I decide about the garage shelves", 2)
        self.assertIn("decided on the steel", after[0]["text"])
        self.assertTrue(after[0]["by"].endswith("+rerank"))
        self.assertEqual((after[0]["rerank"], after[1]["rerank"]), (1.0, 0.1))               # its own score, 0 to 1
        self.r.rerank = lambda q, texts: [4.0 if "decided on the steel" in t else -4.0 for t in texts]
        raw = self.r.search("what did I decide about the garage shelves", 2)
        self.assertTrue(0.9 < raw[0]["rerank"] < 1 and 0 < raw[1]["rerank"] < 0.1)          # a raw logit is squashed
        self.r.rerank = rerank
        self.assertEqual([h["score"] for h in after], [h["score"] for h in before])      # the phone's bar is unchanged
        self.r.rerank = lambda q, texts: (_ for _ in ()).throw(OSError("down"))
        self.assertEqual(len(self.r.search("what did I decide about the garage shelves", 2)), 2)      # still answers
        self.r.rerank = rerank
        n = len(asked)
        self.r.search("what did I decide about the garage shelves", 2)
        self.assertEqual(len(asked), n)                                                    # rested for a minute after the failure

    def test_a_clear_winner_needs_no_reranker_and_the_reranker_reads_little(self):
        self.r.put("n30", "chat1/1", "", "cfg: garage shelves decision\nassistant: you decided on the steel shelves for the garage " + "x" * 900, 1.0)
        self.r.put("n30", "chat1/2", "", "cfg: the dog\nassistant: the puppy saw the vet about the garage door", 2.0)
        asked = []
        self.r.rerank = lambda q, texts: asked.append(texts) or [0.5] * len(texts)
        hits = self.r.search("what did I decide about the garage shelves", 2)
        self.assertGreaterEqual(hits[0]["score"] - hits[1]["score"], recall.RERANK_CLEAR)
        self.assertEqual(asked, [])
        recall.RERANK_CLEAR, clear = 9, recall.RERANK_CLEAR
        self.addCleanup(setattr, recall, "RERANK_CLEAR", clear)
        self.r.search("what did I decide about the garage shelves", 2)
        self.assertTrue(asked and all(len(t) <= recall.RERANK_CHARS + 1 for t in asked[0]) and len(asked[0]) <= recall.RERANK_POOL)

    def test_hidden_chat_lines_leave_every_search_and_come_back(self):
        ln = lambda i, role, text: {"id": i, "c": 1, "role": role, "text": text, "at": i * 1000}
        self.r.take_lines([ln(1, "USER", "my locker code is plum tango seven"), ln(2, "ASSISTANT", "Noted, plum tango seven."),
                           ln(3, "USER", "which shelf for the paint"), ln(4, "ASSISTANT", "The top shelf.")])
        find = lambda q: [h["text"] for h in self.r.search(q, 5)]
        self.assertTrue(any("plum tango" in t for t in find("locker code plum tango")))
        self.r.take_lines([], hide=[1, 2])
        self.assertFalse(any("plum tango" in t for t in find("locker code plum tango")))
        self.assertTrue(any("top shelf" in t.lower() for t in find("shelf for the paint")))
        self.assertEqual(self.r.have_lines(), 4)                                      # hidden, not deleted
        self.r.take_lines([ln(5, "USER", "[forgotten]"), ln(6, "ASSISTANT", "Okay.")], hide=[1, 2])
        self.assertFalse(any("[forgotten]" in t for t in find("forgotten okay")))
        self.r.take_lines([], hide=[2])                                                 # the list is the whole truth each time
        self.assertTrue(any("locker code" in t for t in find("locker code plum tango")))
        self.assertFalse(any("Noted, plum" in t for t in find("locker code plum tango")))

    def test_a_forgotten_memory_hides_the_old_exchanges_that_say_it(self):
        self.r.put("n30", "chat1/1", "", "cfg: my locker code is plum tango seven\nassistant: noted", 1.0)
        self.r.put("import", "old/1/1", "gym", "cfg: the locker code plum tango seven again\nassistant: yes", 2.0)
        self.r.put("n30", "chat1/2", "", "cfg: which locker at the gym\nassistant: the blue one", 3.0)
        self.assertEqual(len(self.r.search("locker code plum tango", 5)), 3)
        self.assertTrue(recall.note_forgotten(self.mind, "Locker code is plum tango seven"))
        left = [h["ref"] for h in self.r.search("locker code plum tango", 5)]
        self.assertEqual(left, ["chat1/2"])
        self.assertFalse(recall.note_forgotten(self.mind, "ok"))                           # too little to go by
        self.assertNotIn("is", self.mind.q("SELECT kw FROM recall_gone")[0]["kw"].split())  # key words only, not the sentence

    def test_the_rerank_client_reads_scores_by_index(self):
        post = lambda url, body, timeout: {"results": [{"index": 1, "relevance_score": 0.9}, {"index": 0, "relevance_score": -2.0}]}      # noqa: E731
        self.assertEqual(recall.http_rerank("http://x", post=post)("q", ["a", "b"]), [-2.0, 0.9])
        self.assertIsNone(recall.http_rerank("http://x", post=lambda *a: {"results": []})("q", ["a"]))

    def test_a_long_question_still_finds_the_line_for_a_handoff(self):
        import laptop_app as a
        self.r.put("n30", "chat2/1", "", "cfg: note that beach day is Saturday\nassistant: Noted, beach day is Saturday.", 5.0)
        for i in range(4):
            self.mind.add("NOTE", f"A note about the trip planner app, number {i}: what happened when it asked for a login")
        q = "What happened when I asked you to note something about the beach day on Saturday?"
        out = a.with_memory([{"role": "user", "content": q}], self.mind, q, self.r)[-1]["content"]
        self.assertIn("beach day is Saturday", out)
        self.assertIn("from a past conversation", out)
        self.assertLessEqual(out.count("trip planner"), 2)      # word matches do not crowd it out


    def test_an_item_about_how_to_work_stays_out_of_a_handoffs_notes(self):
        import laptop_app as a
        self.mind.add("NOTE", "After Task: complete the task, identify core learning about France and the capital, report it")
        self.mind.add("LESSON", "When asked about the capital of France answer in one line")
        self.mind.add("FACT", "The trip to France and its capital is booked for May")
        self.r.sync_memory()
        q = "What is the capital of France?"
        out = a.with_memory([{"role": "user", "content": q}], self.mind, q, self.r)[-1]["content"]
        self.assertIn("booked for May", out)
        self.assertNotIn("After Task", out)
        self.assertNotIn("answer in one line", out)

    def test_the_newest_saved_fact_comes_first_and_says_its_day(self):
        import laptop_app as a
        old = self.mind.add("FACT", "cfg's favourite morning drink is black coffee, black coffee every morning")
        new = self.mind.add("FACT", "cfg's favourite morning drink is now green tea")
        self.mind.x("UPDATE memory SET updated=? WHERE id=?", (1700000000, old["id"]))
        self.mind.x("UPDATE memory SET updated=? WHERE id=?", (1760000000, new["id"]))
        q = "What is my favourite morning drink? black coffee?"
        out = a.with_memory([{"role": "user", "content": q}], self.mind, q, None)[-1]["content"]
        self.assertLess(out.index("green tea"), out.index("black coffee every"))      # newest first, whatever matched best
        self.assertIn("(saved 2025-", out)
        self.assertIn("the newest one counts", out)


if __name__ == "__main__":
    unittest.main()
