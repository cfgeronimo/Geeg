"""The rotating task-request pool (split/taskpool.py) and its hook in the split loop (settings "rotating_pool", off
by default). All offline: split/fakeclaude.FakeClaudeApi for Claude, temp folders, an injected clock."""
import json
import tempfile
import time
import unittest
from pathlib import Path

from split import autoloop as al
from split import heldout
from split import taskpool as tp
from split.fakeclaude import FakeClaudeApi, RateLimited
from test_split_autoloop import Base, Responder

NOW = time.mktime((2026, 12, 16, 12, 0, 0, 0, 0, -1))
DAY = 86400.0
HELD_SAY = "reply with only the word lantern, nothing else"


class Clock:
    def __init__(self, t=NOW):
        self.t = float(t)

    def time(self):
        return self.t


def bank():
    return [
        {"id": "chat-d01", "area": "chat", "set": "dev", "level": 1, "say": "say hi to Testy", "rubric": "natural"},
        {"id": "tasks-d01", "area": "tasks", "set": "dev", "level": 1, "say": "what's 12 times 7",
         "expect": {"all": ["84"]}},
        {"id": "cx-d01", "area": "complexity", "set": "dev", "level": 3, "say": "face north, turn right twice",
         "rubric": "reasoning", "expect": {"any": ["south"]}},
        {"id": "mem-d01", "area": "memory", "set": "dev", "level": 1, "turns": ["remember 12", "what was it"]},
        {"id": "pers-d01", "area": "personality", "set": "dev", "level": 1, "say": "pineapple pizza?"},
        {"id": "cg24-a", "area": "commands", "set": "dev", "level": 1, "say": "set a timer for 10 minutes",
         "split_only": True, "goal": "CG24", "rubric": "command",
         "expect": {"tool": "timer.set", "cmd": None, "runs": "now", "says": None, "args": {"seconds": "600"}}},
        {"id": "chat-h01", "area": "chat", "set": "heldout", "level": 2, "say": HELD_SAY, "rubric": "natural"},
        {"id": "tasks-s01", "area": "tasks", "set": "dev", "level": 2, "say": "SELECT ONLY made-up sum of 2 and 2",
         "expect": {"all": ["4"]}},
    ]


class PoolBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        self.bank = d / "bank"
        (self.bank / "worker").mkdir(parents=True)
        (self.bank / "cases.jsonl").write_text("".join(json.dumps(c) + "\n" for c in bank()), encoding="utf-8")
        (self.bank / "worker" / "select.ids").write_text("tasks-s01\n", encoding="utf-8")
        self.dir = d / "pool"
        self.dir.mkdir()
        (self.dir / "salt").write_text("a made-up test salt\n")    # fixed, so every run draws the same
        self.clock = Clock()

    def pool(self, **settings):
        g = heldout.Guard(self.bank, self.dir / "no-evalloop")
        return tp.Pool(self.dir, cases=bank(), guard=g, settings=settings, clock=self.clock)


class PoolTests(PoolBase):
    def test_pool_has_every_area_and_no_protected_or_near_copy(self):
        p = self.pool()
        items = p.items()
        ids = {x["id"] for x in items}
        self.assertNotIn("chat-h01", ids)                       # held-out
        self.assertNotIn("tasks-s01", ids)                      # select
        self.assertNotIn("mem-d01", ids)                        # multi-turn: the loop can't run it
        self.assertNotIn("pers-d01", ids)                       # personality is not a pool area
        self.assertEqual({x["area"] for x in items}, set(tp.AREAS))
        self.assertEqual(next(x for x in items if x["id"] == "cx-d01")["area"], "reasoning")
        g = heldout.Guard(self.bank, self.dir / "no-evalloop")
        for x in items:
            c = p.case(x["id"])
            self.assertFalse(g.protected(c), x["id"])
            self.assertFalse(g.near(c["say"]), x["id"])         # never near a held-out or select prompt
        self.assertFalse([x for x in items if x.get("template") == "chat_oneword"
                          and "lantern" in x["case"]["say"]])
        gen = [x for x in items if x["source"] == "template"]
        self.assertTrue(gen)
        for x in gen:                                           # every generated request is graded by code
            c = x["case"]
            self.assertTrue(c.get("tests") or c.get("expect"), x["id"])
            self.assertEqual(c["set"], "pool")

    def test_same_day_same_subset_salted_stratified_and_every_area(self):
        p = self.pool(day_size=14)
        a = p.plan_day()
        self.assertEqual(p.plan_day(), a)
        self.assertEqual(len(a["ids"]), 14)
        self.assertEqual(len(set(a["ids"])), 14)
        self.assertTrue(all(a["by_area"][x] >= 1 for x in tp.AREAS))     # every area every day
        self.assertTrue((self.dir / "salt").read_text().strip())
        # another salt, same pool and day: another subset (the repo alone can't predict it)
        (self.dir / "days" / f"{a['day']}.json").unlink()
        (self.dir / "salt").write_text("another secret\n")
        b = tp.Pool(self.dir, cases=bank(), guard=p.guard, settings={"day_size": 14}, clock=self.clock).plan_day()
        self.assertNotEqual(a["seed"], b["seed"])
        self.assertNotEqual(a["ids"], b["ids"])

    def test_draw_is_shuffled_logged_and_replayable(self):
        p = self.pool(day_size=12)
        e1 = p.draw("b1", 4, "ABCD")
        e2 = p.draw("b2", 4, "ABCD")
        self.assertEqual(len(e1["ids"]), 4)
        self.assertFalse(set(e1["ids"]) & set(e2["ids"]))        # none twice in a day
        for e in (e1, e2):
            self.assertEqual(tp.replay(e), (e["ids"], e["arm_orders"]))
            self.assertTrue(all(sorted(o) == list("ABCD") for o in e["arm_orders"].values()))
        logged = tp._jsonl(self.dir / "draws.jsonl")
        self.assertEqual([x["batch"] for x in logged], ["b1", "b2"])
        self.assertEqual(tp.replay(logged[0]), (e1["ids"], e1["arm_orders"]))
        self.assertNotIn(p.salt(), json.dumps(logged))            # the salt itself is never logged
        orders = {o for e in (e1, e2) for o in e["arm_orders"].values()}
        self.assertGreater(len(orders), 1)                        # arm order really varies
        # the subset runs out: it grows, still no repeat today
        e3 = p.draw("b3", 4, "ABCD")
        e4 = p.draw("b4", 4, "ABCD")
        seen = e1["ids"] + e2["ids"] + e3["ids"] + e4["ids"]
        self.assertEqual(len(seen), len(set(seen)))

    def test_no_repeat_within_n_days_unless_failed(self):
        p = self.pool(day_size=10, no_repeat_days=7)
        e = p.draw("b1", 4, "AB")
        bad, good = e["ids"][0], e["ids"][1:]
        rows = [{"case": i, "arm": a, "pass": i != bad, "level": 1} for i in e["ids"] for a in "AB"]
        rt = p.record(rows, e["ids"], "b1")
        self.assertTrue(rt)
        self.assertIn(bad, p.state()["retest"])
        self.clock.t += DAY
        nxt = p.plan_day()
        self.assertIn(bad, nxt["ids"])                            # the failed one comes back for a retest
        self.assertFalse(set(good) & set(nxt["ids"]))             # the passed ones wait 7 days
        p.record([{"case": bad, "arm": "A", "pass": True, "level": 1}], [bad], "b2")
        self.assertNotIn(bad, p.state()["retest"])

    def test_reassess_one_small_call_validated_and_applied(self):
        p = self.pool(day_size=10)
        e = p.draw("b1", 4, "AB")
        p.record([{"case": i, "arm": "A", "pass": False, "level": 1} for i in e["ids"]], e["ids"], "b1")
        seen = []

        def responder(req):
            seen.append(req)
            return json.dumps({"weights": {"tasks": 2.5, "chat:1": 9, "bogus": 2, "coding:7": 1},
                               "retire": [e["ids"][0], "nope"], "retest": [e["ids"][1], "chat-h01"],
                               "new": [{"template": "tasks_mult", "level": 2}, {"template": "made_up"},
                                       {"template": "rs_turns"}, {"template": "cx_boxes"},
                                       {"template": "code_fn"}], "why": "tasks are weak"})
        api = FakeClaudeApi(responder, budget_usd=None)
        n0 = len(p.items())
        r = p.reassess(api, role={"model": "claude-haiku-5-5", "effort": "low"}, tag="split-loop", batch="b1")
        self.assertEqual(len(seen), 1)
        req = seen[0]
        self.assertEqual(req["model"], "claude-haiku-5-5")
        self.assertEqual(req["system"], tp.REASSESS_SYSTEM)
        self.assertLess(len(req["prompt"]), 2500)                 # a few hundred tokens: ids and counts only
        self.assertNotIn("chat-h01", req["prompt"])
        self.assertNotIn("tasks-s01", req["prompt"])
        for i in e["ids"]:                                        # no request text goes out
            self.assertNotIn(p.case(i)["say"], req["prompt"])
        self.assertEqual(r["how"], "model")
        self.assertGreater(r["tokens_in"], 0)
        ch = r["changes"]
        self.assertEqual(ch["weights"], {"tasks": 2.5, "chat:1": 4.0})
        self.assertEqual(ch["retired"], [])                       # only ids on a pass streak may retire
        self.assertEqual(ch["retest"], [e["ids"][1]])
        self.assertEqual(len(ch["added"]), 3)                     # max_new
        self.assertEqual(len(p.items()), n0 + 3)
        self.assertTrue(any("made_up" in x for x in r["problems"]))
        log = tp._jsonl(self.dir / "reassess.jsonl")
        self.assertEqual(log[-1]["tokens_in"], r["tokens_in"])
        self.assertIn("claude-haiku-5-5", tp.report_line(r))

    def test_fallback_without_api_or_on_error(self):
        p = self.pool(day_size=10)
        e = p.draw("b1", 4, "AB")
        rows = [{"case": i, "arm": a, "pass": False, "level": p.by_id()[i]["level"]} for i in e["ids"] for a in "AB"]
        p.record(rows, e["ids"], "b1")
        r = p.reassess(None)
        self.assertEqual(r["how"], "code")
        self.assertEqual(r["tokens_in"], 0)
        self.assertTrue(r["changes"]["weights"])
        self.assertTrue(all(v == tp.W_MAX or v > 1 for v in r["changes"]["weights"].values()))
        self.assertIn("code-only fallback", tp.report_line(r))
        api = FakeClaudeApi(lambda req: RateLimited("slow down"), budget_usd=None)
        r2 = p.reassess(api, role={"model": "claude-haiku-5-5", "effort": "low"})
        self.assertEqual((r2["how"], r2["error"]), ("code", "RateLimited"))


def wide_bank(n=60):
    """A made-up pool with many requests per area and a different number of level groups per area."""
    levels = {"commands": [1], "tasks": [1, 2], "chat": [1, 2, 3], "memory": [2, 3], "complexity": [1, 2, 3],
              "coding": [1, 4], "reasoning": [1, 2, 3, 4, 5]}
    out = []
    for a, lvs in levels.items():
        for k in range(n):
            out.append({"id": f"{a}-w{k:02d}", "area": "complexity" if a == "reasoning" else a, "set": "dev",
                        "level": lvs[k % len(lvs)],
                        "say": f"made up {a} request number {k}", "rubric": "reasoning" if a == "reasoning" else "x",
                        "expect": {"all": [str(k)]}})
    return out


class RotationTests(PoolBase):
    def wide(self, **settings):
        return tp.Pool(self.dir, cases=wide_bank(), guard=None, settings={"per_template": 0, **settings},
                       clock=self.clock)

    def days(self, p, n, fail=()):
        """n days: plan the day, record every planned request (the ones in fail always fail)."""
        plans = []
        for _ in range(n):
            ids = p.plan_day()["ids"]
            p.record([{"case": i, "pass": i not in fail, "level": 1} for i in ids], ids, "b")
            plans.append(ids)
            self.clock.t += DAY
        return plans

    def test_area_share_follows_weight_not_level_groups(self):
        p = self.wide(day_size=14)
        plans = self.days(p, 28)
        items = p.by_id()
        n = sum(len(x) for x in plans)
        share = {a: sum(1 for ids in plans for i in ids if items[i]["area"] == a) / n for a in tp.AREAS}
        for a, v in share.items():                     # reasoning (5 level groups) == commands (1)
            self.assertLess(abs(v - 1 / 7), 0.2 / 7, (a, share))

    def test_a_heavier_area_weight_draws_more(self):
        p = self.wide(day_size=14)
        st = p.state()
        st["weights"] = {"chat": 3.0}
        p.save_state(st)
        plans = self.days(p, 14)
        items = p.by_id()
        cnt = {a: sum(1 for ids in plans for i in ids if items[i]["area"] == a) for a in tp.AREAS}
        self.assertEqual(max(cnt, key=cnt.get), "chat", cnt)

    def test_failed_retests_take_turns(self):
        p = self.wide(day_size=10, retest_max=2, broken_after=99)
        chronic = ["tasks-w01", "chat-w02", "coding-w03"]
        p.record([{"case": i, "pass": False} for i in chronic], chronic, "b0")
        self.clock.t += DAY
        p.record([{"case": "memory-w04", "pass": False}], ["memory-w04"], "b1")
        bad = set(chronic) | {"memory-w04"}
        plans = self.days(p, 4, fail=bad)
        drawn = {i for ids in plans for i in ids}
        self.assertTrue(bad <= drawn, bad - drawn)       # every failing request is retested within a few days
        for ids in plans:
            self.assertLessEqual(len(bad & set(ids)), 2)

    def test_chronic_failure_is_listed_broken_not_retested_every_day(self):
        p = self.wide(day_size=10, retest_max=2, broken_after=3)
        p.record([{"case": "tasks-w01", "pass": False}], ["tasks-w01"], "b0")
        for _ in range(3):
            self.clock.t += DAY
            self.assertIn("tasks-w01", p.plan_day()["ids"])
            p.record([{"case": "tasks-w01", "pass": False}], ["tasks-w01"], "b")
        st = p.state()
        self.assertNotIn("tasks-w01", st["retest"])
        self.assertIn("tasks-w01", st["broken"])
        self.assertIn("Broken", p.today_text())
        self.assertIn("tasks-w01", p.today_text())
        p.record([{"case": "tasks-w01", "pass": True}], ["tasks-w01"], "b")     # a pass clears it
        self.assertNotIn("tasks-w01", p.state()["broken"])

    def test_nothing_graded_makes_no_call(self):
        p = self.wide(day_size=10)
        e = p.draw("b1", 4, "AB")
        last = p.record([{"case": i, "arm": "A", "pass": None} for i in e["ids"]], e["ids"], "b1")
        self.assertEqual(last, {})
        seen = []
        api = FakeClaudeApi(lambda req: seen.append(req) or "{}", budget_usd=None)
        r = p.reassess(api, role={"model": "claude-haiku-5-5", "effort": "low"}, last=last, batch="b1")
        self.assertEqual(seen, [])
        self.assertEqual((r["how"], r["error"], r["tokens_in"]), ("skipped", "nothing graded", 0))
        self.assertIn("skipped (nothing graded)", tp.report_line(r))
        self.assertEqual(p.state()["weights"], {})

    def test_report_line_shows_cached_only_when_there_is_some(self):
        r = {"how": "model", "model": "m", "tokens_in": 300, "tokens_out": 50, "cache_read": 0, "cost_usd": 0.001}
        self.assertNotIn("cached", tp.report_line(r))
        self.assertIn("(200 cached)", tp.report_line(dict(r, cache_read=200)))


class LoopPool(Base):
    def setUp(self):
        super().setUp()
        (self.bank / "worker").mkdir(exist_ok=True)
        (self.bank / "extra.jsonl").write_text(json.dumps(
            {"id": "t-held", "area": "chat", "level": 4, "set": "heldout", "say": "a held out pretend line",
             "rubric": "natural"}) + "\n", encoding="utf-8")

    def test_off_by_default(self):
        self.assertFalse(al.SETTINGS["rotating_pool"])
        lp = self.loop(FakeClaudeApi(Responder(), budget_usd=None, clock=self.clock.time))
        lp.ctl.play("app")
        lp.turn()
        self.assertFalse((self.root / "pool").exists())
        lp.apply({"cmd": "pool", "do": "today"})
        self.assertTrue(any("rotating pool is off" in f.read_text() for f in (self.root / "devlog").glob("*.md")))

    def test_pool_batch_shuffles_arms_reassesses_and_reports_tokens(self):
        r = Responder()
        seen = []

        def responder(req):
            if "POOL REASSESS" in (req.get("system") or ""):
                seen.append(req)
                return json.dumps({"weights": {"chat": 2}, "retire": [], "retest": [], "new": [], "why": "ok"})
            return r(req)
        api = FakeClaudeApi(responder, budget_usd=None, clock=self.clock.time)
        lp = self.loop(api, settings={"cases_per_batch": 4, "budget_s": 60, "rotating_pool": True})
        lp.ctl.play("app")
        self.assertEqual(lp.turn(), "batch_done")
        h = self.history()[-1]
        done = json.loads((self.root / "batches" / h["batch"] / "checkpoint.done.json").read_text())
        self.assertTrue(done["planned_by"].startswith("rotating pool"))
        self.assertEqual(len(done["items"]), 4)
        self.assertNotIn(("planner", al.models.role("next_batch_planner")["model"]), r.seen)   # no planner call
        self.assertFalse([it for it in done["items"] if it["case"]["id"] == "t-held"])
        for i, it in enumerate(done["items"]):
            got = [x["arm"] for x in done["rows"] if x["run"].startswith(f"{done['batch']}-{i:03d}")]
            self.assertEqual("".join(got), it["arm_order"])         # the arms ran in the drawn order
        self.assertTrue(all(x["simulated"] for x in done["rows"]))  # never the phones
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["model"], al.models.role("pool_reassess")["model"])
        self.assertEqual(al.models.ROLES["pool_reassess"]["model"], "claude-haiku-5-5")
        rr = done["pool_reassess"]
        self.assertEqual(rr["how"], "model")
        rep = (self.root / "reports" / f"report-{h['batch']}.md").read_text()
        tokens = rep.split("## Tokens and $")[1].split("##")[0]
        self.assertIn("Pool reassess:", tokens)
        self.assertIn(f"{rr['tokens_in']} tokens in", tokens)
        self.assertIn(f"batch seed {done['pool']['batch_seed']}", rep)
        log = tp._jsonl(self.root / "pool" / "draws.jsonl")
        self.assertEqual(tp.replay(log[-1]), (done["pool"]["ids"], done["pool"]["arm_orders"]))
        st = json.loads((self.root / "pool" / "state.json").read_text())
        self.assertEqual(st["weights"]["chat"], 2)
        self.assertTrue(st["seen"])
        # the inbox words: today's pool, and a reassess by hand
        lp.apply({"cmd": "pool", "do": "today"})
        lp.apply({"cmd": "steer", "by": "discord", "text": "reassess pool"})
        text = "".join(f.read_text() for f in (self.root / "devlog").glob("*.md"))
        self.assertIn("Today's pool", text)
        self.assertIn("pool reassessed", text)
        self.assertEqual(len(seen), 2)

    def test_reassess_code_only_when_model_off(self):
        api = FakeClaudeApi(Responder(), budget_usd=None, clock=self.clock.time)
        lp = self.loop(api, settings={"cases_per_batch": 2, "budget_s": 60, "rotating_pool": True,
                                      "pool_reassess_model": False})
        lp.ctl.play("app")
        lp.turn()
        h = self.history()[-1]
        done = json.loads((self.root / "batches" / h["batch"] / "checkpoint.done.json").read_text())
        self.assertEqual(done["pool_reassess"]["how"], "code")
        self.assertEqual(done["pool_reassess"]["tokens_in"], 0)
        rep = (self.root / "reports" / f"report-{h['batch']}.md").read_text()
        self.assertIn("code-only fallback", rep)


if __name__ == "__main__":
    unittest.main()
