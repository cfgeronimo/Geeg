"""Eval loop run on the farm build (stubs only): what goes to a phone, area split, results, cleanup, worker back."""
import json
import tempfile
import unittest
from pathlib import Path

import evalapp as ea
import testfarm as tf
from test_testfarm import FakePhones, mkapk, phone

BANK = [
    {"id": "chat-r02", "area": "chat", "set": "regression", "kind": "chat", "must": True,
     "turns": ["remember that the bins go out on Thursday", "when do the bins go out"], "expect": {"all": ["Thursday"]}},
    {"id": "chat-d02", "area": "chat", "set": "dev", "kind": "chat", "say": "hey", "rubric": "natural",
     "ideal": "a short warm hello"},
    {"id": "coding-d01", "area": "coding", "set": "dev", "kind": "chat", "say": "Write is_even(n).",
     "expect": {"all": ["def is_even"]}, "tests": "assert is_even(4) and not is_even(7)"},
    {"id": "tasks-d01", "area": "tasks", "set": "dev", "kind": "chat", "say": "set a timer for 5 minutes",
     "expect": {"any": ["timer", "5 minutes"]}},
]
GOT = {"chat-r02": "They go out on Thursday.", "chat-d02": "Hey! Good to hear from you.",
       "coding-d01": "```python\ndef is_even(n):\n    return n % 2 == 0\n```", "tasks-d01": "Timer set for 5 minutes."}


class WakePhones(FakePhones):
    def wake(self, ph): pass


class Api:
    def __init__(self, ram=4_000_000, slow=None, empty=None):
        self.ram, self.slow, self.empty = ram, slow, empty or set()
        self.pushed, self.log, self.workers = [], [], {}
        self.pending = {}

    def free_kb(self, ph): return self.ram
    def storage_kb(self, ph): return 10_000_000
    def stop_worker(self, ph): self.workers[ph["id"]] = "stopped"; self.log.append(("stop", ph["id"]))
    def start_worker(self, ph): self.workers[ph["id"]] = "up"; self.log.append(("start", ph["id"]))

    def push_file(self, ph, local, remote_dir, name):
        body = Path(local).read_text(encoding="utf-8", errors="replace") if name.endswith(".jsonl") else ""
        self.pushed.append((ph["id"], remote_dir, name, body))
        if name.endswith(".jsonl"):
            self.pending[ph["id"]] = [json.loads(l) for l in body.splitlines()]

    def run_cases(self, ph, name, timeout, model=None): self.log.append(("cases", ph["id"]))

    def results(self, ph):
        if ph["id"] in self.empty:
            return []
        out = []
        for c in self.pending.pop(ph["id"], []):
            base = c["id"].split("~")[0]
            out.append({"id": c["id"], "kind": "chat", "pass": True, "got": GOT[base],
                        "ms": 200_000 if self.slow == ph["id"] else 1500})
        return out

    def run_tests(self, ph, code):
        self.log.append(("tests", ph["id"]))
        return "def is_even" in code and "assert" in code

    def cleanup(self, ph): self.log.append(("cleanup", ph["id"])); return True


class EvalAppTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        self.root = d / "evalloop"
        (self.root / "bank").mkdir(parents=True)
        (self.root / "bank" / "all.jsonl").write_text("".join(json.dumps(c) + "\n" for c in BANK))
        self.apk, self.tapk, self.model = d / "a.apk", d / "t.apk", d / "Made-up-model.Q4_0.gguf"
        mkapk(self.apk, {"assets/x.txt": "made-up"})
        mkapk(self.tapk, {"classes.dex": "x"})
        self.model.write_bytes(b"gguf")
        self.cmds = []
        ea.device_name = lambda ph: f"Made-up device {ph['id']}"

    def go(self, api, phones=None, **kw):
        fake = WakePhones(phones or [phone(1), phone(2), phone(7)])
        out = ea.run("r1", str(self.apk), str(self.tapk), self.model, api=api, tfp=fake, root=self.root,
                     sh=lambda c, cwd: self.cmds.append(c) or 0, farm=Path(self.tmp.name) / "farm", log=lambda m: None,
                     **kw)
        return out, fake

    def rows(self):
        return [json.loads(l) for l in (self.root / "runs" / "r1" / "results.jsonl").read_text().splitlines()]

    def test_small_phones_run_the_apps_own_cases_and_fast_cpus_get_the_fast_build(self):
        class A(Api):
            def results(s, ph):
                if ph["id"] == "P5":
                    return [{"id": "tool-01", "kind": "tool", "pass": True, "ms": 12},
                            {"id": "sorter-01", "kind": "sorter", "pass": False, "ms": 3}]
                return super().results(ph)

        class F(WakePhones):
            got = {}

            def fast(s, ph):
                return ph["id"] in ("P5", "P7")

            def install(s, ph, apk, test_apk):
                s.got[ph["id"]] = Path(apk).name
                return super().install(ph, apk, test_apk)
        fast = Path(self.tmp.name) / "fast.apk"
        fast.write_bytes(self.apk.read_bytes())
        fake = F([phone(1), phone(5), phone(7)])
        out = ea.run("r1", str(self.apk), str(self.tapk), self.model, api=A(), tfp=fake, root=self.root,
                     sh=lambda c, cwd: 0, farm=Path(self.tmp.name) / "farm", log=lambda m: None,
                     phones=("P1", "P7"), nonmodel=("P5",), apk_fast=str(fast))
        self.assertEqual(out["app_cases"]["P5"], {"ran": 2, "skipped": 0, "passed": 1, "error": None})
        self.assertEqual(fake.got, {"P1": self.apk.name, "P5": "fast.apk", "P7": "fast.apk"})
        self.assertTrue((self.root / "runs" / "r1" / "app_cases.json").exists())
        self.assertNotIn("P5", {r["phone"] for r in self.rows()})

    def test_only_safe_fields_reach_the_phone(self):
        api = Api()
        self.go(api)
        sent = [json.loads(l) for _, _, n, b in api.pushed if n.endswith(".jsonl") for l in b.splitlines()]
        self.assertTrue(sent)
        for c in sent:
            self.assertLessEqual(set(c), set(ea.CASE_FIELDS))
            self.assertNotIn("expect", c)
            self.assertNotIn("tests", c)

    def test_results_carry_model_device_ms_and_code_checks(self):
        out, _ = self.go(Api())
        rows = self.rows()
        self.assertEqual(sorted(r["trial"] for r in rows if r["case"] == "chat-r02"), [1, 2, 3])
        by = {r["case"]: r for r in rows}
        self.assertEqual(by["coding-d01"]["fixed"], "pass")                     # tests ran on the phone
        self.assertEqual(by["chat-d02"]["fixed"], "open")
        self.assertEqual(by["tasks-d01"]["fixed"], "pass")
        self.assertEqual(by["chat-d02"]["model"], "Made-up-model.Q4_0")
        self.assertTrue(by["chat-d02"]["device"].startswith("Made-up device"))
        self.assertEqual(by["chat-d02"]["ms"], 1500)
        self.assertEqual(self.cmds[0][1:], ["evalbrain.py", "packet", "--run", "r1"])
        self.assertEqual(out["answers"], len(rows))

    def test_every_phone_is_cleaned_and_its_worker_restarted(self):
        api = Api(empty={"P2"})
        out, _ = self.go(api)
        for pid in out["phones"]:
            self.assertEqual(api.workers[pid], "up")
            self.assertIn(("cleanup", pid), api.log)
        self.assertEqual(out["phones"]["P2"]["stopped"], "the app gave no answers (model not loaded?)")

    def test_low_ram_or_slow_phone_is_stopped_and_named(self):
        out, _ = self.go(Api(ram=1_000_000))
        self.assertTrue(all(v["stopped"] == "not enough free RAM for the model" for v in out["phones"].values()))
        out, _ = self.go(Api(slow="P1"))
        self.assertEqual(out["phones"]["P1"]["stopped"], "an answer took over 180 s")

    def test_n30_and_phones_outside_the_list_never_take_part(self):
        api = Api()
        out, _ = self.go(api, phones=[phone(1), phone(5), phone(9, serial="de55e241")])
        self.assertEqual(set(out["phones"]), {"P1"})

    def test_cases_from_another_file_with_a_time_limit(self):
        tg = Path(self.tmp.name) / "together.jsonl"
        tg.write_text("# made up\n" + json.dumps({"id": "tasks-d01", "area": "tasks", "set": "dev", "kind": "chat",
                                                  "say": "timer", "limit_ms": 1000, "expect": {"any": ["Timer"]}}) + "\n"
                      + json.dumps({"id": "chat-d02", "area": "chat", "set": "dev", "kind": "chat", "say": "x"}) + "\n")
        self.go(Api(), case_files=[tg], only_ids=["tasks-d01"])
        rows = self.rows()
        self.assertEqual([(r["case"], r["fixed"], r["cause"]) for r in rows], [("tasks-d01", "fail", "slow")])
        self.assertIn("--cases", self.cmds[0])

    def test_area_split_keeps_areas_together(self):
        items = [{"id": f"{a}{i}", "area": a} for a in ("chat", "tasks", "coding") for i in range(6)]
        parts = ea.split_by_area(items, ["P1", "P2", "P3"])
        self.assertEqual(sorted(len(v) for v in parts.values()), [6, 6, 6])
        self.assertTrue(all(len({i["area"] for i in v}) == 1 for v in parts.values()))


if __name__ == "__main__":
    unittest.main()


class PackApi(Api):
    """The farm app's memory-pack setup line (stub): "_memory_pack", kind setup, "N added, M items in memory"."""

    def __init__(self, held=17, **kw):
        super().__init__(**kw)
        self.held, self.packs = held, []

    def push_file(self, ph, local, remote_dir, name):
        if name.startswith("memory-pack-"):
            self.packs.append((ph["id"], name, Path(local).read_text(encoding="utf-8")))
            return
        super().push_file(ph, local, remote_dir, name)

    def run_cases(self, ph, name, timeout, model=None, memory_pack=None):
        self.log.append(("cases", ph["id"], memory_pack))

    def results(self, ph):
        out = super().results(ph)
        return ([{"id": "_memory_pack", "kind": "setup", "ms": 900,
                  "got": f"12 added, {self.held} items in memory"}] + out) if out else out


class MemoryPackTest(EvalAppTest):
    def test_pack_is_pushed_named_on_each_run_and_meta_has_what_the_app_holds(self):
        api = PackApi(held=17)
        self.go(api, pack_items=12)
        self.assertTrue(api.packs)
        for _, name, body in api.packs:
            rows = [json.loads(l) for l in body.splitlines()]
            self.assertTrue(rows and all(set(r) == {"category", "text"} for r in rows))
            self.assertTrue(all(r["category"] in ea.PACK_KINDS for r in rows))
        self.assertTrue(all(x[2] and x[2].startswith("memory-pack-") for x in api.log if x[0] == "cases"))
        meta = json.loads((self.root / "runs" / "r1" / "meta.json").read_text())
        self.assertEqual(meta["memory_items"], 17)                   # the app's count, not the 12 asked for
        self.assertNotIn("_memory_pack", {r["case"] for r in self.rows()})

    def test_no_pack_no_flag(self):
        api = PackApi()
        self.go(api)
        self.assertFalse(api.packs)
        self.assertTrue(all(x[2] is None for x in api.log if x[0] == "cases"))

    def test_only_allowed_categories_and_fields_go_out(self):
        p = ea.make_pack(0, Path(self.tmp.name), rows=[{"category": "FACT", "text": "The made-up shed code is 1",
                                                        "secret": 1}, {"category": "CONTACT", "text": "x"}])
        self.assertEqual([json.loads(l) for l in p.read_text().splitlines()],
                         [{"category": "FACT", "text": "The made-up shed code is 1"}])


class SplitAndFieldsTest(unittest.TestCase):
    def test_slow_phone_gets_a_smaller_share_and_no_long_area(self):
        items = [{"id": f"{a}{i}", "area": a} for a, n in (("coding", 30), ("complexity", 40), ("chat", 35),
                                                            ("tasks", 50), ("personality", 35)) for i in range(n)]
        out = ea.split_by_area(items, ["P1", "P2", "P3", "P4", "P7"])
        self.assertFalse({i["area"] for i in out["P4"]} & set(ea.LONG_AREAS))
        self.assertLess(len(out["P4"]), min(len(v) for p, v in out.items() if p != "P4"))
        self.assertEqual(sum(len(v) for v in out.values()), len(items))

    def test_tools_field_reaches_the_phone(self):
        got = ea.phone_cases([{"id": "c", "kind": "chat", "say": "made-up", "tools": True, "expect": {"all": ["x"]}}])
        self.assertEqual(got, [{"id": "c", "kind": "chat", "say": "made-up", "tools": True}])


class TokenTest(EvalAppTest):
    def test_token_counts_are_copied_when_the_app_gives_them(self):
        class TokApi(Api):
            def results(self, ph):
                return [dict(r, prompt_tokens=120, completion_tokens=40) for r in super().results(ph)]
        self.go(TokApi())
        self.assertTrue(all(r.get("prompt_tokens") == 120 and r.get("completion_tokens") == 40 for r in self.rows()))

    def test_no_counts_no_fields(self):
        self.go(Api())
        self.assertFalse(any("prompt_tokens" in r for r in self.rows()))


class TokenFlagTest(unittest.TestCase):
    def test_tokens_object_kept_and_a_huge_line_flagged(self):
        rows = [{"tokens": {"prompt": 900, "reused": 600, "written": 40, "answers": 1}} for _ in range(6)]
        rows.append({"tokens": {"prompt": 9000, "reused": 0, "written": 40, "answers": 1}})
        ea.flag_tokens(rows)
        self.assertEqual([("tokens_flag" in r) for r in rows], [False] * 6 + [True])


class Batch2FieldsTest(EvalAppTest):
    def test_tries_follow_trials_for(self):
        import evalfarm as ef
        items = ef.trials([{"id": "a", "must": True}, {"id": "b", "trials": 2, "level": 4}, {"id": "c"}])
        self.assertEqual([i["id"] for i in items], ["a~1", "a~2", "a~3", "b~1", "b~2", "c~1"])

    def test_first_word_time_and_actions_are_kept_and_checked(self):
        seen = []
        import evalbrain
        old = evalbrain.fixed

        def spy(case, got, tests_ok=None, actions=None):
            seen.append(actions)
            return old(case, got, tests_ok, actions)
        evalbrain.fixed = spy
        self.addCleanup(setattr, evalbrain, "fixed", old)

        class A(Api):
            def results(self, ph):
                return [dict(r, first_token_ms=900, actions=[{"tool": "made_up", "confirmed": True}])
                        for r in super().results(ph)]
        self.go(A())
        rows = self.rows()
        self.assertTrue(rows and all(r["first_token_ms"] == 900 and r["actions"] for r in rows))
        self.assertTrue(seen and all(a == [{"tool": "made_up", "confirmed": True}] for a in seen))


class PersonaAndGapsTest(EvalAppTest):
    def setUp(self):
        super().setUp()
        bank = [dict(c) for c in BANK]
        bank[1]["persona_ab"] = True                     # chat-d02
        (self.root / "bank" / "all.jsonl").write_text("".join(json.dumps(c) + "\n" for c in bank))

    def run_json(self):
        return json.loads((self.root / "runs" / "r1" / "run.json").read_text())

    def test_persona_ab_off_by_default_and_noted(self):
        api = Api()
        self.go(api)
        self.assertNotIn(False, {r.get("persona", True) for r in self.rows()})
        self.assertIn("skipped", self.run_json()["persona_ab"])
        self.assertFalse(any("persona" in json.loads(l) for _, _, n, b in api.pushed if n.startswith("cases-")
                             for l in b.splitlines()))

    def test_persona_ab_second_run_with_persona_false(self):
        class A(Api):
            def results(self, ph):
                out = []
                for c in self.pending.pop(ph["id"], []):
                    out.append({"id": c["id"], "kind": "chat", "pass": True, "got": GOT[c["id"].split("~")[0]], "ms": 900})
                return out
        api = A()
        self.go(api, persona_ab=True)
        off = [r for r in self.rows() if r.get("persona") is False]
        self.assertEqual([r["case"] for r in off], ["chat-d02"])
        pushed = [json.loads(l) for _, _, n, b in api.pushed if n.startswith("cases-") for l in b.splitlines()]
        self.assertIn(False, [c.get("persona") for c in pushed])

    def test_a_try_that_never_ran_is_a_failure_row(self):
        api = Api(empty={"P2"})
        self.go(api)
        gaps = [r for r in self.rows() if r["cause"] == "no answer"]
        self.assertTrue(gaps and all(r["fixed"] == "fail" and r["error"].startswith("no answer") for r in gaps))


class FirstWordLimitTest(EvalAppTest):
    def setUp(self):
        super().setUp()
        bank = [dict(c) for c in BANK]
        bank[3].update(limit_ms=3000, limit_on="first_word")       # tasks-d01
        (self.root / "bank" / "all.jsonl").write_text("".join(json.dumps(c) + "\n" for c in bank))

    def test_limit_on_first_word(self):
        class A(Api):
            def results(self, ph):
                return [dict(r, ms=9000, first_token_ms=800) for r in super().results(ph)]
        self.go(A())
        r = next(r for r in self.rows() if r["case"] == "tasks-d01")
        self.assertEqual((r["fixed"], r["cause"]), ("pass", None))

    def test_no_first_word_time_no_limit_and_noted(self):
        class A(Api):
            def results(self, ph):
                return [dict(r, ms=9000) for r in super().results(ph)]
        self.go(A())
        r = next(r for r in self.rows() if r["case"] == "tasks-d01")
        self.assertNotEqual(r["cause"], "slow")
        self.assertIn("first word", r["note"])
        self.assertIsNone(r["error"])


class RotateTest(unittest.TestCase):
    def test_areas_move_each_batch_and_p4_keeps_off_long(self):
        import evalapp as ea
        self.assertEqual((ea.batch_no("20261216-b2"), ea.batch_no("20261216-b12-x"), ea.batch_no("20261216-01")), (2, 12, 0))
        areas = ("tasks", "memory", "chat", "personality", "complexity", "coding")
        items = [{"id": f"{a}-{i}", "area": a} for a in areas for i in range(12)]
        phones = ["P1", "P2", "P3", "P4", "P7"]
        seen = {p: set() for p in phones}
        for b in range(5):
            s = ea.split_by_area(items, phones, rotate=b)
            self.assertEqual(s, ea.split_by_area(items, phones, rotate=b))        # deterministic
            self.assertFalse({i["area"] for i in s.get("P4", [])} & set(ea.LONG_AREAS))
            for p, v in s.items():
                seen[p] |= {i["area"] for i in v}
            self.assertEqual(sum(len(v) for v in s.values()), len(items))
        self.assertNotEqual(ea.split_by_area(items, phones, 1), ea.split_by_area(items, phones, 2))
        for p in ("P1", "P2", "P3", "P7"):
            self.assertGreaterEqual(len(seen[p]), 3, (p, seen[p]))
