"""Step 23 (docs/SWARM_WORKER_DESIGN.md 3.14): train_log records only. 100 percent of records valid; no held-out,
select or tainted id; the privacy gate on every record; the switch off by default; a fine-tune is only a cfg-yes
proposal (YES_KINDS fine_tune). Temp folders only, no network."""
import json
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "worker-agent"))

import agent_hub as ah  # noqa: E402
import privacy  # noqa: E402
import switches  # noqa: E402
import trainlog  # noqa: E402
from split import autoloop, heldout  # noqa: E402

HELD_PROMPT = "Return the sum of the squares of the odd numbers in the list xs, in one pass."
SELECT_PROMPT = "Count the vowels in the word s and return the count as an integer value."
TRAIN_PROMPT = "Write dedupe_keep_order(xs) that drops repeated items and keeps the first of each."
HIDDEN = "assert dedupe_keep_order([]) == []\nassert dedupe_keep_order([3, 1, 3]) == [3, 1]"
GOOD = "def dedupe_keep_order(xs):\n    seen = set()\n    return [x for x in xs if not (x in seen or seen.add(x))]"
BAD = "def dedupe_keep_order(xs):\n    return xs"


def make_bank(root: Path) -> Path:
    bank = root / "bank"
    (bank / "worker").mkdir(parents=True)
    (bank / "worker" / "heldout.ids").write_text("w-held-1\n", encoding="utf-8")
    (bank / "worker" / "select.ids").write_text("w-sel-1\n", encoding="utf-8")
    cases = [{"id": "w-held-1", "split": "train", "prompt": HELD_PROMPT},
             {"id": "w-sel-1", "prompt": SELECT_PROMPT},
             {"id": "w-train-1", "split": "train", "prompt": TRAIN_PROMPT},
             {"id": "w-train-2", "split": "train", "prompt": "Write add(a, b) that returns a plus b."}]
    (bank / "worker" / "code.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cases), encoding="utf-8")
    return bank


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="geeg-step23-"))
        self.bank = make_bank(self.tmp)
        self.guard = heldout.Guard(self.bank, evalloop_root=self.tmp / "nowhere")
        self.db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.ws = [{"id": f"P{i}", "token": f"tok-P{i}-" + "x" * 20, "model": "qwen2.5-coder-1.5b-q8"}
                   for i in range(1, 9)]
        self.hub = ah.AgentHub(self.db, self.lock, lambda: self.ws, archive=None, rng=lambda: 0.99,
                               guard=self.guard, rest_s=0)
        self.root = self.tmp / "trainlog"
        self.hub.trainlog_root = self.root
        self.log = trainlog.TrainLog(self.root, self.guard, names=("Dana",))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def on(self):
        self.db.execute("INSERT OR REPLACE INTO hub_settings VALUES ('train_log', 'on')")

    def job(self, case="w-train-1", prompt=TRAIN_PROMPT, verified=True, answer=GOOD, lane="real", extra=None,
            body=None, phone=2):
        ex = dict({"case": case, "hidden_tests": HIDDEN, "area": "code.func", "level": 2}, **(extra or {}))
        tid = self.hub.submit({"type": "coding", "prompt": prompt, "worker": f"P{phone + 1}", "lane": lane,
                               "extra": ex})["id"]
        w = self.ws[phone]
        p = self.hub.next_for(w)
        self.assertEqual(p.get("task"), tid)
        b = {"task": tid, "ok": True, "verified": verified, "result": answer, "seconds": 41.5,
             "prompt_tokens": 300, "gen_tokens": 90, "split": "train"}
        b.update(body or {})
        self.hub.result(w, b)
        return tid

    def lines(self):
        out = []
        for p in sorted(self.root.glob("*.jsonl")):
            if p.name == trainlog.CORRECTIONS:
                continue
            out += [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]
        return out

    def raw(self):
        return "".join(p.read_text(encoding="utf-8") for p in self.root.rglob("*") if p.is_file()) \
            if self.root.exists() else ""


class SwitchTest(Base):
    def test_off_by_default_writes_nothing(self):
        self.assertEqual(switches.BY_NAME["train_log"].default, "off")
        self.assertEqual(self.hub.switch("train_log"), "off")
        self.job()
        self.assertFalse(self.root.exists())

    def test_commands(self):
        self.assertEqual(switches.parse_command("trainlog.on"), ("train_log", "on"))
        self.assertEqual(switches.parse_command("trainlog.off"), ("train_log", "off"))
        doc = (HERE.parents[1] / "docs" / "COMMANDS.md").read_text(encoding="utf-8")
        self.assertIn("py trainlog.py", doc)
        self.assertIn("### train_log", doc)

    def test_default_root_follows_geeg_root(self):
        with mock.patch.dict("os.environ", {"GEEG_ROOT": str(self.tmp / "g")}, clear=False):
            import os
            os.environ.pop("GEEG_TRAINLOG", None)
            self.assertEqual(trainlog.default_root(), self.tmp / "g" / "trainlog")


class RecordsTest(Base):
    def test_every_record_valid(self):
        self.on()
        self.job(verified=True)
        self.job(verified=False, answer=BAD)
        self.job(case="w-train-2", prompt="Write add(a, b) that returns a plus b.", answer="def add(a, b): return a+b")
        wr = {"schema": "worker_result.v1", "job": "phone-side-id", "phone": "P3", "model": "x", "status": "done",
              "answer": GOOD, "drafts": [{"n": 1, "t": 0.6, "tokens": 90, "s": 20.0, "ruff": "ok",
                                         "own_tests": "2/2"}], "chosen": 1, "rule": "single",
              "self_check": "pass", "lessons_used": [], "tainted": False, "inject_seen": 0, "seconds": 30.0,
              "tokens_in": 300, "tokens_out": 90}
        self.job(body=dict(wr, memory=[{"kind": "fix", "text": "x"}], used=["m1"]))
        recs = self.lines()
        self.assertEqual(len(recs), 4)
        for r in recs:
            self.assertEqual(trainlog.errors(r), [], r)
            self.assertIsNone(trainlog.refuse(r, self.guard, ("Dana",)))
            self.assertEqual(r["case"]["split"], "train")
            self.assertEqual(r["worker_result"]["schema"], "worker_result.v1")
            self.assertNotIn("memory", r["worker_result"])
            self.assertNotIn("split", r["worker_result"])
            self.assertEqual(r["quant"], "q8")
            self.assertEqual(r["tests"], HIDDEN)
        self.assertEqual(self.log.check(), [])
        self.assertEqual(self.log.counts()[recs[0]["at"][:10]]["written"], 4)
        self.assertEqual([r["pref"] for r in recs[:2]], ["chosen", "rejected"])
        self.assertEqual(recs[3]["worker_result"]["drafts"][0]["own_tests"], "2/2")
        self.assertEqual(recs[3]["worker_result"]["job"], recs[3]["job"])  # the hub's job id, not the phone's

    def test_no_heldout_select_or_tainted_id(self):
        self.on()
        held = self.job(case="w-held-1", prompt=HELD_PROMPT)       # body says split train: still held out
        sel = self.job(case="w-sel-1", prompt=SELECT_PROMPT)
        t1 = self.job(case="w-train-2", body={"tainted": True})
        t2 = self.job(case="w-train-2", extra={"taint_from": ["s1"]})
        t3 = self.job(case="w-train-2", body={"inject_seen": 1})
        ok = self.job()
        recs = self.lines()
        self.assertEqual([r["job"] for r in recs], [str(ok)])
        text = self.raw()
        for bad in ("w-held-1", "w-sel-1", HELD_PROMPT[:30], SELECT_PROMPT[:30]):
            self.assertNotIn(bad, text)
        self.assertFalse({str(x) for x in (held, sel, t1, t2, t3)} & {r["job"] for r in recs})
        c = list(self.log.counts().values())[0]
        self.assertEqual((c["heldout"], c["select"], c["tainted"], c["written"]), (1, 1, 3, 1))

    def test_id_added_to_heldout_later_is_dropped_at_use(self):
        self.on()
        self.job(case="w-train-2", prompt="Write add(a, b) that returns a plus b.", answer="def add(a,b): return a+b")
        self.job()
        self.assertEqual(len(self.log.records()), 2)
        (self.bank / "worker" / "heldout.ids").write_text("w-held-1\nw-train-1\n", encoding="utf-8")
        recs = self.log.records()
        self.assertEqual([r["case"]["id"] for r in recs], ["w-train-2"])
        self.assertEqual(len(self.log.check()), 1)
        self.assertEqual(self.log.pairs(), [])

    def test_leak_of_heldout_prompt_refused(self):
        self.on()
        self.job(answer="# " + HELD_PROMPT + "\n" + GOOD)
        self.assertEqual(self.lines(), [])
        self.assertEqual(list(self.log.counts().values())[0]["leak"], 1)

    def test_shadow_and_unfinished_not_logged(self):
        self.on()
        self.job(body={"status": "preempted"})
        self.job(body={"status": "memguard"})
        self.assertEqual(self.lines(), [])
        rec, why = trainlog.build({"id": 9, "lane": "shadow", "prompt": "hi", "type": "coding"}, {"ok": True},
                                  "P3", "train")
        self.assertEqual((rec, why), (None, "shadow"))


class PrivacyTest(Base):
    def test_privacy_gate_on_every_record(self):
        self.on()
        seen = []
        real = privacy.screen

        def spy(x, names=None):
            if isinstance(x, dict) and x.get("schema") == trainlog.SCHEMA:
                seen.append(x["id"])
            return real(x, names)

        with mock.patch.object(privacy, "screen", spy):
            self.job()
            self.job(verified=False, answer=BAD)
        self.assertEqual(len(seen), 2)
        self.assertEqual(sorted(seen), sorted(r["id"] for r in self.lines()))

    def test_personal_record_refused(self):
        self.on()
        self.job(answer=GOOD + "\n# mail me at someone@example.com")
        self.assertEqual(self.lines(), [])
        self.assertEqual(list(self.log.counts().values())[0]["privacy"], 1)
        rec, _ = trainlog.build({"id": 5, "lane": "real", "prompt": TRAIN_PROMPT, "type": "coding",
                                 "extra": {"case": "w-train-1"}}, {"ok": True, "result": "ask Dana"}, "P3", "train")
        self.assertEqual(self.log.write(rec), "privacy")
        self.assertEqual(self.lines(), [])

    def test_correction_merged_and_screened(self):
        self.on()
        tid = self.job(verified=False, answer=BAD)
        self.assertEqual(self.log.correct(tid, GOOD, "claude-opus-5-5"), "written")
        self.assertEqual(self.log.correct(tid, "Dana says " + GOOD, "claude-opus-5-5"), "privacy")
        self.assertEqual(self.log.correct(tid, HELD_PROMPT, "claude-opus-5-5"), "heldout")
        self.assertEqual(self.log.records()[0]["correction"], GOOD)


class ProposalTest(Base):
    def test_pairs_and_fine_tune_proposal(self):
        self.on()
        self.job(verified=False, answer=BAD)
        self.job(verified=True)
        self.assertEqual(len(self.log.pairs()), 1)
        self.assertIn("fine_tune", autoloop.YES_KINDS)
        yes = self.tmp / "yes"
        iid = self.log.propose(yes, "code.func held-out 0.61 (n=60)", ["P1", "P5"])
        self.assertTrue(iid)
        items = autoloop.CfgYes(yes).open_items()
        self.assertEqual([d["kind"] for d in items], ["fine_tune"])
        self.assertIn("2 records", items[0]["what"])
        self.assertIn("P1, P5", items[0]["what"])
        self.assertNotIn("dedupe", json.dumps(items))
        self.assertFalse(list(self.root.glob("*.bin")) or list(self.root.glob("*.gguf")))

    def test_cli_check(self):
        self.on()
        self.job()
        with mock.patch("sys.stdout"):
            self.assertEqual(trainlog.main(["check", "--root", str(self.root), "--bank", str(self.bank)]), 0)
        (self.bank / "worker" / "select.ids").write_text("w-sel-1\nw-train-1\n", encoding="utf-8")
        with mock.patch("sys.stdout"):
            self.assertEqual(trainlog.main(["check", "--root", str(self.root), "--bank", str(self.bank)]), 1)


if __name__ == "__main__":
    unittest.main()
