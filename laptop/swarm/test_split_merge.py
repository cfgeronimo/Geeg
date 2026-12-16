"""Tests for split/merge.py (design section 9). A fake ask(); no models, no network."""
import ast
import unittest

from split import contract, merge

GOAL = "Compare a heat pump and a gas furnace: upfront cost, running cost, lifespan, upkeep."
STEPS = [contract.step(f"s{i}", "research", t, format="short_text")
         for i, t in enumerate(["Upfront cost of each", "Running cost of each", "Lifespan of each", "Upkeep of each"], 1)]


def fake_ask(log):
    def ask(prompt, max_tokens):
        log.append((prompt, max_tokens))
        return f"part {len(log)}"
    return ask


def verified_all():
    return {"s1": {"answer": "Heat pump 12k, furnace 6k.", "votes": 2, "checker": True, "code_verified": False},
            "s2": {"answer": "Heat pump runs cheaper.", "votes": 1, "checker": True, "code_verified": False},
            "s3": {"answer": "15 and 20 years.", "votes": 1, "checker": None, "code_verified": False},
            "s4": {"answer": "Yearly service for both.", "votes": 3, "checker": None, "code_verified": False}}


class Assemble(unittest.TestCase):
    def test_imports_dedup_and_last_def_wins(self):
        a = "```python\nimport re\nfrom pathlib import Path\n\ndef parse(t):\n    return 1\n```"
        b = "import re\nimport json\n\ndef shift(c):\n    return c\n\ndef parse(t):\n    return 2\n"
        c = "from __future__ import annotations\nimport re\n\n@staticmethod\ndef write(c):\n    return ''\n"
        out = merge.assemble_code([a, b, c])
        ast.parse(out)
        self.assertEqual(out.count("import re"), 1)
        self.assertTrue(out.startswith("from __future__ import annotations"))
        self.assertEqual(out.count("def parse"), 1)
        self.assertIn("return 2", out)
        self.assertNotIn("return 1", out)
        self.assertIn("@staticmethod\ndef write", out)
        head = out.split("\n\n\n")[0]
        self.assertIn("import json", head)
        self.assertIn("from pathlib import Path", head)

    def test_junk_parts_do_not_crash(self):
        out = merge.assemble_code(["import os\nx = '\x00'", "x = " + "-" * 200000 + "1", "import os"])
        self.assertEqual(out.count("import os"), 1)

    def test_part_that_does_not_parse(self):
        out = merge.assemble_code(["import os\ndef broken(:\n    pass", "import os\nx = 1"])
        self.assertEqual(out.count("import os"), 1)


class Prompt(unittest.TestCase):
    def test_no_unverified_text(self):
        p = contract.plan("j-1", GOAL, STEPS)
        v = verified_all()
        v["s3"] = {"answer": "SECRET-UNVERIFIED", "ok": False}
        del v["s4"]
        text = merge.merge_prompt(p, v)
        self.assertNotIn("SECRET-UNVERIFIED", text)
        self.assertNotIn("[s3]", text)
        self.assertNotIn("[s4]", text)
        self.assertIn("[s1] Upfront cost of each (2 agree, checker pass)", text)
        self.assertIn("Write at most 400 tokens", text)
        self.assertIn(GOAL, text)

    def test_unsure_shows_both(self):
        p = contract.plan("j-1", GOAL, STEPS[:1])
        text = merge.merge_prompt(p, {"s1": {"answer": None, "unsure": True, "options": ["12k", "9k"]}})
        self.assertIn("12k OR 9k", text)
        self.assertIn("not sure", text)


class Merge(unittest.TestCase):
    def test_short_is_one_call(self):
        log = []
        r = merge.merge(contract.plan("j-1", GOAL, STEPS), verified_all(), fake_ask(log))
        self.assertEqual((r["calls"], r["pieces"], r["text"]), (1, 1, "part 1"))
        self.assertEqual(log[0][1], 400)

    def test_report_in_pieces(self):
        log = []
        p = contract.plan("j-1", GOAL, STEPS, merge_style="report")
        r = merge.merge(p, verified_all(), fake_ask(log))
        self.assertEqual((r["calls"], r["pieces"]), (2, 2))
        self.assertEqual(r["text"], "part 1\n\npart 2")
        self.assertIn("[s1]", log[0][0])
        self.assertIn("[s2]", log[0][0])
        self.assertNotIn("[s3]", log[0][0])
        self.assertIn("[s3]", log[1][0])
        self.assertTrue(all(mt <= 400 for _, mt in log))

    def test_long_answer_pieces_by_length(self):
        log = []
        p = contract.plan("j-1", GOAL, STEPS, merge_tokens=1200)
        r = merge.merge(p, verified_all(), fake_ask(log), max_tokens=400)
        self.assertEqual(r["pieces"], 3)
        self.assertEqual(len(log), 3)

    def test_given_pieces(self):
        log = []
        r = merge.merge(contract.plan("j-1", GOAL, STEPS), verified_all(), fake_ask(log), pieces=[["s1"], ["s2", "s3", "s4"]])
        self.assertEqual(r["pieces"], 2)

    def test_code_style(self):
        steps = [contract.step("s1", "code", "parse", format="code"), contract.step("s2", "code", "shift", format="code")]
        p = contract.plan("j-1", "srt tool", steps, merge_style="code")
        v = {"s1": {"answer": "```python\nimport re\ndef parse(t):\n    return re.split('x', t)\n```", "code_verified": True},
             "s2": {"answer": "import re\ndef shift(c, s):\n    return c", "code_verified": True}}
        log = []
        r = merge.merge(p, v, fake_ask(log))
        self.assertEqual(r["calls"], 1)
        self.assertLessEqual(log[0][1], 120)
        self.assertEqual(r["text"].count("import re"), 1)
        self.assertTrue(r["text"].endswith("part 1"))


class Score(unittest.TestCase):
    def test_values(self):
        p = contract.plan("j-1", GOAL, STEPS)
        v = {"s1": {"answer": "x", "code_verified": True},
             "s2": {"answer": "x", "votes": 2, "checker": True},
             "s3": {"answer": "x", "checker": True},
             "s4": {"answer": "x"}}
        self.assertAlmostEqual(merge.score(p, v), (1.0 + 0.8 + 0.6 + 0.3) / 4, places=3)
        del v["s4"]
        self.assertAlmostEqual(merge.score(p, v), (1.0 + 0.8 + 0.6) / 4, places=3)

    def test_coverage(self):
        p = contract.plan("j-1", GOAL, STEPS)
        v = {s["id"]: {"answer": "ok", "code_verified": True} for s in STEPS}
        self.assertEqual(merge.score(p, v, ["upfront cost", "lifespan"]), 1.0)
        self.assertEqual(merge.score(p, v, ["upfront cost", "noise level"]), 0.5)
        self.assertEqual(merge.score(p, v, {"a": True, "b": False, "c": True, "d": True}), 0.75)

    def test_fallback(self):
        self.assertFalse(merge.should_fallback(0.4, True, 100))      # F3: a passed final check keeps a low score
        self.assertTrue(merge.should_fallback(0.4, None, 100))
        self.assertTrue(merge.should_fallback(0.9, False, 100))
        self.assertTrue(merge.should_fallback(0.9, True, 0))
        self.assertFalse(merge.should_fallback(0.5, True, 10))
        self.assertFalse(merge.should_fallback(0.9, None, None))


class Explain(unittest.TestCase):
    def test_line(self):
        steps = [contract.step(f"s{i}", "code", f"part {i}", format="code") for i in range(1, 5)]
        p = contract.plan("j-1", "tool", steps)
        v = {"s1": {"answer": "a", "code_verified": True}, "s2": {"answer": "a", "code_verified": True},
             "s3": {"answer": "a", "code_verified": True}, "s4": {"answer": "a", "votes": 2}}
        self.assertEqual(merge.explain(p, v, ["P1", "P3", "P5", "P3"], 41.2),
                         "Split into 4 parts on 3 phones; 3 checked by running the code, 1 by two phones agreeing; 41 s.")

    def test_laptop_and_missing(self):
        p = contract.plan("j-1", "x", STEPS[:2])
        line = merge.explain(p, {"s1": {"answer": "a", "checker": True}}, ["P2", "L1"], 9)
        self.assertEqual(line, "Split into 2 parts on 1 phone and the laptop; 1 by a checker model, 1 not answered; 9 s.")


if __name__ == "__main__":
    unittest.main()
