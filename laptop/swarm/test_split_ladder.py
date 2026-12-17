"""Tests for split/ladder.py (the limit ladder, design 6.6) and its wiring in split/autoloop.py. All offline:
split/fakeclaude.py for Claude, the dry adapters, an injected clock, temp folders only."""
import json
import os
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from split import adapters as adapters_mod
from split import autoloop as al
from split import heldout, ladder, splitarms
from split.fakeclaude import FakeClaudeApi

NOW = time.mktime((2026, 12, 16, 12, 0, 0, 0, 0, -1))
SUBJ = "claude-haiku-5-5"


class Clock:
    def __init__(self, t=NOW):
        self.t = float(t)

    def time(self):
        return self.t

    def sleep(self, s):
        self.t += s


def bank(areas=("coding", "complexity", "tasks"), per_level=4, levels=(1, 2, 3, 4, 5), held=True):
    """Made-up cases: 'Made-up L<level> task' answers pass when the answer says 'pass'. Plus held-out ones."""
    out = []
    for a in areas:
        for lv in levels:
            for n in range(per_level):
                out.append({"id": f"{a}-l{lv}-{n}", "area": a, "kind": "chat", "set": "dev", "level": lv,
                            "say": f"Made-up L{lv} task {n} for {a}", "expect": {"all": ["pass"]}})
            if held:
                out.append({"id": f"{a}-l{lv}-held", "area": a, "kind": "chat", "set": "heldout", "level": lv,
                            "say": f"Made-up L{lv} held task for {a}", "expect": {"all": ["pass"]}})
                out.append({"id": f"{a}-l{lv}-flag", "area": a, "kind": "chat", "set": "dev", "held_out": True,
                            "level": lv, "say": f"Made-up L{lv} flagged task for {a}", "expect": {"all": ["pass"]}})
    return out


def climb(model_pass, cases, area="coding", held_ids=(), limit=200):
    """Run one pair's staircase to the end with a fake model: model_pass(level, case) -> bool."""
    st = ladder.new_state("m", area)
    drawn = []
    for _ in range(limit):
        if st["done"]:
            break
        c, gap = ladder.pick(st, cases, held_ids)
        if c is None:
            st = ladder.set_gap(st, gap)
            break
        drawn.append(c)
        st = ladder.step(st, st["level"], model_pass(st["level"], c), case=c["id"], batch="b")
    return st, drawn


class StaircaseTests(unittest.TestCase):
    def test_a_known_edge_at_level_3_is_found_within_30_cases(self):
        st, drawn = climb(lambda lv, c: lv <= 3, bank())
        self.assertTrue(st["done"])
        self.assertEqual(st["ceiling"], 3)
        self.assertLessEqual(st["cases"], 30)
        self.assertEqual(st["why_done"], "6 reversals")
        self.assertEqual(len(drawn), st["cases"])

    def test_a_model_that_passes_everything_stops_at_5(self):
        st, _ = climb(lambda lv, c: True, bank())
        self.assertTrue(st["done"])
        self.assertEqual(st["ceiling"], 5)
        self.assertEqual(st["level"], 5)
        self.assertEqual(st["why_done"], "2 of 3 passed at level 5")
        self.assertEqual(st["cases"], 9)                   # 2 at each of 2, 3, 4, then 3 at 5

    def test_a_model_that_fails_everything_stops_early_at_0(self):
        st, drawn = climb(lambda lv, c: False, bank())
        self.assertTrue(st["done"])
        self.assertEqual(st["ceiling"], 0)
        self.assertEqual(st["level"], 1)
        self.assertEqual(st["cases"], 3)                   # 1 at level 2, then 2 fails at level 1: done
        self.assertEqual(st["why_done"], "level 1 failed 2 of its last 3")
        self.assertEqual([c["level"] for c in drawn], [2, 1, 1])

    def test_bottom_rule_needs_2_of_the_last_3_at_level_1(self):
        st = ladder.new_state("m", "coding")
        st = ladder.step(st, 2, False)                     # down to 1
        st = ladder.step(st, 1, False)
        self.assertFalse(st["done"])                       # one fail at level 1 is not enough
        st = ladder.step(st, 1, True)
        self.assertFalse(st["done"])
        st = ladder.step(st, 1, True)                      # 2 passes in a row: up to 2
        self.assertEqual((st["level"], st["done"]), (2, False))
        st = ladder.step(st, 2, False)
        st = ladder.step(st, 1, False)                     # level 1's last 3: pass, pass, fail
        self.assertFalse(st["done"])
        st = ladder.step(st, 1, False)                     # pass, fail, fail: done, ceiling 0
        self.assertTrue(st["done"])
        self.assertEqual(st["ceiling"], 0)
        self.assertEqual(st["why_done"], "level 1 failed 2 of its last 3")

    def test_rules_step_by_step(self):
        st = ladder.new_state("m", "coding")
        self.assertEqual(st["level"], 2)
        st = ladder.step(st, 2, True)
        self.assertEqual(st["level"], 2)                    # one pass is not enough
        st = ladder.step(st, 2, True)
        self.assertEqual(st["level"], 3)                    # two in a row step up
        st = ladder.step(st, 3, True)
        st = ladder.step(st, 3, False)
        self.assertEqual((st["level"], st["reversals"]), (2, 1))   # one fail steps down; up then down = reversal
        self.assertEqual(st["ceiling"], 2)
        before = json.dumps(st, sort_keys=True)
        ladder.step(st, 2, True)
        self.assertEqual(json.dumps(st, sort_keys=True), before)  # pure: the old state is not changed

    def test_ceiling_rule(self):
        h = lambda *t: [{"level": lv, "pass": p} for lv, p in t]             # noqa: E731
        self.assertIsNone(ladder.ceiling([]))
        self.assertEqual(ladder.ceiling(h((4, True), (4, False), (4, True), (5, True), (5, False), (5, False))), 4)
        self.assertEqual(ladder.ceiling(h((1, False), (1, True), (1, False))), 0)
        self.assertIsNone(ladder.ceiling(h((1, False), (1, True))))
        self.assertEqual(ladder.ceiling(h((3, True), (3, True), (3, False), (3, False), (3, False))), None)

    def test_deterministic(self):
        a, _ = climb(lambda lv, c: lv <= 3 and not c["id"].endswith("-2"), bank())
        b, _ = climb(lambda lv, c: lv <= 3 and not c["id"].endswith("-2"), bank())
        self.assertEqual(a, b)


class CaseTests(unittest.TestCase):
    def test_held_out_cases_are_never_drawn(self):
        cases = bank(per_level=1) + [{"id": "frozen-1", "area": "coding", "level": 2, "say": "Made-up frozen",
                                      "expect": {"all": ["pass"]}}]
        for fn in (lambda lv, c: True, lambda lv, c: lv <= 3, lambda lv, c: False):
            _, drawn = climb(fn, cases, held_ids={"frozen-1"})
            ids = {c["id"] for c in drawn}
            self.assertTrue(drawn)
            self.assertFalse([i for i in ids if i.endswith(("-held", "-flag")) or i == "frozen-1"], ids)

    def test_no_repeat_until_the_level_is_used_up(self):
        st = ladder.new_state("m", "coding")
        cases = bank(per_level=3, held=False)
        seen = []
        for _ in range(6):                                  # level 1 after a fail; fails keep it there
            st = dict(st, level=1)
            c, _ = ladder.pick(st, cases)
            seen.append(c["id"])
            st = ladder.step(st, 1, False, case=c["id"])
        self.assertEqual(len(set(seen[:3])), 3)            # 3 different cases first
        self.assertEqual(seen[3:], seen[:3])               # then round again, least used first

    def test_area_by_kind_too(self):
        cases = [{"id": "k1", "kind": "tasks", "level": 2, "say": "x"}]
        self.assertEqual([c["id"] for c in ladder.pool(cases, "tasks", 2)], ["k1"])

    def test_area_wins_over_kind(self):
        # every bank case has kind "chat": a "chat" ladder must not draw coding or tasks cases
        cases = [{"id": "c1", "area": "coding", "kind": "chat", "level": 2, "say": "x"},
                 {"id": "h1", "area": "chat", "kind": "chat", "level": 2, "say": "y"}]
        self.assertEqual([c["id"] for c in ladder.pool(cases, "chat", 2)], ["h1"])
        self.assertEqual([c["id"] for c in ladder.pool(cases, "coding", 2)], ["c1"])

    def test_held_out_spellings(self):
        for st in ("heldout", "held-out", "held_out", "HeldOut"):
            self.assertTrue(ladder.is_heldout({"id": "x", "set": st}), st)
        self.assertFalse(ladder.is_heldout({"id": "x", "set": "dev"}))
        cases = [{"id": "a", "area": "coding", "level": 2, "say": "x", "set": "held-out"}]
        self.assertEqual(ladder.pool(cases, "coding", 2), [])

    def test_a_level_without_cases_is_a_gap_not_a_crash(self):
        cases = bank(levels=(1, 2, 3), held=True)          # nothing at 4 or 5 (held-out ones don't count)
        st, drawn = climb(lambda lv, c: True, cases)
        self.assertFalse(st["done"])
        self.assertEqual(st["level"], 4)
        self.assertIn("no cases at level 4", st["gaps"])
        d = {"v": 1, "pairs": {}}
        picks, gaps = ladder.plan_batch(d, ["m"], ["memory"], cases, 4)
        self.assertEqual(picks, [])
        self.assertEqual(gaps, ["m memory: no cases at level 2"])
        self.assertEqual(d["pairs"]["m|memory"]["gaps"], ["no cases at level 2"])
        picks, gaps = ladder.plan_batch(d, ["m"], ["memory"], cases + [
            {"id": "mem-1", "area": "memory", "level": 2, "say": "x"}], 4)
        self.assertEqual([p["case"]["id"] for p in picks], ["mem-1"])
        self.assertEqual(d["pairs"]["m|memory"]["gaps"], [])           # the gap clears once the bank has cases

    def test_plan_batch_spreads_and_caps(self):
        d = {"v": 1, "pairs": {}}
        picks, _ = ladder.plan_batch(d, ["m1", "m2"], ["coding", "tasks"], bank(), 3)
        self.assertEqual([(p["model"], p["area"]) for p in picks], [("m1", "coding"), ("m1", "tasks"), ("m2", "coding")])
        for p in picks:
            ladder.feed(d, p["model"], p["area"], p["level"], True, p["case"]["id"], "b1")
        picks, _ = ladder.plan_batch(d, ["m1", "m2"], ["coding", "tasks"], bank(), 3)
        self.assertEqual(picks[0]["model"], "m2")                    # fewest cases first
        self.assertEqual(picks[0]["area"], "tasks")
        self.assertFalse(ladder.feed(d, "m1", "coding", 2, True, "coding-l2-0", "b1"))   # once per (batch, case)

    def test_settings_true_is_on(self):
        self.assertTrue(ladder.settings({"ladder": True})["on"])
        self.assertFalse(ladder.settings({"ladder": False})["on"])

    def test_settings_fill_defaults(self):
        s = ladder.settings({"ladder": {"on": True}})
        self.assertEqual((s["on"], s["areas"], s["arm"]), (True, ["coding", "complexity", "tasks"], "B"))
        self.assertFalse(s["arm_explicit"])
        self.assertFalse(ladder.settings({})["on"])

    def test_arm_default_follows_devices_and_an_explicit_arm_wins(self):
        self.assertEqual(ladder.settings({"ladder": True, "with_devices": False})["arm"], "B")
        self.assertEqual(ladder.settings({"ladder": True, "with_devices": True})["arm"], "A")
        for dev in (False, True):
            for arm in ("A", "b", "D"):
                s = ladder.settings({"ladder": {"on": True, "arm": arm}, "with_devices": dev})
                self.assertEqual((s["arm"], s["arm_explicit"]), (arm.upper(), True))


class ReportLineTests(unittest.TestCase):
    def state(self, ceiling, done=True):
        st = ladder.new_state("n30", "coding")
        return dict(st, ceiling=ceiling, done=done, cases=12, level=ceiling or 1)

    def test_main_chat_line_only_when_the_ceiling_is_below_the_need(self):
        for ceil, need, want in ((2, 4, True), (4, 4, False), (5, 3, False)):
            d = {"v": 1, "pairs": {"n30|coding": self.state(ceil)}}
            text = "\n".join(ladder.limits_lines(d, ["n30"], ["coding"], {"coding": need}, "n30"))
            line = (f"The main chat needs a bigger brain for coding: the N30 model tops out at level {ceil}, "
                    f"the main chat needs {need}.")
            self.assertEqual(line in text, want, text)
        d = {"v": 1, "pairs": {"n30|coding": self.state(None, done=False)}}
        text = "\n".join(ladder.limits_lines(d, ["n30"], ["coding"], {"coding": 4}, "n30"))
        self.assertNotIn("bigger brain", text)                       # still climbing: nothing to say yet
        self.assertIn("level 1, still climbing", text)


class Responder:
    """Fake Claude: a model with an edge at level `edge` (answers 'pass' at or below it). Judges are never needed
    (every case is graded by expect strings)."""

    def __init__(self, edge=3):
        self.edge, self.models = edge, []

    def __call__(self, req):
        if req.get("json_schema"):
            return None
        m = re.search(r"Made-up L(\d)", req.get("prompt") or "")
        if not m:
            return None
        self.models.append(req.get("model"))
        return "pass" if int(m.group(1)) <= self.edge else "nope"


class AutoloopLadderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.root = self.dir / "split"
        self.outbox = self.dir / "outbox"
        self.bank = self.dir / "evalloop" / "bank"
        self.bank.mkdir(parents=True)
        (self.bank / "cases.jsonl").write_text("".join(json.dumps(c) + "\n" for c in bank(per_level=2)),
                                               encoding="utf-8")
        (self.bank / "rubrics.json").write_text(json.dumps({"natural": {"v": 1, "text": "sounds natural"}}),
                                                encoding="utf-8")
        (self.dir / "evalloop" / "heldout.json").write_text(json.dumps({"fp1": "coding-l2-0"}), encoding="utf-8")
        env = {"GEEG_SPLIT_ROOT": str(self.root), "GEEG_DISCORD_OUTBOX": str(self.outbox),
               "GEEG_ROOT": str(self.dir / "geeg"), "GEEG_SPLITLOOP_PORT": "0",
               "GEEG_ROLES": str(self.dir / "roles.json")}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        self.clock = Clock()

    def loop(self, responder, settings):
        api = FakeClaudeApi(responder, budget_usd=None, clock=self.clock.time)
        return al.AutoLoop(self.root, api=api, clock=self.clock, dry=True, bank=self.bank,
                           failures=self.dir / "failures.jsonl", outbox=self.outbox,
                           settings={"budget_s": 60, **settings})

    def batch(self, lp):
        lp.ctl.play("app")
        self.assertEqual(lp.turn(), "batch_done")
        h = al.read_jsonl(self.root / "history.jsonl")[-1]
        done = json.loads((self.root / "batches" / h["batch"] / "checkpoint.done.json").read_text())
        report = (self.root / "reports" / f"report-{h['batch']}.md").read_text()
        return h, done, report

    def test_ladder_and_pool_take_turns(self):
        lp = self.loop(Responder(edge=3), {"ladder": {"on": True, "models": [SUBJ]}, "rotating_pool": True})
        picked = []
        with mock.patch.object(lp, "new_ladder_batch", lambda: picked.append("ladder") or "L"), \
                mock.patch.object(lp, "new_pool_batch", lambda: picked.append("pool") or "P"):
            hist = []
            with mock.patch.object(lp, "history", lambda: hist):
                for _ in range(4):
                    lp.new_batch()
                    hist.append({"planned_by": "ladder" if picked[-1] == "ladder" else "rotating pool (day 1)"})
        self.assertEqual(picked, ["ladder", "pool", "ladder", "pool"])

    def test_ladder_batch_end_to_end(self):
        r = Responder(edge=3)
        lp = self.loop(r, {"cases_per_batch": 6, "ladder": {"on": True, "models": [SUBJ]},
                           "main_chat_needs": {"coding": 4, "tasks": 2}, "n30_model": SUBJ})
        h, done, report = self.batch(lp)
        self.assertTrue(h.get("ladder"))
        self.assertEqual(h["planned_by"], "ladder")
        self.assertEqual(len(done["items"]), 3)                       # one per (model, area)
        self.assertEqual({x["arm"] for x in done["rows"]}, {"B"})     # arm B only (no devices: L1 = subject)
        self.assertEqual({x["profile"] for x in done["rows"]}, {"subject_haiku_5_5"})
        self.assertTrue(all(x["pass"] is True for x in done["rows"]), done["rows"])
        self.assertNotIn("coding-l2-0", {it["case"]["id"] for it in done["items"]})   # frozen held-out id
        d = json.loads((self.root / "ladder.json").read_text())
        for a in ("coding", "complexity", "tasks"):
            st = d["pairs"][f"{SUBJ}|{a}"]
            self.assertEqual((st["cases"], st["level"]), (1, 2))
        self.assertIn("## Limits", report)
        self.assertIn(f"| {SUBJ} | coding | level 2, still climbing | 1 | - |", report)
        self.assertNotIn("bigger brain", report)
        # more batches until every pair is done: the edge at 3 is found, held-out never drawn
        for _ in range(40):
            if all(st["done"] for st in json.loads((self.root / "ladder.json").read_text())["pairs"].values()):
                break
            self.clock.t += 3600
            h, done, report = self.batch(lp)
            drawn = {it["case"]["id"] for it in done["items"]}
            self.assertFalse([i for i in drawn if i.endswith(("-held", "-flag")) or i == "coding-l2-0"])
        d = json.loads((self.root / "ladder.json").read_text())
        for a in ("coding", "complexity", "tasks"):
            st = d["pairs"][f"{SUBJ}|{a}"]
            self.assertTrue(st["done"], st)
            self.assertEqual(st["ceiling"], 3)
            self.assertLessEqual(st["cases"], 30)
        self.assertIn(f"| {SUBJ} | coding | ceiling 3 |", report)
        self.assertIn("The main chat needs a bigger brain for coding: the N30 model tops out at level 3, the main "
                      "chat needs 4.", report)
        self.assertNotIn("bigger brain for tasks", report)          # 3 >= 2
        self.assertEqual(set(r.models), {SUBJ})                    # arm B answered by the model under test
        self.clock.t += 3600
        h, done, report = self.batch(lp)                             # all done: an empty batch that says so
        self.assertEqual(done["items"], [])
        self.assertIn("every (model, area) is done", report)
        self.assertTrue((self.outbox / f"report-{h['batch']}.md").exists())

    def test_gap_is_reported_not_crashed(self):
        lp = self.loop(Responder(), {"ladder": {"on": True, "models": [SUBJ], "areas": ["memory", "coding"]}})
        h, done, report = self.batch(lp)
        self.assertEqual([it["ladder"]["area"] for it in done["items"]], ["coding"])
        self.assertIn(f"| {SUBJ} | memory | level 2, still climbing | 0 | no cases at level 2 |", report)
        self.assertIn("ladder gap:", report)

    def test_nothing_to_run_is_not_called_done(self):
        lp = self.loop(Responder(), {"cases_per_batch": 0, "ladder": {"on": True, "models": [SUBJ]}})
        h, done, report = self.batch(lp)
        self.assertEqual(done["items"], [])
        self.assertNotIn("every (model, area) is done", report)
        self.assertIn("nothing to run this batch", report)

    # ----- held-out guard shared by the ladder and normal batches -----
    BLOCKED = {"coding-l4-held", "coding-l4-listed", "coding-l5-final", "tasks-l4-gen", "coding-l2-1",
               "lad-coding-2", "coding-l2-0"}

    def add_held_cases(self):
        extra = [{"id": "coding-l4-listed", "area": "coding", "kind": "chat", "split": "train", "level": 4,
                  "say": "Made-up L4 listed task", "expect": {"all": ["pass"]}},
                 {"id": "coding-l5-final", "area": "coding", "kind": "chat", "split": "Final", "level": 5,
                  "say": "Made-up L5 final task", "expect": {"all": ["pass"]}},
                 {"id": "tasks-l4-gen", "area": "tasks", "kind": "chat", "split": "held-out", "level": 4,
                  "origin": "generator:calc.v2", "say": "Made-up L4 generated task", "expect": {"all": ["pass"]}}]
        (self.bank / "extra.jsonl").write_text("".join(json.dumps(c) + "\n" for c in extra), encoding="utf-8")
        (self.bank / "worker").mkdir(exist_ok=True)
        (self.bank / "worker" / "heldout.ids").write_text("coding-l4-listed\ncoding-l2-1\n", encoding="utf-8")
        (self.bank / "worker" / "final.ids").write_text("lad-coding-2\n", encoding="utf-8")
        (self.bank / "worker" / "ladder.jsonl").write_text("".join(json.dumps(c) + "\n" for c in [
            {"schema": "selftest_case.v1", "id": "lad-coding-2", "area": "coding", "level": 2, "split": "train",
             "prompt": "Made-up L2 ladder listed task", "answer": "pass"},
            {"schema": "selftest_case.v1", "id": "lad-coding-2b", "area": "coding", "level": 2, "split": "select",
             "prompt": "Made-up L2 ladder task b", "answer": "pass"}]) + "not json\n", encoding="utf-8")

    def test_a_case_listed_in_heldout_ids_is_never_drawn_by_the_ladder(self):
        self.add_held_cases()
        lp = self.loop(Responder(edge=3), {"cases_per_batch": 6, "evalloop_root": str(self.dir / "farm"),
                                           "ladder": {"on": True, "models": [SUBJ]}})
        drawn = set()
        for _ in range(40):
            h, done, _ = self.batch(lp)
            drawn |= {it["case"]["id"] for it in done["items"]}
            if not done["items"]:
                break
            self.clock.t += 3600
        self.assertIn("lad-coding-2b", drawn)                         # ladder.jsonl is read
        self.assertFalse(drawn & self.BLOCKED, drawn & self.BLOCKED)
        self.assertFalse([i for i in drawn if i.endswith(("-held", "-flag"))])

    def test_a_normal_batch_never_draws_held_out_cases(self):
        self.add_held_cases()
        al.add_steer(self.root, focus=["coding"], rerun=["coding-l4-listed", "coding-l4-held", "coding-l4-0"],
                     trials="steer.jsonl", clock=self.clock)
        (self.root / "cases" / "proposed").mkdir(parents=True, exist_ok=True)
        (self.root / "cases" / "proposed" / "steer.jsonl").write_text("".join(json.dumps(c) + "\n" for c in [
            {"id": "coding-l4-listed", "area": "coding", "level": 4, "split": "train", "say": "Made-up L4 again"},
            {"id": "st-final", "area": "coding", "level": 4, "split": "final", "say": "Made-up L4 final steer"},
            {"id": "st-ok", "area": "coding", "level": 4, "say": "Made-up L4 steer ok"}]), encoding="utf-8")
        planner_inputs = []

        class Planner(Responder):
            def __call__(self, req):
                if req.get("json_schema") and str(req.get("prompt") or "").startswith("Plan the next batch"):
                    planner_inputs.append(req["prompt"])
                    return json.dumps({"focus_areas": ["coding"], "new_cases": [], "subject_models": [SUBJ],
                                       "prompt_changes": [], "needs_yes": [],
                                       "rerun_case_ids": ["coding-l5-final", "tasks-l4-gen", "coding-l4-1"]})
                return super().__call__(req)

        lp = self.loop(Planner(), {"cases_per_batch": 40, "arms": "A", "evalloop_root": str(self.dir / "farm")})
        drawn = []
        for _ in range(2):
            h, done, _ = self.batch(lp)
            drawn += [(it["case"]["id"], it["why"]) for it in done["items"]]
            self.clock.t += 3600
        ids = {i for i, _ in drawn}
        self.assertTrue(planner_inputs)
        self.assertIn(("coding-l4-0", "rerun"), drawn)                # a steered rerun of a train case still runs
        self.assertIn(("coding-l4-1", "rerun"), drawn)                # so does the planner's
        self.assertIn("st-ok", ids)                                   # and a steered trial
        self.assertIn("coding-l4-listed", {c["id"] for c in lp.cases()})   # the bank still has it ...
        self.assertFalse(ids & (self.BLOCKED | {"st-final"}), ids & self.BLOCKED)   # ... but it is never drawn
        self.assertFalse([i for i in ids if i.endswith(("-held", "-flag"))], ids)
        for blob in planner_inputs:                                   # the planner never sees a held-out id
            inp = json.loads(blob.split("\n\n", 1)[1])
            self.assertFalse(set(inp["rerunnable_case_ids"]) & self.BLOCKED)
            self.assertFalse([i for i in inp["rerunnable_case_ids"] if i.endswith(("-held", "-flag"))])

    # ----- the arm -----
    def test_without_devices_arm_b_is_the_subject_on_the_real_profile(self):
        """adapters.json's real subject profile, fake transport: arm B (L1) is answered by the subject model itself,
        and Groq (arm A's V1 chain, first member) is never called."""
        groq_calls = []

        def opener(*a, **k):
            groq_calls.append(a)
            raise OSError("no network in tests")

        prof = adapters_mod.load(None, "subject_haiku_5_5", opener=opener)
        self.assertEqual((type(prof["L1"]).__name__, prof["L1"].model), ("ClaudeApi", SUBJ))   # L1 = subject
        self.assertIsInstance(prof["V1"], adapters_mod.Chain)                                # A = Groq first
        self.assertEqual(prof["V1"].members[0].family, "gpt-oss")
        r = Responder(edge=3)
        api = FakeClaudeApi(r, budget_usd=None, clock=self.clock.time)
        lp = al.AutoLoop(self.root, api=api, clock=self.clock, dry=False, bank=self.bank,
                         failures=self.dir / "failures.jsonl", outbox=self.outbox, devices=lambda: False,
                         ads_for=lambda combo, meter: adapters_mod.load(None, combo["profile"], api=meter,
                                                                        opener=opener),
                         settings={"budget_s": 60, "cases_per_batch": 3, "evalloop_root": str(self.dir / "farm"),
                                   "ladder": {"on": True, "models": [SUBJ]}})
        h, done, _ = self.batch(lp)
        self.assertEqual(done["arms"], "B")
        self.assertEqual(len(done["items"]), 3)
        self.assertEqual({x["arm"] for x in done["rows"]}, {"B"})
        self.assertEqual({x["profile"] for x in done["rows"]}, {"subject_haiku_5_5"})
        self.assertTrue(all(x["pass"] is True for x in done["rows"]), done["rows"])
        self.assertEqual(set(r.models), {SUBJ})
        self.assertEqual(groq_calls, [])
        st = json.loads((self.root / "ladder.json").read_text())["pairs"][f"{SUBJ}|coding"]
        self.assertEqual(st["cases"], 1)

    def test_with_devices_on_the_ladder_runs_arm_a_on_the_device_profile(self):
        lp = al.AutoLoop(self.root, api=FakeClaudeApi(Responder(), budget_usd=None, clock=self.clock.time),
                         clock=self.clock, dry=True, bank=self.bank, failures=self.dir / "failures.jsonl",
                         outbox=self.outbox, devices=lambda: True, ads_for=lambda c, m: splitarms.dry_adapters(),
                         settings={"budget_s": 60, "with_devices": True, "evalloop_root": str(self.dir / "farm"),
                                   "ladder": {"on": True, "models": [SUBJ]}})
        h, done, _ = self.batch(lp)
        self.assertEqual(done["arms"], "A")
        self.assertEqual({it["profile"] for it in done["items"]}, {"local_live_api_plan"})
        self.assertEqual({x["arm"] for x in done["rows"]}, {"A"})

    def test_an_explicit_arm_wins(self):
        lp = self.loop(Responder(), {"evalloop_root": str(self.dir / "farm"),
                                     "ladder": {"on": True, "models": [SUBJ], "arm": "A"}})
        h, done, _ = self.batch(lp)
        self.assertEqual(done["arms"], "A")
        self.assertEqual({x["arm"] for x in done["rows"]}, {"A"})

    def test_ladder_off_changes_nothing(self):
        lp = self.loop(Responder(), {"cases_per_batch": 2})
        h, done, report = self.batch(lp)
        self.assertFalse(h.get("ladder"))
        self.assertNotEqual(h["planned_by"], "ladder")
        self.assertFalse((self.root / "ladder.json").exists())
        self.assertNotIn("## Limits", report)
        self.assertFalse(any("ladder" in it for it in done["items"]))
        self.assertEqual(al.SETTINGS["ladder"]["on"], False)



class HeldoutGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_case_body_rules(self):
        for sp in ("heldout", "held-out", "held_out", "HELD-OUT", "Final", "final"):
            self.assertTrue(heldout.is_heldout({"id": "x", "split": sp}), sp)
            self.assertTrue(heldout.is_heldout({"id": "x", "set": sp}), sp)
        self.assertTrue(heldout.is_heldout({"id": "x", "held_out": True}))
        self.assertTrue(heldout.is_heldout({"id": "x", "origin": "generator:calc.v2", "split": "final"}))
        for c in ({"id": "x", "split": "train"}, {"id": "x", "split": "select"}, {"id": "x", "set": "dev"},
                  {"id": "x", "origin": "generator:calc.v2", "split": "train"}, {"id": "x", "held_out": False}):
            self.assertFalse(heldout.is_heldout(c), c)

    def test_ids_files_win_over_the_body(self):
        bank_dir = self.dir / "evalloop" / "bank"
        (bank_dir / "worker").mkdir(parents=True)
        (bank_dir / "worker" / "heldout.ids").write_text("# held\nreason.calc-0457\n\n", encoding="utf-8")
        (bank_dir / "worker" / "final.ids").write_text("code.func-0001\n", encoding="utf-8")
        held = heldout.held_ids(bank_dir, evalloop_root=self.dir / "nowhere")
        self.assertEqual(held, {"reason.calc-0457", "code.func-0001"})
        self.assertTrue(heldout.is_heldout({"id": "reason.calc-0457", "split": "train"}, held))
        self.assertTrue(heldout.is_heldout({"id": "code.func-0001", "split": "select"}, held))

    def test_frozen_heldout_json_in_evalloops_folder_and_next_to_the_bank(self):
        bank_dir = self.dir / "evalloop" / "bank"
        bank_dir.mkdir(parents=True)
        (self.dir / "evalloop" / "heldout.json").write_text(json.dumps({"fp1": "a"}), encoding="utf-8")
        farm = self.dir / "testfarm"
        farm.mkdir()
        (farm / "heldout.json").write_text(json.dumps({"fp2": "b"}), encoding="utf-8")
        self.assertEqual(heldout.held_ids(bank_dir, evalloop_root=farm), {"a", "b"})
        with mock.patch.dict(os.environ, {"GEEG_SANDBOX_ROOT": str(farm)}):     # testfarm's own override
            self.assertIn("b", heldout.held_ids(bank_dir))
        (self.dir / "geeg-testfarm").mkdir()
        (self.dir / "geeg-testfarm" / "heldout.json").write_text(json.dumps({"fp3": "c"}), encoding="utf-8")
        with mock.patch.object(heldout.sys, "platform", "linux"), \
                mock.patch.object(heldout.tempfile, "gettempdir", return_value=str(self.dir)):
            self.assertIn("c", heldout.held_ids(bank_dir))      # evalloop's default root off the laptop


class LadderBankTests(unittest.TestCase):
    def test_ladder_jsonl_is_read_and_bad_lines_skipped(self):
        with tempfile.TemporaryDirectory() as t:
            b = Path(t) / "bank"
            (b / "worker").mkdir(parents=True)
            good = {"schema": "selftest_case.v1", "id": "lad-1", "area": "coding", "level": 3, "split": "train",
                    "prompt": "Made-up L3 ladder task", "answer": "pass"}
            lines = [json.dumps(good), "not json", json.dumps([1]), json.dumps(dict(good, id="lad-2", level=7)),
                     json.dumps(dict(good, id="lad-3", split="heldout")), json.dumps(dict(good, id="lad-4", prompt="")),
                     json.dumps(dict(good, id="lad-5", area=None)), json.dumps(dict(good, id="lad-6", level="2")),
                     json.dumps(dict(good, id="lad-7", split="select", level=1, say="Made-up L1 say")),
                     json.dumps(dict(good, id="lad-1")), "# a comment", ""]
            (b / "worker" / "ladder.jsonl").write_text("\n".join(lines), encoding="utf-8")
            got = ladder.bank_cases(b)
            self.assertEqual([c["id"] for c in got], ["lad-1", "lad-7"])
            self.assertEqual(got[0]["say"], "Made-up L3 ladder task")
            self.assertEqual(got[0]["expect"], {"all": ["pass"]})
            self.assertEqual(got[1]["say"], "Made-up L1 say")
            self.assertEqual([c["id"] for c in ladder.pool(got, "coding", 3)], ["lad-1"])
            self.assertEqual(ladder.bank_cases(Path(t) / "none"), [])


if __name__ == "__main__":
    unittest.main()
