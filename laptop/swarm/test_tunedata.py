import json
import tempfile
import unittest
from pathlib import Path

import tunedata


def claude(convs):
    return json.dumps([{"uuid": cid, "name": cid, "chat_messages": [{"sender": s, "text": t} for s, t in msgs]} for cid, msgs in convs])


class TuneData(unittest.TestCase):
    def test_secrets_are_blanked(self):
        text, n = tunedata.scrub("my api key: sk-abcdefghijklmnopqrstu and password is hunter22, mail me at a.b@x.org or 415-555-0199")
        self.assertGreaterEqual(n, 4)
        for gone in ("sk-abc", "hunter22", "a.b@x.org", "555-0199"):
            self.assertNotIn(gone, text)

    def test_build_writes_clean_examples_and_a_report(self):
        with tempfile.TemporaryDirectory() as d:
            imp = Path(d) / "imports" / "claude"
            imp.mkdir(parents=True)
            convs = [(f"c{i}", [("human", f"How do I plan shelf number {i} for the garage?"),
                                ("assistant", f"Measure the wall first, then cut board {i} to length and fix it level.")]) for i in range(40)]
            convs.append(("dup", convs[0][1]))
            convs.append(("ref", [("human", "Write me something nice please"), ("assistant", "I'm sorry, I can't help with that request.")]))
            convs.append(("open", [("human", "A question that never got an answer")]))
            convs.append(("key", [("human", "My token = abcd1234efgh, is that safe to post?"), ("assistant", "No. Rotate that token now and keep it private.")]))
            (imp / "conversations.json").write_text(claude(convs))
            r = tunedata.build(Path(d) / "imports", Path(d) / "tuning", "run1")
            self.assertEqual((r["files"], r["kept"]), (1, 41))
            self.assertEqual(r["left_out"]["duplicate"], 1)
            self.assertEqual(r["left_out"]["refusal"], 1)
            self.assertEqual(r["left_out"]["no_answer"], 1)
            self.assertEqual(r["left_out"]["secrets_hidden"], 1)
            self.assertEqual(r["train"] + r["val"], 41)
            folder = Path(d) / "tuning" / "run1"
            lines = [json.loads(x) for x in (folder / "train.jsonl").read_text().splitlines()]
            self.assertEqual([m["role"] for m in lines[0]["messages"]], ["user", "assistant"])
            self.assertNotIn("abcd1234efgh", (folder / "train.jsonl").read_text() + (folder / "val.jsonl").read_text())
            again = tunedata.build(Path(d) / "imports", Path(d) / "tuning", "run2")
            self.assertEqual((again["train"], again["val"]), (r["train"], r["val"]))      # the same split every time


if __name__ == "__main__":
    unittest.main()
