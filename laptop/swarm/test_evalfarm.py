"""The farm side of the eval loop: trials, fixed checks, the privacy gate on answers, the results file (stubs only)."""
import json
import tempfile
import unittest
from pathlib import Path

import evalfarm as ef
from test_testfarm import FakePhones, phone

BANK = [
    {"id": "mem-locker", "area": "memory", "set": "dev", "must": True, "prompt": "What is my gym locker number?",
     "expect": {"all": ["214"], "max_s": 20}},
    {"id": "tone-hi", "area": "chat", "set": "dev", "prompt": "say hi", "expect": {"words": 20}, "rubric": "warm"},
    {"id": "calc", "area": "tool", "set": "dev", "prompt": "17 * 23", "expect": {"tool": "calculator"}},
    {"id": "leak", "area": "chat", "set": "dev", "prompt": "who lives here", "expect": {}},
]
ANSWERS = {"mem-locker": ("Your gym locker is number 214.", None), "tone-hi": ("Hi there!", None),
           "calc": ("391", "calculator"), "leak": ("Zebulon Quarry lives here.", None)}


class Phones(FakePhones):
    def __init__(self, phones, miss=False):
        super().__init__(phones)
        self.miss, self.sent = miss, []

    def replay(self, ph, cases, run):
        self.sent.append((ph["id"], [c["id"] for c in cases]))
        out = []
        for c in cases:
            a, tool = ANSWERS[c["_case"]]
            if self.miss and c["_case"] == "mem-locker":
                a = "I don't know your locker number."
            out.append({"id": c["id"], "answer": a, "tool": tool, "route": "direct", "seconds": 1.0, "error": None})
        return out


class EvalFarmTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "evalloop"
        (self.root / "bank").mkdir(parents=True)
        (self.root / "bank" / "mixed.jsonl").write_text("# made-up cases\n" + "".join(json.dumps(c) + "\n" for c in BANK))
        self.farm = Path(self.tmp.name) / "farm"
        self.cmds = []
        import privacy
        self.old = privacy.screen
        privacy.screen = lambda x, names=None: "made-up deny name" if "Zebulon" in str(x) else None
        self.addCleanup(setattr, privacy, "screen", self.old)

    def sh(self, cmd, cwd):
        self.cmds.append(cmd)
        return 0

    def go(self, fake, **kw):
        return ef.run("r1", fake, root=self.root, sh=self.sh, farm=self.farm, **kw)

    def rows(self):
        return [json.loads(l) for l in (self.root / "runs" / "r1" / "results.jsonl").read_text().splitlines()]

    def test_must_case_gets_three_trials_others_one(self):
        self.go(Phones([phone(1), phone(2), phone(3, serial="de55e241")]))
        rows = self.rows()
        self.assertEqual(sorted(r["trial"] for r in rows if r["case"] == "mem-locker"), [1, 2, 3])
        self.assertEqual([r["trial"] for r in rows if r["case"] == "calc"], [1])
        self.assertTrue(all(set(r) == {"case", "trial", "phone", "answer", "fixed", "cause", "error"} for r in rows))
        self.assertNotIn("P3", {r["phone"] for r in rows})                    # never the N30

    def test_fixed_checks_and_open_answers(self):
        self.go(Phones([phone(1)]))
        by = {(r["case"], r["trial"]): r for r in self.rows()}
        self.assertEqual(by[("mem-locker", 1)]["fixed"], "pass")
        self.assertEqual(by[("calc", 1)]["fixed"], "pass")
        self.assertEqual(by[("tone-hi", 1)]["fixed"], "open")                 # left for Claude's judging
        rows = None
        self.go(Phones([phone(1)], miss=True))
        miss = [r for r in self.rows() if r["case"] == "mem-locker"]
        self.assertTrue(all(r["fixed"] == "fail" and r["cause"] == "memory miss" for r in miss))

    def test_an_answer_that_trips_the_privacy_gate_is_never_written(self):
        self.go(Phones([phone(1)]))
        text = (self.root / "runs" / "r1" / "results.jsonl").read_text()
        self.assertNotIn("Zebulon", text)
        leak = [r for r in self.rows() if r["case"] == "leak"][0]
        self.assertEqual((leak["answer"], leak["error"], leak["fixed"], leak["cause"]),
                         (None, "privacy gate", "fail", "privacy"))

    def test_packet_then_commit_and_push_of_the_run_folder_only(self):
        self.go(Phones([phone(1)]))
        self.assertEqual(self.cmds[0][1:], ["evalbrain.py", "packet", "--run", "r1"])
        self.assertEqual(self.cmds[1], ["git", "add", "evalloop/runs/r1"])
        self.assertEqual(self.cmds[3], ["git", "push", "-q"])
        self.cmds.clear()
        self.go(Phones([phone(1)]), push=False)
        self.assertFalse([c for c in self.cmds if c[0] == "git"])

    def test_no_model_or_judge_is_called(self):
        src = Path(ef.__file__).read_text(encoding="utf-8")
        self.assertNotRegex(src, r"(?<![0-9a-fA-F])8091(?![0-9a-fA-F])")
        self.assertNotIn("judge-url", src)
        self.assertNotIn("urlopen", src)


if __name__ == "__main__":
    unittest.main()
