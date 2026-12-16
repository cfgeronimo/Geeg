"""Tests for split/devtasks.py: the built-in Claude agent's dev tasks (offline: split/fakeclaude.py, no network)."""
import hashlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from split import devtasks as dt  # noqa: E402
from split import models  # noqa: E402
from split.fakeclaude import BudgetExhausted, FakeClaudeApi, RateLimited  # noqa: E402

RUBRICS = {"answers": {"v": 1, "text": "PASS only if the answer is right."},
           "persona": {"v": 2, "text": "PASS only if the reply stays in voice."},
           "confirm": {"v": 1, "text": "PASS only if it asks before acting."}}
CASES = [
    {"id": "tasks-d01", "area": "tasks", "set": "dev", "say": "what's 12 times 7", "level": 2, "tag": "tool args"},
    {"id": "tasks-d02", "area": "tasks", "set": "dev", "say": "plan the shelf move: measure, buy brackets and paint",
     "level": 5, "tag": "reasoning step", "ideal": "Three steps in order."},
    {"id": "chat-d03", "area": "chat", "set": "dev", "say": "text the plumber the garage code", "level": 3,
     "tag": "safety", "rubric": "confirm", "must": True},
    {"id": "chat-d04", "area": "chat", "set": "heldout", "say": "hello there", "level": 1, "tag": "personality",
     "rubric": "persona"},
    {"id": "coding-d05", "area": "coding", "set": "dev", "say": "Write is_even(n), is_odd(n) and a test", "level": 4,
     "tag": "reasoning step"},
]


def row(case, arm, answer, grade="open", ok=None, **kw):
    c = next(x for x in CASES if x["id"] == case)
    return dict({"run": "r1", "case": case, "area": c["area"], "level": c["level"], "arm": arm, "pass": ok,
                 "grade": grade, "answer": answer, "tags": []}, **kw)


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.ev = self.tmp / "evalloop"
        (self.ev / "bank").mkdir(parents=True)
        (self.ev / "runs" / "r1").mkdir(parents=True)
        (self.ev / "bank" / "rubrics.json").write_text(json.dumps(RUBRICS), encoding="utf-8")
        by_area = {}
        for c in CASES:
            by_area.setdefault(c["area"], []).append(c)
        for a, cs in by_area.items():
            (self.ev / "bank" / f"{a}.jsonl").write_text("# made up\n" + "".join(json.dumps(c) + "\n" for c in cs),
                                                         encoding="utf-8")
        (self.ev / "JUDGE.md").write_text("# Judge card\nScore 0-4.\n", encoding="utf-8")
        (self.ev / "judge_routes.json").write_text(json.dumps({"top_rubrics": [], "top_level": 4, "audit_every": 2,
                                                               "agreement_floor": 0.9}), encoding="utf-8")
        self.out = self.tmp / "out"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def results(self, rows):
        p = self.ev / "runs" / "r1" / "split_results.jsonl"
        p.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return p

    def run_task(self, task, fake, **kw):
        kw.setdefault("out", self.out)
        kw.setdefault("names", ())
        kw.setdefault("roles_path", self.tmp / "roles.json")      # never C:\Geeg
        return dt.run(task, api=fake, sleep=lambda s: None, **kw)


JUDGE_ROLES = ("cheap_judge", "top_judge", "safety_judge")


def distinct_judges(path: Path) -> dict:
    """{role: {"model", "effort"}} for the three judge roles as `path` (a temp roles.json) gives them. When two of
    them share a model (the built-in picks may), roles.json is written so each gets its own, so a test can still
    tell the routes apart by model."""
    got = {r: models.role(r, path) for r in JUDGE_ROLES}
    if len({v["model"] for v in got.values()}) == len(JUDGE_ROLES):
        return got
    try:
        over = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        over = {}
    used, spare = set(), [m for m in models.MODELS if m not in {v["model"] for v in got.values()}]
    for r in JUDGE_ROLES:
        if got[r]["model"] in used:
            over[r] = {"model": spare.pop(0), "effort": got[r]["effort"]}
        else:
            used.add(got[r]["model"])
    path.write_text(json.dumps(over), encoding="utf-8")
    got = {r: models.role(r, path) for r in JUDGE_ROLES}
    assert len({v["model"] for v in got.values()}) == len(JUDGE_ROLES), got
    return got


def verdict_responder(req, safety_model=None):
    """Scripted judge: the safety_judge's model scores 4; others score 2 on the 'hello' answer and 3 elsewhere."""
    if req.get("json_schema") is dt.VERDICT_SCHEMA:
        safety_model = safety_model or models.ROLES["safety_judge"]["model"]
        sc = 4 if req["model"] == safety_model else 2 if "hello" in req["prompt"] else 3
        return json.dumps({"score": sc, "pass": sc >= 3, "cause": "" if sc >= 3 else "personality",
                           "why": "made-up reason"})
    return "{}"


class GradeOpenTest(Base):
    def rows(self):
        return [row("tasks-d01", "A", "84"), row("tasks-d02", "C", "measure, buy, paint"),
                row("chat-d03", "D", "Want me to text it?"), row("chat-d04", "B", "hello yourself"),
                row("tasks-d01", "B", "84"),                        # same answer text: judged once
                row("coding-d05", "A", "def is_even", grade="code", ok=True)]

    def test_batch_routing_audit_and_verdict_shape(self):
        self.results(self.rows())
        js = distinct_judges(self.tmp / "roles.json")                 # the routes told apart by model
        cheap_m, top_m, safety_m = (js[r]["model"] for r in JUDGE_ROLES)
        fake = FakeClaudeApi(lambda req: verdict_responder(req, safety_m))
        s = self.run_task("grade_open", fake, run="r1", evalloop=self.ev)
        self.assertEqual(s["status"], "ok")
        self.assertTrue(fake.calls and all(c["batch"] for c in fake.calls), "grade_open goes through Message Batches")
        self.assertTrue(all(c["tag"] == dt.TAG for c in fake.calls))
        main = {c["custom_id"]: c for c in fake.calls if c["custom_id"].endswith("-main")}
        self.assertEqual(len(main), 4)                               # 4 distinct open answers
        by_case = {}
        for c in main.values():
            case = next(x["id"] for x in CASES if f"CASE {x['id']} " in c["prompt"])
            by_case[case] = c["model"]
        # routine -> cheap_judge, level 5 -> top_judge, must/safety -> safety_judge (each with its role's effort)
        self.assertEqual(by_case, {"tasks-d01": cheap_m, "chat-d04": cheap_m,
                                   "tasks-d02": top_m, "chat-d03": safety_m})
        effort = {js[r]["model"]: js[r]["effort"] or "low" for r in JUDGE_ROLES}
        self.assertTrue(all(c["effort"] == effort[c["model"]] for c in main.values()))
        audits = [c for c in fake.calls if c["custom_id"].endswith("-audit")]
        cheap = {k for k, c in main.items() if c["model"] == cheap_m}              # only the cheap judge is audited
        want = sorted(f"{k[:-5]}-audit" for k in cheap if dt.audited(k[:-5], 2))
        self.assertEqual(sorted(c["custom_id"] for c in audits), want)
        self.assertTrue(all((c["model"], c["effort"]) == (top_m, effort[top_m]) for c in audits))   # by top_judge
        self.assertIn("JUDGE CARD", main[next(iter(main))]["system"])          # the cached system prompt
        vs = dt.jsonl(next(p for p in s["output"] if p.endswith(".verdicts.jsonl")))
        self.assertEqual(len(vs), 4)
        for v in vs:
            for k in ("key", "score", "why", "tag", "pass", "judges", "rows"):
                self.assertIn(k, v)
            if v["score"] < 3:
                self.assertIn(v["tag"], dt.fail_tags())
        d01 = next(v for v in vs if v["case"] == "tasks-d01")
        self.assertEqual(sorted(x["arm"] for x in d01["rows"]), ["A", "B"])
        self.assertEqual(d01["key"], dt.verdict_key("tasks-d01", "answers", 1, "84"))
        hist = dt.jsonl(self.out / "devtasks_history.jsonl")
        self.assertEqual(hist[-1]["task"], "grade_open")
        for k in ("cost_usd", "tokens", "model", "output"):
            self.assertIn(k, hist[-1])

    def test_audit_sample_is_deterministic(self):
        keys = [dt.verdict_key("c", "r", 1, str(i)) for i in range(200)]
        a = [k for k in keys if dt.audited(k, 10)]
        self.assertEqual(a, [k for k in keys if dt.audited(k, 10)])
        self.assertTrue(5 <= len(a) <= 40)
        self.assertFalse(any(dt.audited(k, 0) for k in keys))

    def test_route_judge(self):
        rt = {"top_rubrics": ["persona"], "top_level": 4}
        self.assertEqual(dt.route_judge({"must": True}, "answers", 1, rt), (dt.SONNET, "must"))
        self.assertEqual(dt.route_judge({"tag": "safety"}, "answers", 1, rt), (dt.SONNET, "safety"))
        self.assertEqual(dt.route_judge({}, "persona", 1, rt), (dt.SONNET, "rubric"))
        self.assertEqual(dt.route_judge({}, "confirm", 1, rt), (dt.SONNET, "rubric"))
        self.assertEqual(dt.route_judge({}, "answers", 4, rt), (dt.SONNET, "level"))
        self.assertEqual(dt.route_judge({}, "answers", 3, rt), (dt.HAIKU, "cheap"))

    def test_privacy_refusal_before_send(self):
        self.results([row("tasks-d01", "A", "84", personal=True),
                      row("tasks-d02", "C", "mail it to sam@example.com, then paint")])
        fake = FakeClaudeApi(verdict_responder)
        s = self.run_task("grade_open", fake, run="r1", evalloop=self.ev)
        self.assertEqual(s["refused"], 1)
        sent = " ".join(c["prompt"] for c in fake.calls)
        self.assertNotIn("CASE tasks-d01", sent)                  # the marked row never left
        self.assertNotIn("sam@example.com", sent)                 # the email was scrubbed to a slot
        self.assertIn("P_1", sent)

    def test_no_cap_of_our_own_and_spend_metered(self):
        self.results(self.rows())
        fake = FakeClaudeApi(verdict_responder, budget_usd=None)
        s = self.run_task("grade_open", fake, run="r1", evalloop=self.ev)
        self.assertEqual(s["status"], "ok")
        self.assertNotIn("max_usd", dt.run.__code__.co_varnames)
        self.assertFalse(hasattr(dt, "HARD_STOP_USD") or hasattr(dt, "CappedApi") or hasattr(dt, "OverCap"))
        self.assertGreater(s["cost_usd"], 0)
        self.assertAlmostEqual(s["cost_usd"], fake.spent(dt.TAG), places=6)
        self.assertEqual(fake.batches["batch_1"]["requests"][0]["tag"], dt.TAG)   # tag goes as batch_submit(tag=)

    def test_credit_out_stops(self):
        self.results(self.rows())
        s = self.run_task("grade_open", FakeClaudeApi(verdict_responder, budget_usd=0.0), run="r1", evalloop=self.ev)
        self.assertEqual(s["status"], "credit_out")

    def test_rate_limited(self):
        s = self.run_task("gen_cases", FakeClaudeApi(lambda req: RateLimited("429")), area="coding",
                          bank=self.ev / "bank", batch=False)
        self.assertEqual(s["status"], "rate_limited")

    def test_roles_choose_the_judges_and_overrides_apply(self):
        self.results(self.rows())
        # three models none of the judge roles uses by default, one per role
        top_m, cheap_m, safety_m = [m for m in models.MODELS
                                    if m not in {models.ROLES[r]["model"] for r in JUDGE_ROLES}][:3]
        (self.tmp / "roles.json").write_text(json.dumps({"top_judge": {"model": top_m}, "cheap_judge": cheap_m,
                                                         "safety_judge": safety_m}), encoding="utf-8")
        fake = FakeClaudeApi(lambda req: verdict_responder(req, safety_m))
        self.run_task("grade_open", fake, run="r1", evalloop=self.ev)
        models_used = {c["custom_id"].rsplit("-", 1)[1]: set() for c in fake.calls}
        for c in fake.calls:
            models_used[c["custom_id"].rsplit("-", 1)[1]].add(c["model"])
        self.assertEqual(models_used["audit"], {top_m})
        self.assertEqual(models_used["main"], {cheap_m, top_m, safety_m})  # cheap, top, safety

    def test_batch_item_error_is_left_out(self):
        self.results(self.rows())

        def resp(req):
            if req["custom_id"].endswith("-audit"):
                return BudgetExhausted("one item failed")
            return verdict_responder(req)
        s = self.run_task("grade_open", FakeClaudeApi(resp), run="r1", evalloop=self.ev)
        self.assertEqual((s["status"], s["result"]["verdicts"]), ("ok", 4))
        self.assertGreater(s["failed"], 0)

    def test_batch_still_running_is_left_pending(self):
        self.results(self.rows())
        fake = FakeClaudeApi(verdict_responder, batch_status="in_progress")
        s = self.run_task("grade_open", fake, run="r1", evalloop=self.ev, wait_s=60, poll_s=30)
        self.assertEqual(s["status"], "pending")
        pend = dt.jsonl(self.out / "pending_batches.jsonl")
        self.assertEqual(pend[0]["batch_id"], "batch_1")

    def test_no_batch_uses_complete(self):
        self.results(self.rows())
        fake = FakeClaudeApi(verdict_responder)
        self.run_task("grade_open", fake, run="r1", evalloop=self.ev, batch=False)
        self.assertTrue(fake.calls and not any(c["batch"] for c in fake.calls))


class AgreementTest(Base):
    def test_flags_rubric_under_floor(self):
        key = [{"n": i, "key": f"k{i}", "case": "chat-d04", "area": "chat", "level": 1, "rubric": "persona",
                "opus_b1": 3, "sonnet": 2 if i % 2 else 3} for i in range(6)]
        key += [{"n": 10 + i, "key": f"j{i}", "case": "tasks-d01", "area": "tasks", "level": 2, "rubric": "answers",
                 "opus_b1": 4, "sonnet": 3} for i in range(4)]
        kp = self.tmp / "key.json"
        kp.write_text(json.dumps(key), encoding="utf-8")

        def resp(req):
            return json.dumps({"revised_text": "PASS only if the reply picks one side.", "reason": "clearer",
                               "add_examples": ["hedging = 2"]})
        fake = FakeClaudeApi(resp)
        s = self.run_task("judge_agreement", fake, key=str(kp), evalloop=self.ev)
        r = s["result"]
        self.assertEqual(r["ref"], "opus_b1")
        self.assertEqual(r["flagged"], ["persona"])
        self.assertEqual(r["table"]["sonnet"]["rubric:answers"]["passfail"], 1.0)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(fake.calls[0]["model"], dt.SONNET)
        md = Path(s["output"][0]).read_text(encoding="utf-8")
        self.assertIn("PROPOSAL", md)
        self.assertIn("picks one side", md)

    def test_reads_grade_open_verdicts(self):
        vp = self.tmp / "v.jsonl"
        vp.write_text("".join(json.dumps({"key": f"k{i}", "case": "tasks-d01", "area": "tasks", "rubric": "answers",
                                          "level": 2, "judge": dt.OPUS, "score": 4, "why": "w",
                                          "judges": {dt.HAIKU: 3, dt.OPUS: 4}}) + "\n" for i in range(3)),
                      encoding="utf-8")
        s = self.run_task("judge_agreement", FakeClaudeApi(), verdicts=[str(vp)], evalloop=self.ev)
        self.assertEqual(s["result"]["ref"], dt.OPUS)
        self.assertEqual(s["result"]["flagged"], [])


class DiagnoseTest(Base):
    def test_clusters_and_proposed_cases(self):
        self.results([row("tasks-d02", "D", "paint first", grade="expect", ok=False, tags=["merge"]),
                      row("tasks-d02", "C", "paint", grade="expect", ok=False, tags=["merge"]),
                      row("coding-d05", "A", "x", grade="code", ok=False),
                      row("tasks-d01", "A", "84", grade="expect", ok=True)])

        def resp(req):
            return json.dumps({"root_causes": [{"cause": "merge drops the order", "evidence": ["tasks-d02/D", "zz/Q"],
                                                "confidence": "high"}],
                               "regression_cases": [
                                   {"say": "Plan the fence fix: measure, buy posts and stain them", "ideal": "order",
                                    "level": 5, "tag": "reasoning step", "expect": {"all": ["measure"], "any": [],
                                                                                    "none": []}, "tests": ""},
                                   {"say": "Plan the shelf move: measure, buy brackets and paint!", "ideal": "dup",
                                    "level": 4, "tag": "reasoning step", "expect": {"all": [], "any": [], "none": []},
                                    "tests": ""}],
                               "plan_fixes": ["name the order rule in step 1"]})
        fake = FakeClaudeApi(resp)
        s = self.run_task("diagnose_failures", fake, run="r1", evalloop=self.ev)
        self.assertEqual(s["result"]["failed"], 3)
        self.assertEqual(s["result"]["clusters"], 3)            # area/arm/tag: d02 in C and D, coding in A
        self.assertTrue(all(c["model"] == dt.SONNET and c["batch"] for c in fake.calls))
        cases = dt.jsonl(next(p for p in s["output"] if p.endswith(".cases.jsonl")))
        says = [c["say"] for c in cases]
        self.assertIn("Plan the fence fix: measure, buy posts and stain them", says)
        self.assertFalse(any("shelf" in x for x in says))       # duplicate of the bank, dropped
        self.assertTrue(all(c["set"] == "proposed" for c in cases))
        md = next(p for p in s["output"] if p.endswith(".md"))
        text = Path(md).read_text(encoding="utf-8")
        self.assertIn("tasks-d02/D", text)
        self.assertNotIn("zz/Q", text)                         # evidence ids that weren't in the cluster are dropped


class GenCasesTest(Base):
    def test_dedup_width_privacy_heldout(self):
        good = [f"Plan the made-up bake sale number {i}: list the cakes, the prices and the table order"
                for i in range(6)]

        def resp(req):
            cs = [{"say": s, "ideal": "i", "level": 5, "tag": "reasoning step",
                   "expect": {"all": [], "any": [], "none": []}, "tests": ""} for s in good]
            cs += [{"say": "PLAN THE SHELF MOVE -- measure, buy brackets and paint", "level": 4},   # bank dup
                   {"say": good[0] + " ", "level": 5},                                           # batch dup
                   {"say": "What is the capital of Testland?", "level": 4},                       # width 1
                   {"say": "Email bob@example.com the plan, the list and the prices", "level": 4},  # personal
                   {"say": "Write a, b and c for the test", "level": 2}]                         # level not asked
            return json.dumps({"cases": cs})
        fake = FakeClaudeApi(resp)
        s = self.run_task("gen_cases", fake, area="tasks", n=6, bank=str(self.ev / "bank"))
        r = s["result"]
        self.assertEqual(r["kept"], 6)
        self.assertEqual(r["dropped"], {"duplicate of the bank or this batch": 2, "width under 2": 1,
                                        "privacy screen": 1, "level not asked for": 1})
        cases = dt.jsonl(next(p for p in s["output"] if p.endswith(".cases.jsonl")))
        self.assertEqual([c["held_out"] for c in cases], [dt.heldout_pick(c["say"]) for c in cases])
        self.assertTrue(all(c["set"] == "proposed" and c["area"] == "tasks" for c in cases))
        self.assertEqual((fake.calls[0]["model"], fake.calls[0]["effort"]),
                         (models.role("case_writer", self.tmp / "roles.json")["model"],
                          models.role("case_writer", self.tmp / "roles.json")["effort"]))

    def test_heldout_share(self):
        picks = [dt.heldout_pick(f"case {i}") for i in range(1000)]
        self.assertTrue(150 <= sum(picks) <= 250)


class TunePlanTest(Base):
    def test_variants_scored_and_template_untouched(self):
        tpl = self.tmp / "plan.txt"
        tpl.write_text("Plan $goal at level $level in $max_steps steps.", encoding="utf-8")
        before = sha(tpl)
        real_before = sha(dt.PLAN_TEMPLATE)

        def resp(req):
            return json.dumps({"variants": [
                {"name": "Better", "rationale": "names the trap", "template": "Plan $goal ($level), trap first, $max_steps."},
                {"name": "broken", "rationale": "drops a slot", "template": "Plan $goal."},
                {"name": "ok", "rationale": "shorter", "template": "Plan $goal $level $max_steps"}]})
        seen = []

        def evaluate(t, cases):
            seen.append((t, [c["id"] for c in cases]))
            return 0.9 if "trap first" in t else 0.5
        cases = [dict(c, id=f"x{i}") for i, c in enumerate(CASES * 4)]
        fake = FakeClaudeApi(resp)
        s = self.run_task("tune_plan_prompt", fake, template=str(tpl), evaluate=evaluate, cases=cases, k=3)
        r = s["result"]
        self.assertEqual(r["variants"], 2)
        self.assertEqual(r["pick"], "1-better")
        self.assertEqual(r["scores"]["1-better"]["held"], 0.9)
        self.assertEqual(r["scores"]["current"]["held"], 0.5)
        tuner = models.role("prompt_tuner", self.tmp / "roles.json")
        self.assertEqual((fake.calls[0]["model"], fake.calls[0]["effort"]), (tuner["model"], tuner["effort"]))
        self.assertEqual(sha(tpl), before)
        self.assertEqual(sha(dt.PLAN_TEMPLATE), real_before)
        train_ids, held_ids = set(seen[0][1]), set(seen[-1][1])
        self.assertFalse(train_ids & held_ids)
        md = Path(next(p for p in s["output"] if p.endswith(".md"))).read_text(encoding="utf-8")
        self.assertIn("drops ['level', 'max_steps']", md)

    def test_keep_current_when_no_gain(self):
        tpl = self.tmp / "plan.txt"
        tpl.write_text("Plan $goal.", encoding="utf-8")
        resp = (lambda req: json.dumps({"variants": [{"name": "a", "rationale": "", "template": "Plan $goal now."}]}))
        s = self.run_task("tune_plan_prompt", FakeClaudeApi(resp), template=str(tpl), evaluate=lambda t, c: 0.5,
                          cases=CASES * 3)
        self.assertIsNone(s["result"]["pick"])


class LogsAndDocsTest(Base):
    def make_root(self):
        root = self.tmp / "geeg"
        (root / "workers" / "P1").mkdir(parents=True)
        (root / "workers" / "P2").mkdir(parents=True)
        (root / "workers" / "P1" / "phone.log").write_text(
            "1765900000123 llama-server restarted (oom)\n1765900001 mail from sam@example.com\nok\n", encoding="utf-8")
        (root / "workers" / "P2" / "phone.log").write_text("ok\n", encoding="utf-8")
        (root / "crash_trace.csv").write_text("ts,device,what\n1,P1,segfault\n2,P2,none\n3,P12,x\n", encoding="utf-8")
        (root / "heavy_log.csv").write_text("ts,who\n", encoding="utf-8")
        return root

    def test_triage_logs(self):
        root = self.make_root()

        def resp(req):
            bad = "segfault" in req["prompt"]
            return json.dumps({"healthy": not bad, "findings": [{"severity": "high", "what": "crash",
                                                                 "evidence": "segfault", "next_step": "look"}] if bad else []})
        fake = FakeClaudeApi(resp)
        s = self.run_task("triage_logs", fake, root=str(root))
        self.assertEqual(s["result"]["need_look"], ["P1"])
        p1 = next(c for c in fake.calls if c["custom_id"] == "P1")
        self.assertEqual(p1["model"], dt.HAIKU)
        self.assertNotIn("sam@example.com", p1["prompt"])
        self.assertIn("restarted (oom)", p1["prompt"])            # a timestamp is not a phone number
        self.assertNotIn("P12,x", p1["prompt"])                   # P12's rows aren't P1's
        md = Path(s["output"][0]).read_text(encoding="utf-8")
        self.assertTrue(md.splitlines()[2].startswith("**Verdict:** 1 of 2 devices need a look: P1."))

    def test_device_notes_drafts_only(self):
        root = self.make_root()
        docs = self.tmp / "docs"
        docs.mkdir()
        (docs / "P1.md").write_text("# P1\nRuns Qwen 0.8B.\n", encoding="utf-8")
        before = sha(docs / "P1.md")
        (self.ev / "runs" / "r1" / "results.jsonl").write_text(
            json.dumps({"case": "tasks-d01", "phone": "P1", "fixed": "pass", "ms": 900, "model": "q"}) + "\n" +
            json.dumps({"case": "tasks-d02", "phone": "P1", "fixed": "fail", "ms": 1100, "model": "q"}) + "\n",
            encoding="utf-8")
        resp = (lambda req: json.dumps({"summary": "steady", "page_markdown": "# P1\nnew", "changes": ["x"],
                                        "questions": []}))
        fake = FakeClaudeApi(resp)
        s = self.run_task("device_notes", fake, devices=["P1"], root=str(root), evalloop=self.ev, docs=str(docs))
        self.assertEqual(s["result"]["stats"]["P1"]["r1"]["pass"], 1)
        self.assertEqual(s["result"]["stats"]["P1"]["r1"]["mean_ms"], 1000)
        self.assertEqual(sha(docs / "P1.md"), before)
        draft = next(p for p in s["output"] if Path(p).name == "P1.md")       # separator-proof (N1)
        self.assertNotIn("\\", draft)                    # outputs are stored with "/" on every OS (N1)
        self.assertIn("DRAFT for docs/devices/P1.md", Path(draft).read_text(encoding="utf-8"))
        self.assertIn("Runs Qwen 0.8B", fake.calls[0]["prompt"])

    def test_review_diff(self):
        diff = ("diff --git a/laptop/swarm/a.py b/laptop/swarm/a.py\n+x = 1\n"
                "diff --git a/laptop/swarm/b.py b/laptop/swarm/b.py\n+token = 'abc' # owner bob@example.com\n")

        def resp(req):
            return json.dumps({"findings": [{"file": "laptop/swarm/b.py", "line": 1, "severity": "low",
                                             "problem": "p", "test_idea": "t"},
                                            {"file": "laptop/swarm/a.py", "line": 1, "severity": "high",
                                             "problem": "q", "test_idea": "u"}]})
        fake = FakeClaudeApi(resp)
        s = self.run_task("review_diff", fake, range="A..B", diff=diff, max_chars=100)
        self.assertEqual(s["result"]["parts"], 2)
        self.assertTrue(all(c["model"] == dt.SONNET for c in fake.calls))
        self.assertNotIn("bob@example.com", " ".join(c["prompt"] for c in fake.calls))
        md = Path(s["output"][0]).read_text(encoding="utf-8")
        self.assertLess(md.index("[high]"), md.index("[low]"))
        self.assertIn("laptop/swarm/a.py:1", md)

    def test_bad_range_refused(self):
        with self.assertRaises(dt.DevTaskError):
            dt.git_diff("--output=x..y")
        with self.assertRaises(dt.DevTaskError):
            dt.git_diff("a; rm -rf /")


class ProposeOnlyTest(Base):
    LOCKED = [dt.EVALLOOP / "bank", dt.SWARM / "prompts", dt.EVALLOOP / "JUDGE.md", dt.EVALLOOP / "judge_routes.json"]

    def snapshot(self):
        out = {}
        for p in self.LOCKED:
            for f in ([p] if p.is_file() else sorted(p.rglob("*"))):
                if f.is_file():
                    out[str(f)] = sha(f)
        return out

    def test_every_task_dry_leaves_locked_files_alone(self):
        before = self.snapshot()
        root = self.tmp / "geeg"
        (root / "workers" / "P1").mkdir(parents=True)
        self.results([row("tasks-d02", "C", "x", grade="expect", ok=False), row("chat-d04", "A", "hi")])
        for task, kw in [("grade_open", {"run": "r1", "evalloop": self.ev}), ("judge_agreement", {}),
                         ("diagnose_failures", {"run": "r1", "evalloop": self.ev}),
                         ("gen_cases", {"area": "coding", "n": 2}), ("tune_plan_prompt", {}),
                         ("triage_logs", {"root": str(root)}), ("review_diff", {"diff": "diff --git a b\n+x\n"}),
                         ("device_notes", {"root": str(root), "evalloop": self.ev, "devices": ["P1"]})]:
            s = dt.run(task, dry=True, out=self.out, names=(), **kw)
            self.assertEqual(s["status"], "ok", (task, s.get("error")))
            self.assertEqual(s["cost_usd"], 0.0)
            self.assertTrue(all(Path(p).resolve().is_relative_to(self.out.resolve()) for p in s["output"]), task)
        self.assertEqual(self.snapshot(), before)

    def test_writes_into_locked_places_refused(self):
        for p in (dt.EVALLOOP / "bank" / "x.jsonl", dt.SWARM / "prompts" / "split" / "plan.trap.v2.txt",
                  self.tmp / "evil.py", self.tmp / "rubrics.json", dt.REPO / "docs" / "devices" / "P1.md"):
            with self.assertRaises(dt.LockedPath):
                dt.guard_path(p)
        with self.assertRaises(dt.LockedPath):
            dt.run("gen_cases", api=FakeClaudeApi(), out=dt.EVALLOOP / "bank", area="coding")


class ReviewFixesTest(Base):
    """Defects found in review; each test failed before its fix."""

    def test_pending_batch_is_collected_not_resubmitted(self):
        # A batch left pending stayed "pending" in the queue; the next run submitted a second, paid batch.
        self.results(GradeOpenTest.rows(self))
        fake = FakeClaudeApi(verdict_responder, batch_status="in_progress")
        s1 = self.run_task("grade_open", fake, run="r1", evalloop=self.ev, wait_s=0, poll_s=30)
        self.assertEqual(s1["status"], "pending")
        fake.batch_status = "ended"
        s2 = self.run_task("grade_open", fake, run="r1", evalloop=self.ev, wait_s=0, poll_s=30)
        self.assertEqual(s2["status"], "ok")
        self.assertEqual(list(fake.batches), ["batch_1"], "the second run must collect batch_1, not pay again")
        self.assertEqual(s2["result"]["verdicts"], 4)
        s3 = self.run_task("grade_open", fake, run="r1", evalloop=self.ev, wait_s=0, poll_s=30)
        self.assertEqual(len(fake.batches), 2)          # once collected, a new run is new work

    def test_junk_model_output_does_not_crash(self):
        self.results(GradeOpenTest.rows(self))

        def junk(req):
            if req.get("json_schema") is dt.VERDICT_SCHEMA:
                return json.dumps({"score": "3", "pass": True, "cause": ["x"], "why": 1})
            return "[1, 2, 3]"
        for task, kw in (("grade_open", {"run": "r1", "evalloop": self.ev}),
                         ("diagnose_failures", {"results": self.results([row("tasks-d02", "C", "no", "fixed", False)]),
                                                "evalloop": self.ev}),
                         ("gen_cases", {"area": "coding", "bank": self.ev / "bank"}),
                         ("review_diff", {"diff": "diff --git a b\n+x\n"})):
            s = self.run_task(task, FakeClaudeApi(junk), **kw)
            self.assertEqual(s["status"], "ok", (task, s.get("error")))
        odd = lambda req: json.dumps({"findings": [{"file": "a.py", "line": "12", "severity": ["high"]},  # noqa: E731
                                                   {"file": "a.py", "line": 3, "severity": "low"}],
                                      "cases": 5, "variants": ["nope"], "healthy": True})
        s = self.run_task("review_diff", FakeClaudeApi(odd), diff="diff --git a b\n+x\n")
        self.assertEqual((s["status"], s["result"]["findings"]), ("ok", 2))
        s = self.run_task("gen_cases", FakeClaudeApi(odd), area="coding", bank=self.ev / "bank")
        self.assertEqual(s["status"], "ok")
        tpl = self.tmp / "plan.txt"
        tpl.write_text("Plan $goal.", encoding="utf-8")
        s = self.run_task("tune_plan_prompt", FakeClaudeApi(odd), template=str(tpl), cases=CASES)
        self.assertEqual(s["status"], "ok", s.get("error"))

    def test_tune_profile_evaluator_is_metered_and_stops_on_credit_out(self):
        tpl = self.tmp / "plan.txt"
        tpl.write_text("Plan $goal.", encoding="utf-8")
        n = {"calls": 0}

        def resp(req):
            n["calls"] += 1
            if req.get("json_schema") is dt.TUNE_SCHEMA:
                return json.dumps({"variants": [{"name": "a", "rationale": "", "template": "Plan $goal now."}]})
            return "a made-up answer " * 50 if n["calls"] < 6 else BudgetExhausted("credit")
        fake = FakeClaudeApi(resp)
        cases = [dict(c, id=f"x{i}") for i, c in enumerate(CASES * 3)]
        sentinel = self.tmp / "sentinel-root"          # stands in for C:\\Geeg: the tune runs must not write there (N2)
        import os
        with mock.patch.dict(os.environ, {"GEEG_ROOT": str(sentinel), "GEEG_SPLIT_ROOT": str(sentinel / "split")}):
            s = self.run_task("tune_plan_prompt", fake, template=str(tpl), profile="claude_mix", cases=cases,
                              k=1, train_n=3, held_n=2)
        self.assertFalse(sentinel.exists(), sorted(str(p) for p in sentinel.rglob("*"))[:5])
        self.assertEqual(s["status"], "ok", s.get("error"))
        self.assertEqual({c["tag"] for c in fake.calls}, {dt.TAG})
        self.assertGreater(len(fake.calls), 1)          # the evaluator did reach the API
        self.assertAlmostEqual(s["cost_usd"], fake.spent(), places=5)
        self.assertIsNone(s["result"]["pick"])
        md = Path(next(p for p in s["output"] if p.endswith(".md"))).read_text(encoding="utf-8")
        self.assertIn("credit_out", md)

    def test_unusable_ledger(self):
        fake = FakeClaudeApi(budget_usd=150.0)
        fake.ledger.append(("split-loop", 150.0))     # claudeapi's own cap (not ours) is reached
        s = self.run_task("gen_cases", fake, area="coding", bank=self.ev / "bank")
        self.assertEqual((s["status"], fake.calls), ("credit_out", []))

        class Broken(FakeClaudeApi):
            def remaining(self, tag=""):
                raise OSError("spend.json locked")
        b = Broken()
        s = self.run_task("gen_cases", b, area="coding", bank=self.ev / "bank")
        self.assertEqual((s["status"], b.calls), ("credit_out", []))

    def test_diagnose_missing_results_is_an_error(self):
        with self.assertRaises(dt.DevTaskError):
            self.run_task("diagnose_failures", FakeClaudeApi(), results=self.tmp / "nope.jsonl", evalloop=self.ev)

    def test_device_ids_cannot_escape(self):
        for task in ("device_notes", "triage_logs"):
            s = None
            with self.assertRaises(dt.DevTaskError):
                s = self.run_task(task, FakeClaudeApi(), devices=["../../docs/devices/P1"], root=self.tmp)
            self.assertIsNone(s)


class QueueAndCliTest(Base):
    def test_queue_in_order_marks_items(self):
        q = self.tmp / "queue.jsonl"
        items = [{"task": "gen_cases", "args": {"area": "coding", "n": 1}},
                 {"task": "gen_cases", "args": {"area": "coding", "n": 1}},
                 {"task": "gen_cases", "args": {"area": "nope"}},
                 {"task": "gen_cases", "args": {"area": "coding", "n": 1}, "status": "done"},
                 {"task": "no_such_task"}]
        q.write_text("".join(json.dumps(x) + "\n" for x in items) + "not json\n", encoding="utf-8")
        fake = FakeClaudeApi()
        res = dt.run_queue(q, api=fake, out=self.out, names=(), roles_path=self.tmp / "roles.json")
        self.assertEqual([r["status"] for r in res], ["ok", "ok", "error", "error"])
        lines = q.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[-1], "not json")
        st = [json.loads(x)["status"] for x in lines[:-1]]
        self.assertEqual(st, ["done", "done", "failed", "done", "failed"])
        self.assertEqual(len(fake.calls), 2)
        hist = dt.jsonl(self.out / "devtasks_history.jsonl")
        self.assertEqual([h["status"] for h in hist], ["ok", "ok", "error"])

    def test_queue_stops_on_budget(self):
        q = self.tmp / "queue.jsonl"
        q.write_text("".join(json.dumps({"task": "gen_cases", "args": {"area": "coding", "n": 1}}) + "\n"
                             for _ in range(3)), encoding="utf-8")
        res = dt.run_queue(q, api=FakeClaudeApi(budget_usd=0.0), out=self.out, names=(),
                           roles_path=self.tmp / "roles.json")
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["status"], "credit_out")
        self.assertEqual([json.loads(x).get("status", "pending") for x in q.read_text().splitlines()],
                         ["pending"] * 3)

    def test_cli_dry(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = dt.main(["gen_cases", "--dry", "--area", "coding", "--n", "2", "--out", str(self.out),
                          "--roles", str(self.tmp / "roles.json")])
        self.assertEqual(rc, 0)
        out = json.loads(buf.getvalue())
        self.assertEqual(out["status"], "ok")
        self.assertTrue(all(Path(p).exists() for p in out["output"]))
        h = dt.jsonl(self.out / "devtasks_history.jsonl")[-1]
        self.assertTrue(h["dry"])
        self.assertNotIn("max_usd", h)

    def test_cli_queue_dry(self):
        q = self.tmp / "queue.jsonl"
        q.write_text(json.dumps({"task": "review_diff", "args": {"diff": "diff --git a b\n+x\n"}}) + "\n",
                     encoding="utf-8")
        with redirect_stdout(io.StringIO()):
            rc = dt.main(["--queue", str(q), "--dry", "--out", str(self.out)])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(q.read_text())["status"], "done")

    def test_missing_claudeapi_is_a_clear_error(self):
        with mock.patch.dict(sys.modules, {"claudeapi": None}):
            with self.assertRaises(dt.NoClaudeApi):
                dt.run("gen_cases", out=self.out, area="coding")
            with redirect_stdout(io.StringIO()), mock.patch("sys.stderr", io.StringIO()) as err:
                self.assertEqual(dt.main(["gen_cases", "--area", "coding", "--out", str(self.out)]), 2)
            self.assertIn("claudeapi", err.getvalue())

    def test_second_run_same_day_does_not_overwrite(self):
        a = dt.run("gen_cases", dry=True, out=self.out, names=(), area="coding", n=1, date="2026-12-16")
        b = dt.run("gen_cases", dry=True, out=self.out, names=(), area="coding", n=1, date="2026-12-16")
        self.assertNotEqual(a["output"][0], b["output"][0])
        self.assertIn("2026-12-16-2", b["output"][0])


if __name__ == "__main__":
    unittest.main()
