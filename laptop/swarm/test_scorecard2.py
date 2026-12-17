"""Design step 15: scorecard v2 (3.9, D18, D19). Replay of a month of fixture agent_logs: the top pick per pooled
cell is the same for two seeds; nothing is "best" under 8 runs; held-out rows never reach a pick; rollback puts a
template set back. Switch off = today's scorecard. Temp folders and in-memory databases only; no network."""
import json
import random
import shutil
import sqlite3
import tempfile
import threading
import unittest
from collections import Counter
from pathlib import Path

import agent_hub as ah
import scorecard2 as sc2
from split import heldout

DAY = 86400.0
T0 = 1_765_000_000.0
HELD = {"code.func-h01", "code.func-h02", "reason.calc-h03"}
SELECT = {"code.func-s01"}

# (worker pool, model, kind, {arm: pass rate}, runs per arm)
CELLS = [
    (("P1", "P2", "P3", "P4"), "Qwen2.5-Coder-1.5B-Instruct-Q8_0", "coding", {"write-test-fix": 0.85, "write-run": 0.35}, 40),
    (("P5", "P6"), "gemma-2-2b-it-Q4_K_M", "reasoning", {"direct": 0.75, "think": 0.30}, 30),
    (("P7",), "Qwen2.5-3B-Instruct-Q4_K_M", "research", {"search-read-cite": 0.9, "snippets-cite": 0.2}, 5),
    (("P8",), "gemma-2-2b-it-Q8_0", "coding", {"write-test-fix": 1.0, "write-run": 0.5}, 0),  # filled per test
]


class Fixture:
    """A month of agent_logs as an export (one JSON line per log with its task record)."""

    def __init__(self, seed=7):
        self.rng = random.Random(seed)
        self.lines = []
        self.tid = 0

    def add(self, worker, model, kind, arm, passed, *, case=None, split="train", lane="real", log_lane=None,
            status="done", body_split=None, seconds=None, tokens=None, extra=None, at=None, state=None):
        self.tid += 1
        ex = dict(extra or {})
        if case:
            ex["case"] = case
        body = {"task": self.tid, "ok": True, "verified": passed, "status": status,
                "seconds": seconds if seconds is not None else round(self.rng.uniform(20, 160), 1),
                "tokens_out": tokens if tokens is not None else self.rng.randint(50, 500)}
        if body_split:
            body["split"] = body_split
        t = at if at is not None else T0 + self.rng.uniform(0, 30 * DAY)
        self.lines.append({
            "task": {"id": self.tid, "created": t, "updated": t, "type": kind, "prompt": f"job {self.tid}",
                     "state": state or ("done" if status == "done" else status), "worker": worker, "model": model,
                     "template": arm, "verified": int(passed), "extra": ex, "lane": lane, "split": split},
            "log": {"task": self.tid, "worker": worker, "type": kind, "model": model, "template": arm,
                    "gen_tokens": body["tokens_out"], "seconds": body["seconds"], "ok": 1, "verified": int(passed),
                    "at": t, "raw": body, "lane": log_lane if log_lane is not None else lane}})
        return self.tid

    def cell(self, workers, model, kind, rates, runs):
        for arm, p in rates.items():
            k = round(p * runs)
            outcomes = [True] * k + [False] * (runs - k)
            self.rng.shuffle(outcomes)
            for i, ok in enumerate(outcomes):
                self.add(workers[i % len(workers)], model, kind, arm, ok)

    def write(self, path: Path) -> Path:
        path.write_text("\n".join(json.dumps(x) for x in self.lines) + "\n", encoding="utf-8")
        return path


def month(fx: Fixture, heldout_rows=True) -> Fixture:
    for c in CELLS[:3]:
        fx.cell(*c)
    if heldout_rows:
        # 200 held-out runs where the worse train arm always passes: if any reached a pick, the coding pick flips
        for i in range(200):
            w = ("P1", "P2", "P3", "P4")[i % 4]
            m, k = CELLS[0][1], "coding"
            mode = i % 5
            if mode == 0:    # listed in heldout.ids, record says train, body says train: the ids file wins
                fx.add(w, m, k, "write-run", True, case="code.func-h01", body_split="train")
            elif mode == 1:  # stored split heldout
                fx.add(w, m, k, "write-run", True, split="heldout")
            elif mode == 2:  # task lane heldout
                fx.add(w, m, k, "write-run", True, lane="heldout")
            elif mode == 3:  # log lane heldout only
                fx.add(w, m, k, "write-run", True, log_lane="heldout")
            else:            # a held-out mark in the hub's own extra
                fx.add(w, m, k, "write-run", True, extra={"case": "x-1", "split": "heldout"})
        # a cell seen only on held-out
        for i in range(20):
            fx.add("P8", "gemma-2-2b-it-Q8_0", "reasoning", "think", True, case="reason.calc-h03")
    return fx


def guard():
    return heldout.Guard(held=HELD, select=SELECT, texts=[])


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="geeg-sc2-"))
        self.split_of = sc2.default_split(guard())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def replay(self, fx, seed=0, **kw):
        return sc2.replay(fx.write(self.tmp / f"logs-{seed}-{id(fx)}.jsonl"), seed=seed, split_of=self.split_of, **kw)


class Replay(Base):
    def test_top_pick_per_cell_stable_across_two_seeds(self):
        fx = month(Fixture())
        a, b = self.replay(fx, seed=1), self.replay(fx, seed=2)
        self.assertEqual({c: p["best"] for c, p in a.items()}, {c: p["best"] for c, p in b.items()})
        coding = sc2.cell_of("P1", CELLS[0][1], "coding")
        reasoning = sc2.cell_of("P5", CELLS[1][1], "reasoning")
        self.assertEqual(a[coding]["best"], "write-test-fix")
        self.assertEqual(a[reasoning]["best"], "direct")
        # and across more seeds and a different month draw
        fx2 = month(Fixture(seed=99))
        for s in (3, 4, 5):
            self.assertEqual({c: p["best"] for c, p in self.replay(fx2, seed=s).items()},
                             {c: p["best"] for c, p in a.items()})

    def test_nothing_best_under_8_runs(self):
        fx = month(Fixture())
        out = self.replay(fx, seed=1)
        research = sc2.cell_of("P7", CELLS[2][1], "research")
        self.assertIsNone(out[research]["best"])  # 5 runs per arm, even at 90 percent
        for p in out.values():
            if p["best"]:
                self.assertGreaterEqual(p["runs"][p["best"]], sc2.MIN_N)
        # 7 straight passes lose to an arm with 8 runs at 50 percent: the 7-run arm cannot be best
        fx = Fixture()
        for i in range(7):
            fx.add("P8", "gemma-2-2b-it-Q8_0", "coding", "write-test-fix", True)
        for i in range(8):
            fx.add("P8", "gemma-2-2b-it-Q8_0", "coding", "write-run", i % 2 == 0)
        cell = sc2.cell_of("P8", "gemma-2-2b-it-Q8_0", "coding")
        for s in (1, 2):
            self.assertEqual(self.replay(fx, seed=s)[cell]["best"], "write-run")
        fx.add("P8", "gemma-2-2b-it-Q8_0", "coding", "write-test-fix", True)  # the 8th run: now it may win
        self.assertEqual(self.replay(fx, seed=1)[cell]["best"], "write-test-fix")
        # and the unit rule itself
        st = {"a": {"n": 7, "pass": 7, "fail": 0, "util": 1.0}}
        self.assertEqual(sc2.best(st), (None, 0.0))

    def test_heldout_rows_never_reach_a_pick(self):
        with_held = self.replay(month(Fixture()), seed=1)
        without = self.replay(month(Fixture(), heldout_rows=False), seed=1)
        self.assertEqual(with_held, without)  # same picks, same run counts: not one held-out row counted
        self.assertNotIn(sc2.cell_of("P8", "gemma-2-2b-it-Q8_0", "reasoning"), with_held)
        # the fixture would flip the pick if the guard let those rows in
        leaky = lambda task: "train"  # noqa: E731
        fx = month(Fixture())
        for x in fx.lines:
            x["task"]["lane"] = x["log"]["lane"] = "real"
        flipped = sc2.replay(fx.write(self.tmp / "leak.jsonl"), seed=1, split_of=leaky)
        coding = sc2.cell_of("P1", CELLS[0][1], "coding")
        self.assertEqual(flipped[coding]["best"], "write-run")
        self.assertEqual(with_held[coding]["best"], "write-test-fix")

    def test_heldout_id_added_later_is_still_kept_out(self):
        fx = Fixture()
        for i in range(10):
            fx.add("P1", "m-Q8_0", "coding", "write-run", True, case=f"late-{i}")
        path = fx.write(self.tmp / "late.jsonl")
        self.assertTrue(sc2.replay(path, split_of=self.split_of))
        g = heldout.Guard(held={f"late-{i}" for i in range(10)}, select=set(), texts=[])
        self.assertEqual(sc2.replay(path, split_of=sc2.default_split(g)), {})

    def test_select_rows_steer_picks_but_not_the_view(self):
        fx = Fixture()
        for i in range(10):
            fx.add("P1", "m-Q8_0", "coding", "write-run", True, case="code.func-s01")
        db = sqlite3.connect(":memory:")
        sc2.load_export(fx.write(self.tmp / "sel.jsonl"), db)
        s = sc2.Scorecard(db, split_of=self.split_of)
        self.assertEqual(s.picks()[sc2.cell_of("P1", "m-Q8_0", "coding")]["best"], "write-run")
        self.assertEqual(s.view(), [])

    def test_last_month_window(self):
        fx = month(Fixture(), heldout_rows=False)
        fx.add("P1", CELLS[0][1], "coding", "write-run", True, at=T0 - 60 * DAY)  # older than a month
        a = self.replay(fx, seed=1, days=30, now=T0 + 30 * DAY)
        b = self.replay(month(Fixture(), heldout_rows=False), seed=1)
        self.assertEqual(a, b)


    def test_export_from_a_database_replays_like_the_fixture(self):
        fx = month(Fixture())
        src = self.tmp / "fx.jsonl"
        db = sqlite3.connect(":memory:")
        sc2.load_export(fx.write(src), db)                                      # a coordinator-like database
        out = self.tmp / "export.jsonl"
        n = sc2.export(db, out, days=30, now=T0 + 30 * DAY)
        self.assertEqual(n, len(fx.lines))
        self.assertEqual(sc2.replay(out, seed=1, split_of=self.split_of), self.replay(fx, seed=1))
        self.assertEqual(sc2.export(db, self.tmp / "none.jsonl", days=1, now=T0 + 90 * DAY), 0)


class CellsAndUtility(Base):
    def test_quant_and_cells_pool_soc_classes(self):
        self.assertEqual(sc2.quant_of("Qwen2.5-Coder-3B-Instruct-abliterated-Q4_K_M"),
                         ("qwen2.5-coder-3b-instruct-abliterated", "q4_k_m"))
        self.assertEqual(sc2.quant_of("qwen2.5-coder-1.5b-q8"), ("qwen2.5-coder-1.5b", "q8"))
        self.assertEqual(sc2.quant_of("gemma-2-2b-it-Q8_0")[1], "q8_0")
        self.assertEqual(sc2.quant_of("mystery")[1], "?")
        m = "gemma-2-2b-it-Q8_0"
        self.assertEqual(sc2.cell_of("P1", m, "coding"), sc2.cell_of("P4", m, "coding"))
        self.assertEqual(sc2.cell_of("P5", m, "coding"), sc2.cell_of("P6", m, "coding"))
        self.assertEqual(sc2.cell_of("P7", m, "coding"), sc2.cell_of("P8", m, "coding"))
        self.assertNotEqual(sc2.cell_of("P4", m, "coding"), sc2.cell_of("P5", m, "coding"))
        self.assertNotEqual(sc2.cell_of("P1", m, "coding"), sc2.cell_of("P1", "gemma-2-2b-it-Q4_K_M", "coding"))

    def test_utility_formula(self):
        self.assertAlmostEqual(sc2.utility(True, 0, 0, 400, 1), 1.0)
        self.assertAlmostEqual(sc2.utility(False, 180, 400, 400, 1), 0.0)
        self.assertAlmostEqual(sc2.utility(True, 90, 400, 400, 2), 0.5 + 0.125 + 0.125)
        self.assertAlmostEqual(sc2.utility(True, 90, 400, 400, 2, timeout=True), 0.375)
        self.assertAlmostEqual(sc2.utility(True, 999, 99999, 400, 1), 0.5)  # clamped

    def test_preempted_and_memguard_left_out_and_budget_from_hub_record(self):
        fx = Fixture()
        fx.add("P1", "m-Q8_0", "coding", "write-run", True, status="preempted")
        fx.add("P1", "m-Q8_0", "coding", "write-run", True, status="memguard")
        fx.add("P1", "m-Q8_0", "coding", "write-run", True, state="preempted")
        fx.add("P1", "m-Q8_0", "coding", "write-run", True, seconds=90, tokens=400,
               extra={"sampling": {"max_tokens": 400}, "pipeline": {"k": 2}})
        db = sqlite3.connect(":memory:")
        sc2.load_export(Path(fx.write(self.tmp / "x.jsonl")), db)
        rows = sc2.read_rows(db, sc2.default_split(guard()))
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(rows[0]["utility"], 0.75)

    def test_rows_without_a_task_record_are_left_out(self):
        db = sqlite3.connect(":memory:")
        fx = Fixture()
        fx.add("P1", "m-Q8_0", "coding", "write-run", True)
        fx.lines[0]["task"] = {}
        sc2.load_export(fx.write(self.tmp / "y.jsonl"), db)
        self.assertEqual(sc2.read_rows(db, sc2.default_split(guard())), [])


class Arms(unittest.TestCase):
    def test_at_most_two_arms_per_kind_and_the_queue_moves(self):
        opts = ["a", "b", "c", "d"]
        self.assertEqual(sc2.active_arms("coding", opts, {}), ["a", "b"])
        pooled = {"coding": {"a": {"n": 20, "pass": 10, "util_sum": 10.0}, "b": {"n": 16, "pass": 4, "util_sum": 4.0}}}
        self.assertEqual(sc2.active_arms("coding", opts, pooled), ["a", "c"])  # b had its turn
        pooled["coding"]["c"] = {"n": 16, "pass": 15, "util_sum": 14.0}
        self.assertEqual(sc2.active_arms("coding", opts, pooled), ["c", "d"])  # c won; d's turn
        pooled["coding"]["d"] = {"n": 16, "pass": 1, "util_sum": 1.0}
        self.assertEqual(sc2.active_arms("coding", opts, pooled), ["c", "a"])  # all tried: runner-up stays
        self.assertEqual(sc2.active_arms("coding", ["x", "y"], pooled), ["x", "y"])

    def test_tie_within_005_broken_by_utility(self):
        class R:
            def betavariate(self, a, b):
                return {3: 0.70, 4: 0.68}[a]
        arms = {"slow": {"n": 4, "pass": 2, "fail": 2, "util": 0.3}, "fast": {"n": 5, "pass": 3, "fail": 2, "util": 0.6}}
        self.assertEqual(sc2.draw(arms, R(), ["slow", "fast"]), "fast")


def make_hub(tmp: Path):
    db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
    db.row_factory = sqlite3.Row
    ws = [{"id": f"P{i}", "token": f"tok-P{i}-" + "x" * 20, "model": "gemma-2-2b-it-Q8_0"} for i in range(1, 9)]
    hub = ah.AgentHub(db, threading.RLock(), lambda: ws, archive=None, rng=lambda: 0.99, guard=guard(), rest_s=0)
    db.execute("CREATE TABLE IF NOT EXISTS template_hints (id INTEGER PRIMARY KEY AUTOINCREMENT, ttype TEXT, "
               "text TEXT, model TEXT, task INTEGER, at REAL, active INTEGER DEFAULT 1)")
    return hub, db


def log_run(hub, db, worker, kind, tpl, passed, model="gemma-2-2b-it-Q8_0", extra=None, split="train", seconds=60):
    tid = db.execute("INSERT INTO agent_tasks (created, updated, type, prompt, state, worker, model, template, extra, "
                     "lane, split) VALUES (0,0,?,?,'done',?,?,?,?,'real',?)",
                     (kind, "p", worker, model, tpl, json.dumps(extra or {}), split)).lastrowid
    db.execute("INSERT INTO agent_logs (task, worker, type, model, template, gen_tokens, seconds, ok, verified, at, "
               "raw, lane) VALUES (?,?,?,?,?,100,?,1,?,?,?,'real')",
               (tid, worker, kind, model, tpl, seconds, int(passed), T0, json.dumps({"status": "done"})))
    return tid


class HubSwitch(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="geeg-sc2hub-"))
        self.hub, self.db = make_hub(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_switch_off_by_default_keeps_todays_scorecard(self):
        self.assertEqual(self.hub.settings()["scorecard_ts"], "off")
        for i in range(3):
            log_run(self.hub, self.db, "P1", "coding", "write-run", True, seconds=30)
            log_run(self.hub, self.db, "P1", "coding", "write-test-fix", i == 0, seconds=30)
        rows = self.hub.scorecard()
        self.assertEqual(set(rows[0]), {"worker", "type", "model", "template", "runs", "verified_rate", "ok_rate",
                                        "gen_tps", "seconds", "max_cpu_c"})
        # today's rule: best rate after 3 runs wins at once (no minimum of 8); rng 0.99 never explores
        self.assertEqual(self.hub.choose_template("P1", "coding", "gemma-2-2b-it-Q8_0"), "write-run")
        self.assertFalse(self.db.execute("SELECT 1 FROM sqlite_master WHERE name='template_versions'").fetchone())

    def test_switch_on_uses_pooled_cells_two_arms_and_a_train_only_view(self):
        self.hub.settings({"command": "scorecard.ts on"})
        self.assertEqual(self.hub.switch("scorecard_ts"), "on")
        for i in range(3):  # two teacher hints: four options for coding
            self.db.execute("INSERT INTO template_hints (ttype, text, model, task, at) VALUES ('coding', ?, 'm', 1, 0)",
                            (f"tip {i}",))
        self.db.execute("UPDATE template_hints SET active=0 WHERE id=1")
        self.assertEqual(len(ah.TEMPLATES["coding"] + list(self.hub.hints("coding"))), 4)
        self.hub.sc2.rng = random.Random(3)
        picked = Counter(self.hub.choose_template(f"P{1 + i % 4}", "coding", "gemma-2-2b-it-Q8_0") for i in range(200))
        self.assertEqual(set(picked), {"write-test-fix", "write-run"})  # at most 2 arms at once
        for i in range(10):
            log_run(self.hub, self.db, ("P1", "P3")[i % 2], "coding", "write-test-fix", True)
            log_run(self.hub, self.db, "P2", "coding", "write-run", i < 3)
            log_run(self.hub, self.db, "P4", "coding", "write-run", True, extra={"case": "code.func-h02"})
            log_run(self.hub, self.db, "P4", "coding", "write-run", True, extra={"case": "code.func-s01"})
        view = self.hub.scorecard()
        cell = sc2.cell_of("P1", "gemma-2-2b-it-Q8_0", "coding")
        self.assertEqual({r["cell"] for r in view}, {cell})  # P1 to P4 pooled
        by = {r["template"]: r for r in view}
        self.assertEqual(by["write-run"]["runs"], 10)          # held-out and select rows not in the view
        self.assertEqual(by["write-test-fix"]["phones"], {"P1": 5, "P3": 5})
        self.assertTrue(by["write-test-fix"]["best"])
        self.assertIsNone(self.hub.sc2.view()[0].get("prompt"))
        # write-test-fix with 10 runs at 100 percent nearly always wins the draw; select rows count for picks
        self.assertEqual(self.hub.sc2.picks()[cell]["runs"], {"write-run": 20, "write-test-fix": 10})
        picked = Counter(self.hub.choose_template("P2", "coding", "gemma-2-2b-it-Q8_0") for _ in range(100))
        self.assertGreater(picked["write-test-fix"], 70)


class ArchiveRollback(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="geeg-sc2rb-"))
        self.hub, self.db = make_hub(self.tmp)
        self.hub.settings({"scorecard_ts": "on"})
        self.db.executescript("CREATE TABLE IF NOT EXISTS lessons_v2 (id TEXT PRIMARY KEY, kind TEXT, family TEXT, "
                              "state TEXT, norm TEXT, doc TEXT NOT NULL, UNIQUE (kind, family, norm));")
        for lid, st in (("L-0001", "trial"), ("L-0002", "proven")):
            self.db.execute("INSERT INTO lessons_v2 VALUES (?,?,?,?,?,?)",
                            (lid, "coding", "qwen", st, lid, json.dumps({"id": lid, "state": st})))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_rollback_restores_a_template_set(self):
        sc = self.hub.sc2
        self.db.execute("INSERT INTO template_hints (ttype, text, model, task, at) VALUES ('coding','Check edge cases','m',1,0)")
        for i in range(10):
            log_run(self.hub, self.db, "P1", "coding", "write-test-fix", True)
            log_run(self.hub, self.db, "P1", "coding", "write-run", i < 2)
        v1 = sc.archive("first")
        self.assertEqual(sc.archive("again"), v1)  # unchanged set: no new version
        set1 = sc.version(v1)
        cell = sc2.cell_of("P1", "gemma-2-2b-it-Q8_0", "coding")
        self.assertEqual(set1["templates"]["picks"][cell], "write-test-fix")
        self.assertLessEqual(max(len(a) for a in set1["templates"]["active"].values()), 2)
        # the world moves on: a new hint replaces the old, write-run wins a lot, a lesson is retired
        self.db.execute("UPDATE template_hints SET active=0")
        self.db.execute("INSERT INTO template_hints (ttype, text, model, task, at) VALUES ('coding','Skip tests','m',2,0)")
        for i in range(20):
            log_run(self.hub, self.db, "P2", "coding", "write-run", True)
            log_run(self.hub, self.db, "P2", "coding", "write-test-fix", False)
        self.db.execute("UPDATE lessons_v2 SET state='retired', doc=? WHERE id='L-0002'",
                        (json.dumps({"id": "L-0002", "state": "retired"}),))
        v2 = sc.archive("second")
        self.assertGreater(v2, v1)
        self.assertEqual(sc.version(v2)["templates"]["picks"][cell], "write-run")
        # one command puts v1 back
        v3 = sc.rollback(v1)
        self.assertGreater(v3, v2)
        active = lambda v: [(h["id"], h["text"]) for h in sc.version(v)["templates"]["hints"] if h["active"]]  # noqa: E731
        self.assertEqual(active(v3), active(v1))  # hints added after v1 stay, switched off (nothing is deleted)
        self.assertEqual(dict(self.db.execute("SELECT id, active FROM template_hints").fetchall()), {1: 1, 2: 0})
        self.assertEqual(sc.pins(), set1["templates"]["picks"])
        self.assertEqual(self.hub.choose_template("P3", "coding", "gemma-2-2b-it-Q8_0"), "write-test-fix")
        self.assertEqual(sc.lesson_set(), set1["lessons"])
        self.assertEqual(json.loads(self.db.execute("SELECT doc FROM lessons_v2 WHERE id='L-0002'").fetchone()[0])["state"],
                         "proven")
        self.assertIn("rollback to", sc.versions()[0]["note"])
        # a rollback is itself archived, so rolling back to v2 works the same way
        sc.rollback(v2)
        self.assertEqual(dict(self.db.execute("SELECT id, active FROM template_hints").fetchall()), {1: 0, 2: 1})
        self.assertEqual(sc.pins()[cell], "write-run")
        self.assertEqual(sc.unpin(), 1)
        self.assertEqual(sc.pins(), {})
        with self.assertRaises(ValueError):
            sc.rollback(999)

    def test_rollback_readds_a_deleted_hint_and_cli(self):
        sc = self.hub.sc2
        self.db.execute("INSERT INTO template_hints (ttype, text, model, task, at) VALUES ('coding','Keep it short','m',1,0)")
        v1 = sc.archive("with hint")
        self.db.execute("DELETE FROM template_hints")
        sc.rollback(v1)
        self.assertEqual([tuple(r) for r in self.db.execute("SELECT id, text, active FROM template_hints")],
                         [(1, "Keep it short", 1)])
        # the command line against a database file
        path = self.tmp / "swarm.db"
        disk = sqlite3.connect(str(path))
        disk.executescript("CREATE TABLE agent_tasks (id INTEGER PRIMARY KEY, type TEXT, extra TEXT, lane TEXT, "
                           "split TEXT, state TEXT, prompt TEXT); CREATE TABLE agent_logs (id INTEGER PRIMARY KEY, "
                           "task INTEGER, worker TEXT, type TEXT, model TEXT, template TEXT, gen_tokens INTEGER, "
                           "seconds REAL, verified INTEGER, raw TEXT, lane TEXT, at REAL);")
        disk.close()
        import contextlib, io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(sc2.main(["archive", "--db", str(path), "--note", "t"]), 0)
            self.assertEqual(sc2.main(["rollback", "1", "--db", str(path)]), 0)
            self.assertEqual(sc2.main(["versions", "--db", str(path)]), 0)
        self.assertIn('"pins": {}', out.getvalue())  # nothing had changed: the same version, no new row


if __name__ == "__main__":
    unittest.main()
