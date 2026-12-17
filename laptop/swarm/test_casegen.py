"""Tests for casegen.py (step 19). Made-up cases only."""
import random
import unittest

import casegen as cg
import workerbank as wb

HELD_FAMS = ("rle", "merge_intervals")


def code_case(fam, name, seed, split="train"):
    ref = wb._ref(fam, name)
    tests = wb._tests(fam, name, ref, random.Random(seed))
    lvl, _, sig, desc = wb.FAMILIES[fam][:4]
    return {"id": f"gen-{fam}-{seed}", "area": "code.func", "split": split, "level": lvl, "seed": seed,
            "prompt": f"Write a Python function {name}{sig} that {desc}.", "reference": ref, "tests_hidden": tests,
            "origin": "teacher:opus-5-5"}


def reason_case(i):
    a, b = 7 + i, 3 + 2 * i
    return {"id": f"gen-calc-{i}", "area": "reason.calc", "split": "select" if i % 2 else "train", "level": 2,
            "prompt": f"A crate holds {a} rows of {b} jars. How many jars? End with ANSWER.", "answer": str(a * b),
            "reference": f"print({a} * {b})", "origin": "claude:case_writer"}


class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.secret = [code_case(f, wb.FAMILIES[f][1][0], 900 + i, "heldout") for i, f in enumerate(HELD_FAMS)]

    def test_twenty_generated_cases_accepted(self):
        fams = [f for f in wb.FAMILIES if f not in HELD_FAMS][:10]
        cases = [code_case(f, wb.FAMILIES[f][1][-1], 10 + i) for i, f in enumerate(fams)] + [reason_case(i) for i in range(10)]
        self.assertEqual(len(cases), 20)
        bad = {c["id"]: b for c in cases if (b := cg.check(c, self.secret))}
        self.assertEqual(bad, {})
        self.assertTrue(all(c["split"] in ("train", "select") for c in cases))

    def test_renamed_heldout_copy_refused(self):
        h = self.secret[0]
        copy = dict(h, id="sneaky", split="train", origin="teacher:opus-5-5",
                    prompt=h["prompt"].replace("run_length", "squash_runs").replace("s)", "text)"),
                    reference=h["reference"].replace("run_length", "squash_runs").replace("out", "pieces").replace("(s)", "(text)").replace("s[", "text[").replace("len(s)", "len(text)"),
                    tests_hidden=h["tests_hidden"].replace("run_length", "squash_runs"))
        why = cg.check(copy, self.secret)
        self.assertTrue(any("too close" in w for w in why), why)

    def test_heldout_split_and_bad_reference_refused(self):
        c = reason_case(1)
        self.assertIn("split must be train or select", cg.check(dict(c, split="heldout"), self.secret))
        self.assertIn("reference output does not match the answer", cg.check(dict(c, answer="1"), self.secret))
        weak = code_case("sum_evens", "add_evens", 5)
        weak["tests_hidden"] = "assert add_evens([]) == 0\n"
        self.assertTrue(any(w.startswith("mutation check") for w in cg.check(weak, self.secret)))


if __name__ == "__main__":
    unittest.main()
