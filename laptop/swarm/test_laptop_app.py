import json
import random
import sqlite3
import os
import shutil
import tempfile
import threading
import time
import json
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import coordinator as c
import laptop_app as a
from learner import Learner, model_key, model_size_b

TOKEN = "s" * 32
PHONE = "p" * 32
NOW = 1_000_000.0

WORKERS = [
    {"id": "L1", "serial": None, "ip": "127.0.0.1", "port": 8091, "token": None, "ram_gb": 16,
     "model": "Huihui-Qwen3.5-9B-abliterated.Q4_K_M.gguf"},
    {"id": "P1", "serial": "e06ed785", "ip": "10.0.0.1", "port": 8092, "token": "t1", "ram_gb": 8,
     "model": "Huihui-Qwen3.5-2B-abliterated.Q8_0.gguf"},
    {"id": "P5", "serial": "ZD222MQC7Z", "ip": "10.0.0.5", "port": 8092, "token": "t5", "ram_gb": 4,
     "model": "Huihui-Qwen3.5-2B-abliterated.Q4_K_M.gguf"},
    {"id": "P9", "serial": "x", "ip": "10.0.0.9", "port": 8092, "token": "t9", "ram_gb": 4,
     "model": "Huihui-Qwen3.5-0.8B-abliterated.Q8_0.gguf"},
]


def fresh(workers=WORKERS):
    d = tempfile.mkdtemp()
    s = c.Store(Path(d) / "swarm.db")
    for w in workers:
        s.upsert_worker(w)
        s.mark_seen(w["id"], True, now=time.time())
    return s, Learner(s.db, s.lock, random.Random(1))


class FakeFetch:
    """Answers like llama-server. `script` maps worker id -> function(body) -> text (or raises)."""

    def __init__(self, script=None, tps=None):
        self.script, self.tps, self.calls = script or {}, tps or {}, []

    def __call__(self, url, token, body=None, timeout=5):
        wid = {f"http://{w['ip']}:{w['port']}": w["id"] for w in WORKERS}[url.rsplit("/v1", 1)[0].rsplit("/health", 1)[0]]
        if body is None:
            return {"status": "ok"}
        self.calls.append((wid, body))
        fn = self.script.get(wid, lambda b: "answer from " + wid)
        text = fn(body)
        return {"choices": [{"message": {"content": text}}],
                "timings": {"prompt_per_second": 50.0, "predicted_per_second": self.tps.get(wid, 5.0)}}


def drain(disp, jobs=None, rounds=40):
    for _ in range(rounds):
        for th in disp.tick():
            th.join()
        if jobs:
            jobs.tick()


class LearnerTest(unittest.TestCase):
    def test_model_size_and_key(self):
        self.assertEqual(model_size_b("Huihui-Qwen3.5-2B-abliterated.Q8_0.gguf"), 2.0)
        self.assertEqual(model_size_b("Huihui-Qwen3.5-0.8B-abliterated.Q8_0.gguf"), 0.8)
        self.assertEqual(model_size_b("Huihui-Qwen3.5-27B-abliterated.Q3_K_M"), 27.0)
        self.assertEqual(model_size_b(None), 0.0)
        self.assertEqual(model_key(r"C:\Models\library\x-4B.Q4_K_M.gguf"), "x-4B.Q4_K_M")

    def test_capability_filter_keeps_small_models_off_big_work(self):
        s, l = fresh()
        ws = s.workers(with_token=True)
        for _ in range(20):
            w = l.pick({"request": {"kind": "CODE_OR_BUILD", "prompt": "x"}}, ws)
            self.assertEqual(w["id"], "L1")
        phones = [w for w in ws if w["id"] != "L1"]
        # nothing fits: the largest model left, unless strict
        self.assertIn(l.pick({"request": {"kind": "CODE_OR_BUILD", "prompt": "x"}}, phones)["id"], {"P1", "P5"})
        self.assertIsNone(l.pick({"request": {"kind": "CODE_OR_BUILD", "prompt": "x", "strict": True}}, phones))

    def test_learns_quality_per_kind(self):
        s, l = fresh()
        ws = [w for w in s.workers(with_token=True) if w["id"] in ("P1", "P5")]
        for _ in range(30):
            l.record_quality("extract", ws[0]["model"], False)
            l.record_quality("extract", ws[1]["model"], True)
        picks = [l.pick({"request": {"kind": "extract", "prompt": "x"}}, ws)["id"] for _ in range(50)]
        self.assertGreater(picks.count("P5"), 45)
        # other kinds are untouched
        self.assertEqual(l.quality("summarize", ws[0]["model"]), (0.0, 0.0))

    def test_speed_ewma_and_heat(self):
        s, l = fresh()
        l.record_speed("P1", "m-2B", {"prompt_per_second": 10, "predicted_per_second": 4})
        l.record_speed("P1", "m-2B", {"prompt_per_second": 20, "predicted_per_second": 8})
        sp = l.speed("P1", "m-2B")
        self.assertAlmostEqual(sp["tg_tps"], 0.7 * 4 + 0.3 * 8)
        self.assertEqual(sp["n"], 2)
        w = {"id": "P1", "model": "m-2B"}
        cool = l.expected_seconds(w, {"prompt": "x", "max_tokens": 100})
        l.record_temp("P1", "m-2B", 85)
        self.assertAlmostEqual(l.expected_seconds(w, {"prompt": "x", "max_tokens": 100}), cool * 1.5)
        self.assertFalse(l.too_hot(w))
        l.record_temp("P1", "m-2B", 95)
        self.assertTrue(l.too_hot(w))
        self.assertIsNone(l.pick({"request": {"kind": "chat", "prompt": "x"}}, [w]))

    def test_faster_worker_wins_when_quality_equal(self):
        s, l = fresh()
        ws = [w for w in s.workers(with_token=True) if w["id"] in ("P1", "P5")]
        l.record_speed("P1", ws[0]["model"], {"prompt_per_second": 20, "predicted_per_second": 2})
        l.record_speed("P5", ws[1]["model"], {"prompt_per_second": 30, "predicted_per_second": 9})
        for m in (ws[0]["model"], ws[1]["model"]):
            for _ in range(200):
                l.record_quality("draft", m, True)
        picks = [l.pick({"request": {"kind": "draft", "prompt": "x", "max_tokens": 300}}, ws)["id"] for _ in range(30)]
        self.assertGreater(picks.count("P5"), 25)

    def test_seed_bench_from_results(self):
        if not (Path(__file__).parent / "results" / "bench-raw.jsonl").exists():
            self.skipTest("the benchmark results stay on the laptop; an archive for a phone leaves them out")
        s, l = fresh()
        n = l.seed_bench(Path(__file__).parent / "results" / "bench-raw.jsonl")
        self.assertGreater(n, 0)
        sp = l.speed("P5", "Huihui-Qwen3.5-2B-abliterated.Q4_K_M")
        rows = [json.loads(x) for x in (Path(__file__).parent / "results" / "bench-raw.jsonl").read_text().splitlines()]
        best = max(r["tg64_tps"] for r in rows if r["id"] == "P5" and r.get("tg64_tps")
                   and r["model"] == "Huihui-Qwen3.5-2B-abliterated.Q4_K_M.gguf")
        self.assertAlmostEqual(sp["tg_tps"], best)
        self.assertEqual(sp["n"], 0)


class ProcessLeakTest(unittest.TestCase):
    """Bake-off Dec 16: the 9B appended a made-up "Task Completion / Core Learning / Memory Snippet" block."""

    def test_the_block_is_cut_off_an_answer_and_plain_text_is_kept(self):
        a1 = ("The sky is blue because of Rayleigh scattering.\n\n*Task: Explain why the sky is blue.*\n*Core Learning:* Rayleigh."
              "\n*Memory Snippet:* x\n*Context:* y\n*Tag:* Today.")
        a2 = ("Here you go: loop.\n\n***\n\n*Task Completion:* A loop.\n*Identify Core Learning:* The user needs.\n"
              "*Create Memory Snippet:* z\n*Link to Context:* w\n*Review & Tag:* v")
        self.assertEqual(a.strip_process(a1), "The sky is blue because of Rayleigh scattering.")
        self.assertEqual(a.strip_process(a2), "Here you go: loop.")
        for keep in ("Task: buy milk. Core learning is fine.", "Steps:\n1. Task: boil water.\n2. Add pasta."):
            self.assertEqual(a.strip_process(keep), keep)

    def test_a_process_lesson_never_reaches_the_system_prompt(self):
        self.assertTrue(a.PROCESS_NOTE.search("After Task: complete the task, identify core learning, create a memory snippet"))
        self.assertFalse(a.PROCESS_NOTE.search("Answer in one line when asked for a fact"))


class DispatchAndJobsTest(unittest.TestCase):
    def test_dispatcher_records_speed_and_quality(self):
        s, l = fresh()
        f = FakeFetch(tps={"L1": 12.0})
        d = a.LearningDispatcher(s, l, fetch=f)
        tid = s.add_task({"prompt": "write code", "kind": "CODE_OR_BUILD"})
        drain(d)
        t = s.get(tid)
        self.assertEqual((t["state"], t["worker"]), ("completed", "L1"))
        self.assertEqual(l.quality("CODE_OR_BUILD", WORKERS[0]["model"]), (0.5, 0.0))
        self.assertEqual(l.speed("L1", WORKERS[0]["model"])["tg_tps"], 12.0)

    def test_with_the_laptop_model_off_its_work_is_simulated_by_claude(self):
        import os, chat
        s, l = fresh()
        f = FakeFetch()
        d = a.LearningDispatcher(s, l, fetch=f)
        asked = []

        class Helm:
            def ready(self):
                return True

            def complete(self, msgs, max_tokens, where="job", effort="low", model=None):
                asked.append((msgs[0]["content"], max_tokens, model))
                return {"text": "sim answer", "model": "claude-haiku", "usage": {}}
        d.helm = Helm()
        os.environ["GEEG_L1_OFF"] = "1"
        self.addCleanup(os.environ.pop, "GEEG_L1_OFF", None)
        tid = s.add_task({"prompt": "write code", "kind": "CODE_OR_BUILD", "max_tokens": 900})
        drain(d)
        t = s.get(tid)
        self.assertEqual((t["state"], t["worker"]), ("completed", "L1"))
        r = json.loads(t["result"])
        self.assertTrue(r["simulated"])
        self.assertIn("simulated", r["model"])
        self.assertEqual(asked[0][1:], (400, a.SIM_MODEL))                    # the 9B's limits, the stand-in model
        self.assertIn("standing in", asked[0][0])
        self.assertFalse(any(c[0] == "L1" for c in getattr(f, "calls", []) if isinstance(c, tuple)))
        g = chat.Gate()
        g.off = a.l1_off
        with self.assertRaises(chat.Busy):                                   # nothing reaches the model itself
            g.acquire()
        self.assertIsNone(a.ask_l1(s, f)("p", {}))

    def test_failure_is_learned_and_retried_elsewhere_by_score(self):
        s, l = fresh([WORKERS[1]])
        def boom(b):
            raise OSError("down")
        d = a.LearningDispatcher(s, l, fetch=FakeFetch({"P1": boom}), backoff_s=0)
        tid = s.add_task({"prompt": "hi", "kind": "chat"}, max_attempts=2)
        drain(d)
        self.assertEqual(s.get(tid)["state"], "failed")
        self.assertEqual(l.quality("chat", WORKERS[1]["model"]), (0.0, 1.0))

    def test_avoid_list_is_honoured(self):
        s, l = fresh()
        d = a.LearningDispatcher(s, l, fetch=FakeFetch())
        tid = s.add_task({"prompt": "x", "kind": "CODE_OR_BUILD", "avoid": ["L1"]})
        drain(d)
        self.assertNotEqual(s.get(tid)["worker"], "L1")

    def test_job_plan_parts_check_merge(self):
        s, l = fresh()
        def l1(b):
            p = b["messages"][-1]["content"]
            if p.startswith("Split this job"):
                return 'Sure: ["angle one", "angle two", "angle three"]'
            if p.startswith("Combine"):
                return "MERGED " + str(p.count("Part "))
            if p.startswith("You check"):
                return "PASS fine"
            return "part answer L1"
        def checker(b):
            p = b["messages"][-1]["content"]
            return "PASS ok" if p.startswith("You check") else "part answer"
        f = FakeFetch({"L1": l1, "P1": checker, "P5": checker, "P9": checker})
        d = a.LearningDispatcher(s, l, fetch=f)
        jobs = a.Jobs(s, l)
        jid = jobs.add("research home batteries", kind="research")
        drain(d, jobs)
        j = jobs.get(jid)
        self.assertEqual(j["state"], "done")
        self.assertEqual(j["result"], "MERGED 3")
        self.assertEqual([p["verdict"] for p in j["parts"]], ["pass"] * 3)
        # a checker never checks its own work
        for p in j["parts"]:
            self.assertNotEqual(s.get(p["task_id"])["worker"], s.get(p["check_task"])["worker"])
        self.assertGreater(sum(r["ok"] for r in l.table()["quality"] if r["kind"] == "research"), 0)

    def test_failed_check_redoes_once_then_fails_part(self):
        s, l = fresh([WORKERS[1], WORKERS[2]])
        def strict(b):
            p = b["messages"][-1]["content"]
            return "FAIL wrong" if p.startswith("You check") else ("MERGED" if p.startswith("Combine") else "bad answer")
        l.knobs = {"fail_fast": 0}                     # the old cascade: once more elsewhere, then give up
        d = a.LearningDispatcher(s, l, fetch=FakeFetch({"P1": strict, "P5": strict}))
        jobs = a.Jobs(s, l)
        jid = jobs.add("g", parts=["only part"], kind="draft")
        drain(d, jobs, 60)
        j = jobs.get(jid)
        self.assertEqual((j["state"], j["error"]), ("failed", "every part failed"))
        self.assertEqual(j["parts"][0]["redo"], 1)
        self.assertEqual(sum(r["bad"] for r in l.table()["quality"] if r["kind"] == "draft"), 2.0)

    def test_plan_gives_each_part_a_kind_and_an_order_and_the_merge_goes_to_the_biggest(self):
        s, l = fresh()
        seen = []
        plan = json.dumps([{"instruction": "pull the prices", "kind": "extract", "depends_on": []},
                           {"instruction": "write the comparison", "kind": "draft", "depends_on": [1]},
                           {"instruction": 7}, "loose string part"])

        def any_worker(wid):
            def fn(b):
                p = b["messages"][-1]["content"]
                seen.append((wid, p[:40], b.get("response_format", {}).get("json_schema", {}).get("name")))
                if p.startswith("Split this job"):
                    return plan
                if p.startswith("You check"):
                    return '{"verdict": "pass", "reason": "ok"}'
                return "MERGED" if p.startswith("Combine") else f"answer from {wid}."
            return fn
        d = a.LearningDispatcher(s, l, fetch=FakeFetch({w["id"]: any_worker(w["id"]) for w in WORKERS}))
        jobs = a.Jobs(s, l)
        jid = jobs.add("compare batteries", kind="research")
        drain(d, jobs, 80)
        j = jobs.get(jid)
        self.assertEqual((j["state"], j["result"]), ("done", "MERGED"))
        self.assertEqual([p["kind"] for p in j["parts"]], ["extract", "draft", "research"])   # the bad item is dropped
        big = max(WORKERS, key=lambda w: a.model_size_b(w["model"]))["id"]
        self.assertEqual(s.get(j["plan_task"])["worker"], big)
        self.assertEqual(s.get(j["merge_task"])["worker"], big)
        # part 2 waited for part 1 and got its result
        first = s.get(j["parts"][0]["task_id"])
        second = s.get(j["parts"][1]["task_id"])
        self.assertGreaterEqual(second["created"], first["updated"] - 1)
        self.assertIn("Results from earlier parts", second["request"]["prompt"])
        self.assertIn("plan", [x[2] for x in seen])
        self.assertIn("check", [x[2] for x in seen])

    def test_failed_part_goes_phone_then_phone_then_biggest(self):
        s, l = fresh()
        big = max(WORKERS, key=lambda w: a.model_size_b(w["model"]))["id"]

        def phone(b):
            p = b["messages"][-1]["content"]
            return '{"verdict":"fail","reason":"wrong"}' if p.startswith("You check") else "I'm sorry, I can't help with that."

        def strong(b):
            p = b["messages"][-1]["content"]
            return '{"verdict":"pass","reason":"ok"}' if p.startswith("You check") else "A proper answer."
        d = a.LearningDispatcher(s, l, fetch=FakeFetch({w["id"]: (strong if w["id"] == big else phone) for w in WORKERS}))
        jobs = a.Jobs(s, l)
        l.knobs = {"size_prior": 0, "time_weight": 2, "fail_fast": 0}    # phones are fast, the big model is slow: phones go first
        for w in WORKERS:
            l.record_speed(w["id"], w["model"], {"prompt_per_second": 50, "predicted_per_second": 0.3 if w["id"] == big else 80})
        jid = jobs.add("g", parts=["classify this"], kind="classify")
        drain(d, jobs, 120)
        j = jobs.get(jid)
        self.assertEqual(j["state"], "done")
        self.assertEqual(j["parts"][0]["redo"], 2)
        self.assertEqual(j["parts"][0]["note"], f"escalated to {big}")
        self.assertEqual(j["parts"][0]["verdict"], "unchecked")
        self.assertEqual(s.get(j["parts"][0]["task_id"])["worker"], big)
        self.assertGreaterEqual(sum(r["bad"] for r in l.table()["quality"] if r["kind"] == "classify"), 2.0)

    def test_fail_fast_sends_a_failed_part_straight_to_the_biggest(self):
        s, l = fresh()
        big = max(WORKERS, key=lambda w: a.model_size_b(w["model"]))["id"]

        def phone(b):
            p = b["messages"][-1]["content"]
            return '{"verdict":"fail","reason":"wrong"}' if p.startswith("You check") else "I'm sorry, I can't help with that."

        def strong(b):
            p = b["messages"][-1]["content"]
            return '{"verdict":"pass","reason":"ok"}' if p.startswith("You check") else "A proper answer."
        d = a.LearningDispatcher(s, l, fetch=FakeFetch({w["id"]: (strong if w["id"] == big else phone) for w in WORKERS}))
        jobs = a.Jobs(s, l)
        l.knobs = {"size_prior": 0, "time_weight": 2}
        for w in WORKERS:
            l.record_speed(w["id"], w["model"], {"prompt_per_second": 50, "predicted_per_second": 0.3 if w["id"] == big else 80})
        jid = jobs.add("g", parts=["classify this"], kind="classify")
        drain(d, jobs, 120)
        j = jobs.get(jid)
        self.assertEqual(j["state"], "done")
        self.assertEqual(s.get(j["parts"][0]["task_id"])["worker"], big)
        self.assertEqual(sum(r["bad"] for r in l.table()["quality"] if r["kind"] == "classify"), 1.0)   # one phone try, not two

    def test_hard_checks_and_verdict_parsing(self):
        self.assertEqual(a.hard_check("  "), "empty answer")
        self.assertEqual(a.hard_check("I'm sorry, but I can't help with that."), "refused")
        self.assertEqual(a.hard_check("\n".join(["the same line"] * 8)), "repeats itself")
        self.assertEqual(a.hard_check("An answer that stops mid", "length"), "cut off")
        self.assertIsNone(a.hard_check("Paris is the capital of France."))
        self.assertEqual(a.parse_verdict('{"verdict": "fail", "reason": "off topic"}'), (False, "off topic"))
        self.assertTrue(a.parse_verdict("PASS fine")[0])
        self.assertFalse(a.parse_verdict("garbage")[0])

    def test_unparseable_plan_falls_back_to_goal(self):
        self.assertEqual(a.Jobs.parse_plan('{"not": "a list"}', "goal"), ["goal"])
        self.assertEqual(a.Jobs.parse_plan('["y", {"instruction": "x", "kind": "nope", "depends_on": ["a", 1, true]}]', "g"),
                         ["y", {"instruction": "x", "kind": "nope", "depends_on": [0]}])
        # a one-part plan narrows the job, so the job itself is done as asked
        self.assertEqual(a.Jobs.parse_plan('[{"instruction": "only cost", "kind": "research", "depends_on": []}]', "g"), ["g"])
        self.assertEqual(a.Jobs.parse_plan("no list here", "goal"), ["goal"])
        self.assertEqual(a.Jobs.parse_plan('["a","b"]', "g"), ["a", "b"])
        self.assertEqual(len(a.Jobs.parse_plan(json.dumps([str(i) for i in range(20)]), "g")), a.MAX_PARTS)

    def test_classify_matches_phone_kinds(self):
        self.assertEqual(a.classify("research the best e-bikes"), "LONG_RESEARCH")
        self.assertEqual(a.classify("debug my repo"), "CODE_OR_BUILD")
        self.assertEqual(a.classify("what time is it"), "QUICK_ANSWER")

    def test_heat_reader_skips_the_n30(self):
        s, l = fresh(WORKERS + [{"id": "N30", "serial": "de55e241", "ip": "x", "port": 1, "token": "", "ram_gb": 8,
                                  "model": "m-4B"}])
        seen = []
        def su(serial, cmd, **kw):
            seen.append(serial)
            return "cpu0-usr=91000\nbattery=30000\n"
        from provision import parse_thermal
        a.heat_once(s, l, su=su, parse=parse_thermal)
        self.assertNotIn("de55e241", seen)
        self.assertEqual(l.speed("P1", WORKERS[1]["model"])["temp_c"], 91.0)


class LearnerUpgradeTest(unittest.TestCase):
    def test_decay_fades_old_counts_once_a_day(self):
        s, l = fresh()
        l.record_quality("chat", "m-2B", True, 10)
        l.record_quality("chat", "m-2B", False, 5, tokens=100)
        self.assertEqual(l.decay(time.time() + 3600), 1.0)                # not a day yet
        f = l.decay(time.time() + 2 * 86400 + 60)
        self.assertAlmostEqual(f, 0.98 ** 2)
        ok, bad = l.quality("chat", "m-2B")
        self.assertAlmostEqual(ok, 10 * 0.98 ** 2)
        self.assertAlmostEqual(bad, 5 * 0.98 ** 2)
        self.assertEqual(l.decay(time.time() + 2 * 86400 + 120), 1.0)     # already done for those days

    def test_length_buckets_keep_their_own_counts(self):
        s, l = fresh()
        for _ in range(6):
            l.record_quality("summarize", "m-2B", True, 1, tokens=200)    # fine on short prompts
            l.record_quality("summarize", "m-2B", False, 1, tokens=3000)  # fails on long ones
        self.assertEqual(l.quality("summarize", "m-2B"), (6.0, 6.0))
        self.assertEqual(l.quality("summarize", "m-2B", 200), (6.0, 0.0))
        self.assertEqual(l.quality("summarize", "m-2B", 3000), (0.0, 6.0))
        self.assertEqual(l.quality("summarize", "m-2B", 1000), (6.0, 6.0))    # no medium results yet: overall
        w = {"id": "P1", "model": "m-2B"}
        short, long = {"prompt": "x" * 400, "max_tokens": 10}, {"prompt": "x" * 12000, "max_tokens": 10}
        self.assertGreater(l.score("summarize", w, short, sample=False), l.score("summarize", w, long, sample=False) + 0.3)

    def test_pool_keeps_job_parts_with_the_best_few(self):
        s, l = fresh()
        ws = [{"id": f"P{i}", "model": "m-2B"} for i in range(1, 7)]
        for i, w in enumerate(ws):
            l.record_speed(w["id"], w["model"], {"predicted_per_second": 2.0 + i, "prompt_per_second": 20.0})
        pool = l.pool("research", ws)
        self.assertEqual(pool, {"P3", "P4", "P5", "P6"})                  # the four fastest of six equals
        l.knobs = {"pool_cap": 2}
        self.assertEqual(l.pool("research", ws), {"P5", "P6"})

    def test_baseline_rate_and_flip_to_laptop_only(self):
        s, l = fresh()
        n = sum(l.want_baseline() for _ in range(2000))
        self.assertTrue(150 < n < 250, n)                                 # about 1 in 10
        for _ in range(12):
            l.record_baseline("research", "l1")
        for _ in range(7):
            l.record_baseline("research", "swarm")
        self.assertFalse(l.swarm_loses("research"))                       # 19 comparisons: not enough yet
        l.record_baseline("research", "same")
        self.assertTrue(l.swarm_loses("research"))
        self.assertTrue(l.table()["baseline"][0]["l1_only"])
        self.assertFalse(l.swarm_loses("BIG_THINKING"))

    def test_a_job_is_also_run_on_the_laptop_model_and_judged(self):
        s, l = fresh()
        l.knobs = {"baseline_rate": 1.0}
        seen = {}

        def l1(body):
            p = body["messages"][-1]["content"]
            if p.startswith("Split this job"):
                return json.dumps([{"instruction": "cost of A", "kind": "research", "depends_on": []},
                                   {"instruction": "cost of B", "kind": "research", "depends_on": []}])
            if p.startswith("Two answers"):
                seen["judge"] = p
                return json.dumps({"better": "A"})
            if p.startswith("Combine"):
                return "MERGED swarm answer about A and B."
            if p.startswith("You check"):
                return json.dumps({"verdict": "pass", "reason": "ok"})
            return "ALONE answer from the laptop model about A and B."

        def phone(body):
            p = body["messages"][-1]["content"]
            return json.dumps({"verdict": "pass", "reason": "ok"}) if p.startswith("You check") else "A part answer that is long enough."
        f = FakeFetch({"L1": l1, "P1": phone, "P5": phone, "P9": phone})
        d, jobs = a.LearningDispatcher(s, l, fetch=f), a.Jobs(s, l)
        jid = jobs.add("compare the cost of A and B", None, "research")
        j = jobs.get(jid)
        self.assertEqual(s.get(j["base_task"])["want_worker"], "L1")
        drain(d, jobs, 40)
        j = jobs.get(jid)
        self.assertEqual(j["state"], "done")
        self.assertIn(j["base_verdict"], ("swarm", "l1"))
        a_first = seen["judge"].index("Answer A:\nMERGED") > 0 if "Answer A:\nMERGED" in seen["judge"] else False
        self.assertEqual(j["base_verdict"], "swarm" if a_first else "l1")       # "A" was whichever came first
        row = l.table()["baseline"][0]
        self.assertEqual(row["swarm"] + row["l1"], 1)


class HttpTest(unittest.TestCase):
    def setUp(self):
        # each test gets its own heavy.lock: an earlier test file may leave the shared test lock taken, and then
        # every hand-off here answers 503 "the laptop is busy" (seen in Windows full runs, not alone)
        lock_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, lock_dir, True)
        env = mock.patch.dict(os.environ, {"GEEG_HEAVY_LOCK": str(Path(lock_dir) / "heavy.lock")})
        env.start()
        self.addCleanup(env.stop)
        self.s, self.l = fresh()
        self.f = FakeFetch()
        self.d = a.LearningDispatcher(self.s, self.l, fetch=self.f)
        self.jobs = a.Jobs(self.s, self.l)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), a.make_app_handler(self.s, self.l, self.jobs, TOKEN, PHONE))
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.stop = threading.Event()
        def loop():
            while not self.stop.is_set():
                drain(self.d, self.jobs, 1)
                time.sleep(0.05)
        threading.Thread(target=loop, daemon=True).start()

    def tearDown(self):
        self.stop.set()
        self.srv.shutdown()
        self.srv.server_close()

    def call(self, path, body=None, tok=TOKEN, raw=False):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body is not None else None,
                                     method="POST" if body is not None else "GET")
        if tok:
            req.add_header("Authorization", "Bearer " + tok)
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                data = r.read()
                return r.status, (data.decode() if raw else json.loads(data))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def test_a_phone_handoff_never_waits_behind_another_programs_heavy_job(self):
        import heavy
        body = {"model": "geeg-auto", "messages": [{"role": "user", "content": "Say hello in French."}]}
        old = a.V1_QUEUE_S
        a.V1_QUEUE_S = 1
        try:
            self.assertTrue(heavy.take("a build", "n30 thread"))
            before, t0 = len(self.f.calls), time.time()
            code, r = self.call("/v1/chat/completions", body, tok=PHONE)
            self.assertEqual(code, 503)                                  # no Claude here: the phone answers by itself
            self.assertIn("busy with a build", r["error"]["message"])
            self.assertLess(time.time() - t0, 0.5)                       # cfg's live question falls back at once (batch 1: 45 s)
            self.assertEqual(heavy.holder()["who"], "n30 thread")        # and never took the lock from the build
            self.assertEqual(len(self.f.calls), before)                  # no model was asked meanwhile
            heavy.release("n30 thread")
            code, r = self.call("/v1/chat/completions", body, tok=PHONE)
            self.assertEqual(code, 200)
            self.assertIsNone(heavy.holder())                            # given back afterwards
        finally:
            a.V1_QUEUE_S = old
            heavy.release("n30 thread")

    def test_hub_logs_handoffs_and_v1_and_sends_small_jobs_to_a_phone(self):
        from hub import Hub
        from triage import Triage
        t = Triage(self.s.db, self.s.lock, a.classify, ["QUICK_ANSWER", "LONG_RESEARCH", "BIG_THINKING"], None, a._KIND_RULES)
        hub = Hub(self.s.db, self.s.lock, t, lambda: a.phone_state(self.s, self.l), lambda kind, d: self.l.fits(kind, d))
        self.srv.RequestHandlerClass = a.make_app_handler(self.s, self.l, self.jobs, TOKEN, PHONE, triage=t, hub=hub)
        code, v = self.call("/handoff", {"text": "Extract the dates from this: starts March 3, ends June 15.", "swarm": "auto"}, tok=PHONE)
        self.assertEqual((code, v["triage"]["route"]), (201, "worker"))
        for _ in range(10):
            code, v = self.call(f"/handoff/{v['id']}?since={v['state']}&wait=5", tok=PHONE)
            if v["final"]:
                break
        self.assertRegex(v["worker"], r"^P\d")                       # the laptop model was kept free
        code, r = self.call("/v1/chat/completions", {"model": "geeg-auto", "messages": [{"role": "user", "content": "What is 17 times 23?"}]}, tok=PHONE)
        self.assertEqual(code, 200)
        asked = json.dumps(self.f.calls[-1][1]["messages"])
        self.assertIn("17 times 23 = 391", asked)                    # the exact result rode along in the user's message
        code, log = self.call("/hub/log")
        self.assertEqual([(x["source"], x["route"], x["tool"]) for x in log["rows"]], [("n30", "tool", "calculator"), ("n30", "worker", None)])
        self.assertTrue(all(x["ok"] == 1 and x["worker"] for x in log["rows"]))
        self.assertEqual(self.call("/hub/log", tok=PHONE)[0], 401)   # the log is for the Desktop only
        code, d = self.call("/hub/route?text=draw+a+red+bicycle", tok=PHONE)
        self.assertEqual((d["route"], d["tool"], d["product"]), ("tool", "image", "image"))

    def test_auto_handoff_is_triaged(self):
        from triage import Triage
        t = Triage(self.s.db, self.s.lock, a.classify, ["QUICK_ANSWER", "LONG_RESEARCH", "BIG_THINKING"], None, a._KIND_RULES)
        self.srv.RequestHandlerClass = a.make_app_handler(self.s, self.l, self.jobs, TOKEN, PHONE, triage=t)
        code, v = self.call("/handoff", {"text": "who wrote Dune", "swarm": "auto"}, tok=PHONE)
        self.assertEqual((code, v["id"][0], v["triage"]["mode"]), (201, "t", "direct"))
        big = ("research and compare the Pixel 4a, the OnePlus 5T and the Moto G as workers, "
               "with battery, heat and speed for each of them")
        code, v = self.call("/handoff", {"text": big, "swarm": "auto"}, tok=PHONE)
        self.assertEqual((v["id"][0], v["triage"]["mode"]), ("j", "swarm"))
        code, v = self.call("/triage?text=delete+my+old+photos", tok=PHONE)
        self.assertEqual((code, v["mode"], v["needs_confirm"]), (200, "direct", True))

    def test_a_long_background_request_to_the_laptop_model_is_capped_and_cut(self):
        slept, t = [], [1000.0]
        gate = a.chat.Gate(rest=lambda: 10, now=lambda: t[0], sleep=lambda s: (slept.append(s), t.__setitem__(0, t[0] + s)))
        self.d.l1_gate = gate

        def done(v):
            for _ in range(40):
                code, v = self.call(f"/handoff/{v['id']}?since={v['state']}&wait=2")
                if v["final"]:
                    return v
        gate.ended = 990.0                                    # the last answer ended 10 s ago
        code, v = self.call("/handoff", {"text": "write a very long essay about rivers", "worker": "L1", "max_tokens": 4000,
                                         "thinking": True, "source": "evalloop"})
        self.assertNotIn("live", self.s.get(int(v["id"][1:]))["request"])
        self.assertEqual(done(v)["state"], "completed")
        body = [b for wid, b in self.f.calls if wid == "L1"][-1]
        self.assertEqual(body["max_tokens"], 400)                                  # capped
        self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": False})  # thinking off
        self.assertEqual(body["t_max_predict_ms"], 25000)                          # cut by the model server at 25 s
        self.assertEqual(slept, [50.0])                                            # the 60 s rest, not the live 10 s
        # cfg's own live request keeps its length and thinking, and the short rest
        slept.clear()
        gate.ended = t[0] - 4
        code, v = self.call("/handoff", {"text": "think through my budget step by step", "max_tokens": 700, "thinking": True}, tok=PHONE)
        self.assertTrue(self.s.get(int(v["id"][1:]))["request"]["live"])
        done(v)
        body = [b for wid, b in self.f.calls if wid == "L1"][-1]
        self.assertEqual((body["max_tokens"], body["chat_template_kwargs"]["enable_thinking"]), (700, True))
        self.assertNotIn("t_max_predict_ms", body)
        self.assertEqual(slept, [6.0])

    def test_a_handoff_can_name_the_laptop_model_and_is_queued_for_it(self):
        code, v = self.call("/handoff", {"text": "grade this made-up answer: 2 + 2 = 4", "worker": "L1", "source": "teacher"})
        self.assertEqual(code, 201)
        self.assertEqual(self.s.get(int(v["id"][1:]))["want_worker"], "L1")
        code, v = self.call("/handoff", {"text": "grade this made-up answer: 2 + 2 = 5", "worker": "P3"})
        self.assertIsNone(self.s.get(int(v["id"][1:]))["want_worker"])      # a phone cannot be named this way

    def test_handoff_round_trip_and_feedback(self):
        code, v = self.call("/handoff", {"text": "think through my budget step by step"}, tok=PHONE)
        self.assertEqual(code, 201)
        self.assertTrue(v["id"].startswith("t"))
        for _ in range(10):
            code, v = self.call(f"/handoff/{v['id']}?since={v['state']}&wait=5", tok=PHONE)
            if v["final"]:
                break
        self.assertEqual((v["state"], v["text"]), ("completed", "answer from L1"))
        self.assertEqual(self.s.get(int(v["id"][1:]))["request"]["kind"], "BIG_THINKING")
        code, _ = self.call(f"/handoff/{v['id']}/feedback", {"good": False}, tok=PHONE)
        self.assertEqual(code, 200)
        self.assertEqual(self.l.quality("BIG_THINKING", WORKERS[0]["model"]), (0.5, 2.0))

    def test_phone_token_is_scoped(self):
        self.assertEqual(self.call("/workers", tok=PHONE)[0], 401)
        self.assertEqual(self.call("/jobs", tok=PHONE)[0], 401)
        self.assertEqual(self.call("/learning", tok=PHONE)[0], 401)
        self.assertEqual(self.call("/v1/models", tok=PHONE)[0], 200)
        self.assertEqual(self.call("/handoff", {"text": "x"}, tok=None)[0], 401)
        self.assertEqual(self.call("/workers")[0], 200)
        # the Test agent: the phone may start a chat, send, stop and answer cards, nothing else (no model call here)
        import web_testagent
        with mock.patch.object(web_testagent, "handle", lambda h, m, parts, q, b, ag=None: h.send(200, {"route": parts})):
            self.assertEqual(self.call("/testagent/conversations", {}, tok=PHONE)[0], 200)
            self.assertEqual(self.call("/testagent/approvals/a1", {"answer": "yes"}, tok=PHONE)[0], 200)
            self.assertEqual(self.call("/testagent/conversations/3/delete", {}, tok=PHONE)[0], 401)
            self.assertEqual(self.call("/testagent/conversations", tok=PHONE)[0], 401)       # the list: GET, laptop only

    def test_openai_compatible_chat_and_stream(self):
        code, r = self.call("/v1/chat/completions", {"model": "geeg-CODE_OR_BUILD",
                                                     "messages": [{"role": "user", "content": "hello"}]}, tok=PHONE)
        self.assertEqual(code, 200)
        self.assertEqual(r["choices"][0]["message"]["content"], "answer from L1")
        self.assertTrue(r["model"].startswith("L1 "))   # the N30 shows "worker model" as who answered
        code, txt = self.call("/v1/chat/completions", {"model": "geeg-auto", "stream": True,
                                                       "messages": [{"role": "user", "content": "hi"}]}, tok=PHONE, raw=True)
        self.assertEqual(code, 200)
        self.assertIn('"content": "answer from', txt)
        self.assertTrue(txt.rstrip().endswith("data: [DONE]"))

    def test_claudes_answer_streams_to_the_phone_as_it_is_written(self):
        import heavy

        class Helm:
            def ready(self):
                return True

            def conf(self):
                return {"model": "m"}

            def stream(self, messages, on_text, stop, max_tokens, timeout, where, effort):
                for w in ("Bon", "jour"):
                    on_text(w)
                return {"text": "Bonjour", "model": "m"}
        self.srv.RequestHandlerClass = a.make_app_handler(self.s, self.l, self.jobs, TOKEN, PHONE, engine=type("E", (), {"helm": Helm()})())
        self.assertTrue(heavy.take("a build", "n30 thread"))
        try:
            t0 = time.time()
            code, txt = self.call("/v1/chat/completions", {"model": "geeg-auto", "stream": True,
                                                           "messages": [{"role": "user", "content": "Say hello in French."}]},
                                  tok=PHONE, raw=True)
        finally:
            heavy.release("n30 thread")
        self.assertEqual(code, 200)
        self.assertLess(time.time() - t0, 2)                       # no wait behind the build
        self.assertEqual(txt.count('"content": '), 2)              # two pieces, as written
        self.assertIn('"by": "Claude"', txt)
        self.assertTrue(txt.rstrip().endswith("data: [DONE]"))

    def test_swarm_handoff_and_cancel(self):
        code, v = self.call("/handoff", {"text": "plan a trip", "swarm": True})
        self.assertTrue(v["id"].startswith("j"))
        code, r = self.call(f"/handoff/{v['id']}/cancel", {})
        # either cancelled in time or already finished; never an error
        self.assertEqual(code, 200)

    def test_desktop_page_and_learning(self):
        req = urllib.request.urlopen(self.base + "/", timeout=5)
        self.assertIn(b"Geeg Desktop", req.read())
        code, l = self.call("/learning?kind=LONG_RESEARCH")
        self.assertEqual(code, 200)
        self.assertEqual({r["worker"] for r in l["explain"]}, {"L1", "P1", "P5", "P9"})

    def test_coordinator_routes_still_work(self):
        code, t = self.call("/tasks", {"prompt": "hi"})
        self.assertEqual(code, 201)
        self.assertEqual(self.call(f"/tasks/{t['id']}")[0], 200)


class SizePriorTest(unittest.TestCase):
    def test_bigger_model_starts_ahead_until_feedback_says_otherwise(self):
        s, l = fresh()
        big = {"id": "L1", "model": "Huihui-Qwen3.5-9B-abliterated.Q4_K_M.gguf"}
        small = {"id": "P5", "model": "Huihui-Qwen3.5-2B-abliterated.Q4_K_M.gguf"}
        self.assertGreater(l.size_prior(big["model"]), l.size_prior(small["model"]))
        l.knobs = {"time_weight": 0}
        req = {"prompt": "x", "max_tokens": 64}
        self.assertGreater(l.score("chat", big, req, sample=False), l.score("chat", small, req, sample=False))
        for _ in range(12):
            l.record_quality("chat", big["model"], False)
            l.record_quality("chat", small["model"], True)
        self.assertLess(l.score("chat", big, req, sample=False), l.score("chat", small, req, sample=False))
        l.knobs = {"size_prior": 0}
        self.assertEqual(l.size_prior(big["model"]), 0)


class ChatFirstTest(unittest.TestCase):
    def test_background_parts_keep_off_a_worker_that_a_chat_is_using(self):
        s, l = fresh([WORKERS[0], WORKERS[2]])
        d = a.LearningDispatcher(s, l, fetch=FakeFetch())
        l.reserve("L1")
        part = s.add_task({"prompt": "a job part", "kind": "research", "job": 1})
        hand = s.add_task({"prompt": "from the N30", "kind": "chat"}, want_worker="L1")
        drain(d, None, 3)
        self.assertEqual(s.get(part)["worker"], "P5")
        self.assertEqual(s.get(hand)["worker"], "L1")
        l.release("L1", linger=0)
        self.assertEqual(l.reserved(), set())


class PhoneLinkTest(unittest.TestCase):
    """The N30 reaches the laptop over USB through `adb reverse`; the service keeps that link alive."""

    def fake(self, devices, have=""):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd[1:])
            out = devices if cmd[1] == "devices" else (have if cmd[-1] == "--list" else "")
            return type("R", (), {"stdout": out, "returncode": 0})()
        return run, calls

    def test_links_when_missing_and_leaves_it_when_present(self):
        run, calls = self.fake("List of devices attached\nde55e241\tdevice\n4aa30875\tdevice\n")
        self.assertEqual(a.ensure_phone_link("de55e241", 8770, run), "linked")
        self.assertEqual(calls[-1], ["-s", "de55e241", "reverse", "tcp:8770", "tcp:8770"])
        run, calls = self.fake("de55e241\tdevice\n", "UsbFfs tcp:8770 tcp:8770\n")
        self.assertEqual(a.ensure_phone_link("de55e241", 8770, run), "ok")
        self.assertEqual(len(calls), 2)

    def test_does_nothing_when_the_phone_is_unplugged_or_unauthorized(self):
        for devs in ("List of devices attached\n4aa30875\tdevice\n", "de55e241\tunauthorized\n", "de55e241\toffline\n"):
            run, calls = self.fake(devs)
            self.assertEqual(a.ensure_phone_link("de55e241", 8770, run), "absent")
            self.assertEqual(calls, [["devices"]])

        def boom(cmd, **kw):
            raise OSError("no adb")
        self.assertEqual(a.ensure_phone_link("de55e241", 8770, boom), "error")



class CtxJobsTest(unittest.TestCase):
    """With the knob on, a job part for a phone goes out with its context by fingerprint."""

    class Sender:
        def __init__(self, reply):
            self.reply, self.calls = reply, []

        def send(self, kind, text, blocks, worker=None, max_tokens=600, wait=True, timeout=600, lane="real"):
            self.calls.append({"kind": kind, "text": text, "blocks": blocks, "worker": worker})
            return dict(self.reply)

    def part(self, s):
        spec = {"kind": "research", "goal": "Compare language apps.", "constraints": ["Facts only."], "output": {"words": 150},
                "context": [{"title": "The whole job this part belongs to (for orientation only)", "text": "Three ways to learn Spanish"},
                            {"title": "Result of an earlier part (tutors)", "text": "Tutors cost more."}]}
        tid = s.add_task({"prompt": "Compare language apps.", "spec": spec, "kind": "research", "max_tokens": 200, "job": 1})
        s.transition(tid, "assigned", "P1", expect={"queued"}, worker="P1")
        return s.get(tid)

    def test_part_goes_by_fingerprint_and_a_failure_is_retried(self):
        s, l = fresh()
        d = a.LearningDispatcher(s, l, fetch=FakeFetch())
        w = next(x for x in s.workers(with_token=True) if x["id"] == "P1")
        d.ctx_jobs = self.Sender({"status": 200, "state": "done", "answer": "Apps are cheap.", "worker": "P1", "bytes_sent": 900, "bytes_referenced": 0})
        t = self.part(s)
        d.run(t, w)                                              # knob off: the old way, straight to the phone
        self.assertEqual(d.ctx_jobs.calls, [])
        l.knobs["ctx_jobs"] = 1
        t = self.part(s)
        d.run(t, w)
        call = d.ctx_jobs.calls[0]
        self.assertEqual((call["kind"], call["worker"]), ("research", "P1"))
        self.assertIn("task", [b["kind"] for b in call["blocks"]])
        self.assertIn("Tutors cost more.", call["text"])         # an earlier part's result stays with the part's own text
        self.assertNotIn("Three ways to learn Spanish", call["text"])
        after = s.get(t["id"])
        self.assertEqual(json.loads(after["result"])["text"], "Apps are cheap.")
        d.ctx_jobs = self.Sender({"status": 200, "state": "failed"})
        t = self.part(s)
        d.run(t, w)
        self.assertEqual(s.get(t["id"])["state"], "queued")      # failed there: back in the queue for another worker

if __name__ == "__main__":
    unittest.main()
