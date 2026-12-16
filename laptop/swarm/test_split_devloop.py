"""Tests for split/devloop.py: the always-on testing loop on the Claude API dev credit (all offline: the fake
claudeapi from split/fakeclaude.py, scripted task runners, temp folders)."""
import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from split import adapters as ad
from split import devloop as dl
from split import models
from split.fakeclaude import BudgetExhausted, FakeClaudeApi, RateLimited

DAY = 86400.0
NOW = time.mktime((2026, 12, 16, 12, 0, 0, 0, 0, -1))


def cases():
    return [{"id": "t1", "area": "tasks", "level": 4, "say": "Plan the pretend beach day", "expect": {"any": ["ok"]}},
            {"id": "t2", "area": "tasks", "level": 5, "say": "Order the made-up chores", "expect": {"any": ["ok"]}},
            {"id": "c1", "area": "coding", "level": 4, "say": "Write f", "expect": {"any": ["ok"]}},
            {"id": "r1", "area": "chat", "level": 2, "say": "hi", "expect": {"any": ["hi"]}}]


def entry(combo, *, slice_="area:tasks", label=None, n=4, passes=2, cost=0.0, day="2026-12-16", t_end=0.0,
          n_cases=2, dry=False, arms=None, area="tasks"):
    arms = arms or {"A": (n, passes)}
    return {"combo": combo, "label": label or combo.split("|")[0], "profile": (label or combo).split("|")[0].split("+")[0],
            "slice": slice_, "n_cases": n_cases, "cost_usd": cost, "day": day, "t_end": t_end, "dry": dry,
            "started": day + "T10:00:00",
            "arms_pass": {a: {"n": x, "passes": y, "rate": round(100.0 * y / x, 1) if x else None,
                              "by_area": {area: {"n": x, "passes": y}}, "by_level": {"4": {"n": x, "passes": y}}}
                          for a, (x, y) in arms.items()},
            "arm_cost_usd": {a: cost / len(arms) for a in arms}}


def report(answer="ok"):
    return {"answer": answer, "tags": [], "seconds": 0.1, "simulated": True, "tokens": {}}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"GEEG_ROOT": str(self.dir)})
        self.env.start()
        os.environ.pop("GEEG_PAID_DEV", None)
        self.config = dl.read_config()
        self.now = NOW

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def loop(self, api=None, *, matrix=None, cfg=None, task_runner=None, ads_for=None, cs=None):
        cs = cs or cases()
        matrix = matrix or dl.build_matrix(cs, config=self.config, regression_ids=["r1"])
        logs = []
        d = dl.DevLoop(runs_dir=self.dir / "loop", cases=cs, matrix=matrix, config=self.config, api=api,
                       cfg={"sleep_s": 0, **(cfg or {})}, regression_ids=["r1"], geeg_root=self.dir,
                       clock=lambda: self.now, sleep=lambda s: None, log=logs.append,
                       task_runner=task_runner or (lambda text, ads, **kw: report()),
                       ads_for=ads_for or (lambda c, meter: {}))
        d.logs = logs
        return d


class MatrixTest(Base):
    def test_default_matrix(self):
        m = dl.build_matrix(cases(), config=self.config, regression_ids=["r1", "nope"])
        slices = sorted({c["slice"] for c in m})
        self.assertEqual(slices, ["area:coding", "area:tasks", "regression"])     # chat is level 2: only regression
        labels = {c["label"] for c in m}
        subjects = {models.subject_profile(x) for x in models.SUBJECTS}
        self.assertEqual(len(subjects), 8)
        self.assertEqual(labels, {"claude_haiku_all", "claude_mix", "groq_then_claude", "local_live_api_plan",
                                  "groq_then_claude+groq-only"} | subjects)
        self.assertEqual({c["label"] for c in dl.build_matrix(cases(), name="subjects", config=self.config)},
                         subjects)
        self.assertTrue(all(c["arms"] == "ABCD" for c in m if not c["groq_only"]))
        self.assertTrue(all(c["arms"] == "ABD" for c in m if c["groq_only"]))     # no Opus without the API
        self.assertTrue(all(c["needs_devices"] == (c["profile"] == "local_live_api_plan") for c in m))
        self.assertEqual({c["label"] for c in dl.build_matrix(cases(), name="groq", config=self.config)},
                         {"groq_then_claude+groq-only"})

    def test_failure_ids_and_slices(self):
        f = self.dir / "failures.jsonl"
        f.write_text(json.dumps({"cases": ["a1", "b2"], "regression": "a1, c3"}) + "\nnot json\n")
        self.assertEqual(dl.failure_ids(f), ["a1", "b2", "c3"])
        self.assertEqual(dl.failure_ids(self.dir / "missing.jsonl"), [])
        self.assertEqual([c["id"] for c in dl.slice_cases(cases(), "regression", ["r1"])], ["r1"])
        self.assertEqual([c["id"] for c in dl.slice_cases(cases(), "area:tasks")], ["t1", "t2"])

    def test_case_rotation(self):
        pool = [{"id": str(i)} for i in range(5)]
        self.assertEqual([c["id"] for c in dl.pick_cases(pool, 0, 2)], ["0", "1"])
        self.assertEqual([c["id"] for c in dl.pick_cases(pool, 1, 2)], ["2", "3"])
        self.assertEqual([c["id"] for c in dl.pick_cases(pool, 2, 2)], ["4", "0"])


class PickTest(Base):
    def setUp(self):
        super().setUp()
        self.m = [dl.combo("claude_mix", "ABCD", "area:tasks"), dl.combo("claude_mix", "ABCD", "area:coding"),
                  dl.combo("claude_haiku_all", "ABCD", "area:tasks")]

    def test_never_run_first_and_deterministic(self):
        self.assertEqual(dl.pick_next(self.m, [], now=NOW)["key"], self.m[0]["key"])
        h = [entry(self.m[0]["key"], t_end=NOW - 60)]
        a = dl.pick_next(self.m, h, now=NOW)
        self.assertEqual(a["key"], self.m[1]["key"])
        self.assertEqual([dl.pick_next(self.m, h, now=NOW)["key"] for _ in range(5)], [a["key"]] * 5)

    def test_weighted_toward_low_pass_rate(self):
        h = [entry(self.m[0]["key"], t_end=NOW - 3600, passes=4, n=4),                # tasks pass well
             entry(self.m[1]["key"], slice_="area:coding", t_end=NOW - 3600, passes=0, n=4, area="coding"),
             entry(self.m[2]["key"], t_end=NOW - 3600, passes=4, n=4)]
        self.assertEqual(dl.pick_next(self.m, h, now=NOW)["key"], self.m[1]["key"])

    def test_weighted_toward_disagreement(self):
        m = [dl.combo("claude_mix", "ABCD", "area:coding"), dl.combo("claude_mix", "ABCD", "area:tasks")]
        h = [entry(m[0]["key"], slice_="area:coding", t_end=NOW - 3600, passes=2, n=4, area="coding"),
             entry("claude_haiku_all|ABCD|area:coding", slice_="area:coding", t_end=NOW - 3600, passes=2, n=4,
                   area="coding"),
             entry(m[1]["key"], t_end=NOW - 3600, passes=4, n=4),
             entry("claude_haiku_all|ABCD|area:tasks", label="claude_haiku_all", t_end=NOW - 3600, passes=0, n=4)]
        # both slices pass 50% overall; tasks mixes disagree (100% vs 0%), coding mixes agree
        self.assertEqual(dl.pick_next(m, h, now=NOW)["key"], m[1]["key"])

    def test_afford_skips(self):
        self.assertEqual(dl.pick_next(self.m, [], now=NOW, afford=lambda c: c["slice"] == "area:coding")["key"],
                         self.m[1]["key"])
        self.assertIsNone(dl.pick_next(self.m, [], now=NOW, afford=lambda c: False))


class MoneyTest(Base):
    def test_prices(self):
        self.assertAlmostEqual(dl.call_usd("claude-haiku-5-5", 1_000_000, 0), 0.10)
        self.assertAlmostEqual(dl.call_usd("claude-opus-5-5", 0, 1_000_000, batch=True), 10.0)
        self.assertEqual(dl.call_usd(None, 999, 999), 0.0)
        p = self.config["profiles"]
        self.assertGreater(dl.arm_case_usd(p["claude_mix"], "C"), dl.arm_case_usd(p["claude_mix"], "A"))
        rm = dl.role_models(p["groq_then_claude"])
        self.assertEqual(rm["worker"], ("claude-haiku-5-5", 0.5))
        self.assertEqual(rm["helm"], ("claude-opus-5-5", 1.0))
        self.assertEqual(dl.role_models(p["groq_haiku"])["worker"], (None, 0.0))      # Claude on the plan: not API
        self.assertFalse(dl.uses_api(p["groq_haiku"]))

    def test_no_caps_of_our_own(self):
        api = FakeClaudeApi(budget_usd=None)
        pz = dl.Pacer(dict(dl.DEFAULTS), api)
        h = [entry("x|A|s", cost=500.0, day="2026-12-16")]        # big spend today: no cap of ours refuses it
        self.assertTrue(pz.can_start(1000.0, h, NOW)[0])
        self.assertNotIn("hard_stop_usd", dl.DEFAULTS)
        self.assertNotIn("day_cap_usd", dl.DEFAULTS)
        self.assertFalse(hasattr(dl, "AllowanceUsed"))
        self.assertTrue(pz.can_start(0.0, [], NOW)[0])           # free runs always may go
        self.assertFalse(dl.Pacer(dl.DEFAULTS, None).can_start(0.1, [], NOW)[0])   # no claudeapi module

    def test_api_unusable_refuses_paid_runs(self):
        api = FakeClaudeApi(budget_usd=5.0)
        api.ledger.append(("dev-tasks", 5.0))                  # claudeapi's own ledger cap: nothing left
        ok, why = dl.Pacer(dict(dl.DEFAULTS), api).can_start(0.1, [], NOW)
        self.assertFalse(ok)
        self.assertIn("nothing is left", why)

    def test_credit_out_and_rate_limit_hold_paid_runs(self):
        pz = dl.Pacer(dict(dl.DEFAULTS), FakeClaudeApi())
        co = dict(entry("x|A|s", day="2026-12-16"), stopped="credit_out")
        self.assertIn("credit_out", pz.can_start(0.1, [co], NOW)[1])
        self.assertTrue(pz.can_start(0.1, [co], NOW + DAY)[0])  # tried again the next day
        rl = dict(entry("x|A|s", t_end=NOW - 60), stopped="rate_limited")
        self.assertIn("rate_limited", pz.can_start(0.1, [rl], NOW)[1])
        self.assertTrue(pz.can_start(0.1, [rl], NOW + 3600)[0])

    def test_spend_is_metered(self):
        pz = dl.Pacer(dict(dl.DEFAULTS), FakeClaudeApi())
        h = [entry("x|A|s", cost=5.0, day="2026-12-15")]
        self.assertEqual(pz.today_spent(h, NOW), 0.0)
        self.assertEqual(pz.today_spent(h, NOW - DAY), 5.0)

    def test_ewma_correction(self):
        c = dl.combo("claude_mix", "AB", "area:tasks")
        cfg = dict(dl.DEFAULTS)
        seed = dl.per_case_usd(c, [], self.config, cfg)
        self.assertGreater(seed, 0)
        h = [entry(c["key"], cost=1.0, n_cases=2)]
        self.assertAlmostEqual(dl.per_case_usd(c, h, self.config, cfg), 0.3 * 0.5 + 0.7 * seed)
        h2 = h + [entry(c["key"], cost=1.0, n_cases=2)]
        self.assertAlmostEqual(dl.per_case_usd(c, h2, self.config, cfg), 0.3 * 0.5 + 0.7 * (0.3 * 0.5 + 0.7 * seed))
        dry = [entry(c["key"], cost=9.0, n_cases=1, dry=True)]
        self.assertAlmostEqual(dl.per_case_usd(c, dry, self.config, cfg), seed)       # fake money never corrects
        self.assertEqual(dl.per_case_usd(dl.combo("groq_then_claude", "ABD", "s", groq_only=True), [], self.config,
                                         cfg), 0.0)

    def test_meter_counts_and_flags(self):
        api = FakeClaudeApi(lambda req: "x" * 4000)
        m = dl.Meter(api)
        m.complete("hi", model="claude-opus-5-5", max_tokens=10)
        m.complete("again", model="claude-opus-5-5", max_tokens=10)
        self.assertGreater(m.used, 0)
        self.assertEqual((m.calls, m.exhausted), (2, None))
        self.assertEqual(api.calls[0]["tag"], "split-loop")
        m2 = dl.Meter(FakeClaudeApi(lambda req: RateLimited("429")))
        with self.assertRaises(RateLimited):
            m2.complete("x", model="claude-haiku-5-5")
        self.assertEqual(m2.exhausted, "rate_limited")
        m3 = dl.Meter(FakeClaudeApi(lambda req: BudgetExhausted("credit")))
        with self.assertRaises(BudgetExhausted):
            m3.complete("x", model="claude-haiku-5-5")
        self.assertEqual(m3.exhausted, "credit_out")

    def test_unreadable_ledger_refuses_paid_runs(self):
        class Broken(FakeClaudeApi):
            def spent(self, tag=None):
                raise OSError("spend.json locked")
        pz = dl.Pacer(dict(dl.DEFAULTS), Broken())
        ok, why = pz.can_start(0.1, [], NOW)
        self.assertFalse(ok)
        self.assertIn("ledger", why)
        self.assertTrue(pz.can_start(0.0, [], NOW)[0])  # free (Groq-only) runs still go


class LoopTest(Base):
    def test_runs_and_writes_history(self):
        api = FakeClaudeApi(lambda req: "a long enough made-up answer " * 40)
        seen = []

        def ads_for(c, meter):
            return {"L1": ad.ClaudeApi("L1", "claude-haiku-5-5", api=meter, dev_ok=True, size_b=9)}

        def runner(text, ads, **kw):
            seen.append(kw["arm"])
            ads["L1"].complete(text)
            return report()

        d = self.loop(api, task_runner=runner, ads_for=ads_for)
        res = d.once()
        self.assertEqual(res["status"], "ran")
        e = res["entry"]
        self.assertEqual(seen, ["A", "B", "C", "D"] * e["n_cases"])
        h = dl.read_history(self.dir / "loop")
        self.assertEqual(len(h), 1)
        self.assertEqual(h[0]["arms_pass"]["A"]["passes"], e["n_cases"])
        self.assertAlmostEqual(h[0]["cost_usd"], api.spent("split-loop"), places=6)
        self.assertGreater(h[0]["cost_usd"], 0)
        rows = (self.dir / "loop" / e["run"] / "split_results.jsonl").read_text().splitlines()
        self.assertEqual(json.loads(rows[0])["profile"], e["label"])
        self.assertTrue((self.dir / "loop" / e["run"] / "split_summary.json").exists())

    def test_credit_out_mid_run_stops_paid_part_and_free_runs_go_on(self):
        n = {"calls": 0}

        def responder(req):
            n["calls"] += 1
            return "ok" if n["calls"] <= 4 else BudgetExhausted("ledger cap")

        api = FakeClaudeApi(responder)

        def ads_for(c, meter):
            return {"L1": ad.ClaudeApi("L1", "claude-haiku-5-5", api=meter, dev_ok=True)}

        def runner(text, ads, **kw):
            try:
                ads["L1"].complete(text)
            except ad.Exhausted:
                return report("")          # run_task answers empty when the model is out
            return report()

        groq = dl.combo("groq_then_claude", "ABD", "area:tasks", groq_only=True)
        d = self.loop(api, task_runner=runner, ads_for=ads_for, cfg={"cases_per_run": 2},
                      matrix=[dl.combo("claude_mix", "ABCD", "area:tasks"), groq])
        res = d.once()
        self.assertEqual(res["status"], "credit_out")     # reported, not raised
        h = dl.read_history(self.dir / "loop")
        self.assertEqual(h[0]["stopped"], "credit_out")
        self.assertEqual(h[0]["rows"], 4)                 # case 1's four arms kept; the case that hit it not
        self.assertEqual(h[0]["n_cases"], 1)
        res2 = d.loop(max_steps=3)                        # the loop goes on: free runs only today
        self.assertEqual(res2["status"], "ran")
        later = dl.read_history(self.dir / "loop")[1:]
        self.assertTrue(later and all(e["groq_only"] for e in later))
        self.now += DAY
        self.assertFalse(d.once()["entry"]["groq_only"])  # paid runs are tried again the next day

    def test_stop_and_pause_files(self):
        d = self.loop(FakeClaudeApi())
        (self.dir / "split").mkdir()
        (self.dir / "split" / "loop.pause").write_text("")
        self.assertEqual(d.once()["status"], "paused")
        (self.dir / "split" / "loop.stop").write_text("")
        self.assertEqual(d.loop(max_steps=3)["status"], "stopped")
        self.assertEqual(dl.read_history(self.dir / "loop"), [])

    def test_heavy_lock(self):
        d = self.loop(FakeClaudeApi())
        lock = self.dir / "heavy.lock"
        lock.write_text(json.dumps({"who": "farm", "what": "batch 3 suite", "at": int(NOW - 60)}))
        self.assertIn("heavy.lock", d.blocked())
        lock.write_text(json.dumps({"who": "farm", "what": "laptop bake P7", "at": int(NOW - 60)}))
        self.assertIsNotNone(d.blocked())
        lock.write_text(json.dumps({"who": "farm", "what": "worker install", "at": int(NOW - 60)}))
        self.assertIsNone(d.blocked())                    # no GPU used here: other heavy jobs don't hold the loop
        lock.write_text(json.dumps({"who": "farm", "what": "batch 3", "at": int(NOW - 3 * 3600)}))
        self.assertIsNone(d.blocked())                    # left behind
        lock.write_text(json.dumps({"who": "devloop", "what": "batch", "at": int(NOW)}))
        self.assertIsNone(d.blocked())

    def test_day_limit(self):
        d = self.loop(FakeClaudeApi(), cfg={"max_runs_day": 1})
        self.assertEqual(d.once()["status"], "ran")
        self.assertEqual(d.once()["status"], "day_limit")
        self.now += DAY
        self.assertEqual(d.once()["status"], "ran")

    def test_groq_only_when_the_ledger_is_spent(self):
        api = FakeClaudeApi(budget_usd=150.0)
        api.ledger.append(("dev-tasks", 150.0))           # claudeapi's own cap is reached (not ours)
        d = self.loop(api)
        res = d.once()
        self.assertEqual(res["status"], "ran")
        self.assertTrue(res["entry"]["groq_only"])
        self.assertEqual((res["entry"]["arms"], res["entry"]["cost_usd"]), ("ABD", 0.0))
        d2 = self.loop(api, matrix=dl.build_matrix(cases(), name="api", config=self.config))
        self.assertEqual(d2.once()["status"], "nothing")

    def test_without_claudeapi_only_free_runs(self):
        d = self.loop(None)
        self.assertTrue(d.once()["entry"]["groq_only"])

    def test_devices_profile_needs_flag(self):
        d = self.loop(FakeClaudeApi())
        c = dl.combo("local_live_api_plan", "ABCD", "area:tasks", needs_devices=True)
        self.assertFalse(d.available(c))
        d.cfg["with_devices"] = True
        self.assertTrue(d.available(c))

    def test_l1_standin_while_l1_off(self):
        (self.dir / "l1.off").write_text("")
        api = FakeClaudeApi(lambda req: "4")
        ads = dl.l1_standin(ad.load(profile="local_live_api_plan", api=api), dl.Meter(api))
        self.assertIsInstance(ads["L1"], ad.ClaudeApi)
        self.assertEqual((ads["L1"].model, ads["L1"].size_b, ads["L1"].simulated), ("claude-haiku-5-5", 9, True))
        self.assertTrue((self.dir / "l1.off").exists())           # never deleted
        (self.dir / "l1.off").unlink()
        ads = dl.l1_standin(ad.load(profile="local_live_api_plan", api=api), dl.Meter(api))
        self.assertIsInstance(ads["L1"], ad.LaptopGate)          # the laptop app's gate, never :8091

    def test_rate_limited_backs_off_and_goes_on(self):
        api = FakeClaudeApi(lambda req: RateLimited("429"))

        def ads_for(c, meter):
            return {"L1": ad.ClaudeApi("L1", "claude-haiku-5-5", api=meter, dev_ok=True)}

        def runner(text, ads, **kw):
            try:
                ads["L1"].complete(text)
            except ad.Exhausted:
                return report("")
            return report()

        d = self.loop(api, task_runner=runner, ads_for=ads_for,
                      matrix=[dl.combo("claude_mix", "ABCD", "area:tasks")])
        self.assertEqual(d.once()["status"], "rate_limited")
        self.assertEqual(d.once()["status"], "nothing")            # backing off
        self.now += 3600
        self.assertEqual(d.once()["status"], "rate_limited")       # tried again later

    def test_groq_only_strips_api_members(self):
        ads = ad.load(profile="groq_then_claude", api=FakeClaudeApi())
        free = dl.groq_only(ads)
        self.assertNotIn("helm", free)
        for k in ("V1", "L1", "X1"):
            self.assertEqual([m.cost for m in free[k].members], ["free_cloud"])


class ReportTest(unittest.TestCase):
    def test_empty(self):
        lines = dl.report_lines([], "2026-12-16", today="2026-12-16")
        self.assertTrue(lines[0].startswith("Verdict: no test runs yet since 2026-12-16"))

    def test_lines_and_tie_question(self):
        h = [entry("claude_mix|ABCD|area:tasks", cost=1.0, n_cases=4, arms={"D": (4, 3), "A": (4, 1)}),
             entry("claude_haiku_all|ABCD|area:tasks", cost=0.2, n_cases=4, arms={"D": (4, 3), "A": (4, 1)}),
             entry("claude_mix|ABCD|area:tasks", cost=0.5, n_cases=1, day="2026-12-15")]
        lines = dl.report_lines(h, today="2026-12-16", remaining={"total": 48.3})
        self.assertTrue(lines[0].startswith("Verdict: 3 test runs"))
        self.assertIn("$1.20 spent today", lines[0])
        self.assertIn("$1.70 in all (no cap of ours)", lines[0])
        self.assertIn("claudeapi ledger left: total $48.30", lines[0])
        self.assertIn("Split (arm C or D) is best in 1 of 1 areas", lines[0])
        text = "\n".join(lines)
        self.assertIn("claude_mix D: 3/4 (75%); tasks 3/4 (75%); L4 3/4 (75%)", text)
        self.assertIn("Best mix per area so far:", text)
        self.assertIn("  tasks: claude_haiku_all arm D, 75%", text)          # same rate, cheaper wins
        self.assertIn("Workflow and architecture questions:", text)
        q = [x for x in lines if x.strip().startswith("Q1.")][0]
        self.assertIn("claude_haiku_all arm D", q)
        self.assertIn("ties claude_mix arm D", q)
        self.assertIn("Options:", q)
        self.assertEqual(len(dl.report_lines(h, "2026-12-16", today="2026-12-16")[0].split("since")), 2)


class CliTest(unittest.TestCase):
    def test_once_dry_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"GEEG_ROOT": tmp}):
            bank = Path(tmp) / "bank"
            bank.mkdir()
            (bank / "x.jsonl").write_text("\n".join(json.dumps(c) for c in cases()))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = dl.main(["--once", "--dry", "--runs-dir", str(Path(tmp) / "loop"), "--bank", str(bank),
                              "--failures", str(Path(tmp) / "none.jsonl"), "--cases-per-run", "1"])
            self.assertEqual(rc, 0, out.getvalue())
            h = dl.read_history(Path(tmp) / "loop")
            self.assertEqual(len(h), 1)
            self.assertTrue(h[0]["dry"])
            self.assertEqual(h[0]["label"], "claude_haiku_all")
            self.assertEqual(h[0]["rows"], 4)
            self.assertGreater(h[0]["cost_usd"], 0)        # the API path ran (fake money)
            rows = [json.loads(x) for x in (Path(tmp) / "loop" / h[0]["run"] / "split_results.jsonl")
                    .read_text().splitlines()]
            self.assertEqual([r["arm"] for r in rows], ["A", "B", "C", "D"])
            self.assertTrue(all(r["simulated"] for r in rows))
            self.assertIn("Verdict:", out.getvalue())
            self.assertIn("fake money", out.getvalue())


if __name__ == "__main__":
    unittest.main()
