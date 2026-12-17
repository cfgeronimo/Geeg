"""Tests for split/splitrun.py: the orchestrator, end to end with Fake adapters only (no network, no devices)."""
import contextlib
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

import waves
from split import adapters, contract, splitlog, splitrun
from split.adapters import Chain, Exhausted, Fake

CODING = ("Write Python code for a small tool that reads a folder of .srt subtitle files, then shifts all timings by "
          "N seconds, keeps the originals, and has tests.")
RESEARCH = ("Compare a heat pump and a gas furnace for a 1,500 sq ft house in a cold climate: upfront cost, running "
            "cost, lifespan, upkeep.")
PERSONAL = ("Plan my Saturday: dentist at 10, groceries, the gym, and the post office closes at noon. Text Sam when "
            "I'm free.")

PASS = '{"verdict": "pass", "reason": "does what it asks"}'
FAIL = '{"verdict": "fail", "reason": "wrong"}'

PARSE = '''```python
def parse_srt(text):
    out = []
    for block in text.strip().split("\\n\\n"):
        lines = block.splitlines()
        start, end = lines[1].split(" --> ")
        out.append({"n": int(lines[0]), "start": start, "end": end, "text": "\\n".join(lines[2:])})
    return out
```'''
SHIFT_GOOD = '''```python
def _ms(t):
    h, m, rest = t.split(":")
    s, ms = rest.split(",")
    return ((int(h) * 60 + int(m)) * 60 + int(s)) * 1000 + int(ms)


def _fmt(ms):
    ms = max(0, ms)
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def shift_times(entries, seconds):
    d = int(round(seconds * 1000))
    return [dict(e, start=_fmt(_ms(e["start"]) + d), end=_fmt(_ms(e["end"]) + d)) for e in entries]
```'''
SHIFT_BAD = SHIFT_GOOD.replace("+ d), end", "- d), end")
WRITE = '''```python
import os


def write_srt(entries):
    return "\\n\\n".join(f"{e['n']}\\n{e['start']} --> {e['end']}\\n{e['text']}" for e in entries) + "\\n"


def shift_folder(folder, seconds):
    for name in os.listdir(folder):
        if name.endswith(".srt") and not name.endswith(".shifted.srt"):
            src = os.path.join(folder, name)
            with open(src, encoding="utf-8") as fh:
                entries = parse_srt(fh.read())
            with open(src[:-4] + ".shifted.srt", "w", encoding="utf-8") as fh:
                fh.write(write_srt(shift_times(entries, seconds)))
```'''
TESTS_CODE = '''```python
def test_shift():
    e = shift_times(parse_srt("1\\n00:00:01,000 --> 00:00:02,000\\nhi"), 2)
    assert e[0]["start"] == "00:00:03,000"
```'''
SAMPLE = "1\n00:00:01,000 --> 00:00:02,000\nhello\n\n2\n00:00:03,000 --> 00:00:04,500\nworld"
CASE_TESTS = ("SAMPLE = " + repr(SAMPLE) + "\n"
              "e = shift_times(parse_srt(SAMPLE), 2)\n"
              "assert e[0]['start'] == '00:00:03,000' and e[1]['end'] == '00:00:06,500'\n"
              "assert write_srt(e).startswith('1\\n00:00:03,000 --> 00:00:04,000')\n")

CODE_PLAN = {"trap": "keep the originals; times can not go below zero", "merge": {"style": "code"}, "steps": [
    {"id": "s1", "kind": "draft", "size": "M", "format": "short_text",
     "title": "Write the spec: signatures for parse_srt, shift_times, write_srt and shift_folder, one line each."},
    {"id": "s2", "kind": "code", "size": "M", "format": "code", "lang": "python", "deps": ["s1"],
     "title": "Write the function parse_srt(text) that reads SRT subtitle files text into a list of entries.",
     "checks": ["hard", "format", "exec"],
     "vars": {"tests": "SAMPLE = " + repr(SAMPLE) + "\nassert parse_srt(SAMPLE)[1]['end'] == '00:00:04,500'"}},
    {"id": "s3", "kind": "code", "size": "M", "format": "code", "lang": "python", "deps": ["s1"],
     "title": "Write the function shift_times(entries, seconds) that shifts all timings by N seconds.",
     "checks": ["hard", "format", "exec"],
     "vars": {"tests": "e = [{'n': 1, 'start': '00:00:01,000', 'end': '00:00:02,000', 'text': 'x'}]\n"
                       "assert shift_times(e, 2)[0]['start'] == '00:00:03,000'"}},
    {"id": "s4", "kind": "code", "size": "M", "format": "code", "lang": "python", "deps": ["s1"],
     "title": "Write write_srt(entries) and shift_folder(folder, seconds) that keeps the originals.",
     "checks": ["hard", "format", "exec"],
     "vars": {"tests": "assert write_srt([{'n': 1, 'start': 'a', 'end': 'b', 'text': 't'}]) == '1\\na --> b\\nt\\n'"}},
    {"id": "s5", "kind": "code", "size": "M", "format": "code", "lang": "python", "deps": ["s1"],
     "title": "Write the tests: test functions with asserts for the tool."},
]}


def first_line(prompt):
    return prompt.strip().splitlines()[0] if prompt.strip() else ""


FIRST_SHIFT = {"bad": True}
SHIFT_LOCK = threading.Lock()


def worker_answer(prompt, bad_shift=None):
    """What a worker phone (V1..V3) says, by the step's title (the prompt's first line). The first shift_times
    answer of a test is wrong (bad_shift=None), so the step must be redone on another phone."""
    t = first_line(prompt)
    if t.startswith("Write the spec"):
        return "parse_srt(text) -> list; shift_times(entries, seconds) -> list; write_srt(entries) -> str; " \
               "shift_folder(folder, seconds) -> None."
    if "parse_srt(text)" in t:
        return PARSE
    if "shift_times(entries" in t:
        with SHIFT_LOCK:
            bad = FIRST_SHIFT["bad"] if bad_shift is None else bad_shift
            FIRST_SHIFT["bad"] = False
        return SHIFT_BAD if bad else SHIFT_GOOD
    if "write_srt(entries)" in t:
        return WRITE
    if t.startswith("Write the tests"):
        return TESTS_CODE
    if t.startswith("For both"):
        return json.dumps({"heat_pump": {"low": 4000, "high": 8000, "unit": "USD"},
                           "gas_furnace": {"low": 3000, "high": 6000, "unit": "USD"}, "source": "energy.gov"})
    if t.startswith("Write the day's plan"):
        return "Post office 09:00, dentist 10:00, groceries 10:40, gym 11:20."
    return "ok"


def laptop_answer(prompt):
    """What the laptop model (L1) says: plans, merges, picks and solo answers."""
    if "You plan a job" in prompt:
        return json.dumps(CODE_PLAN)
    if prompt.startswith("In two or three plain sentences"):
        return "It reads each .srt file, shifts every time and writes a .shifted.srt copy."
    if prompt.startswith("Write the final answer"):
        if "Text P_1" in prompt:
            return "Post office 09:00, dentist 10:00, groceries 10:40, gym 11:20. Then text P_1 that you're free at 12:00."
        return "Heat pump: upfront cost 4000-8000 USD, higher; furnace cheaper upfront. Running cost, lifespan and " \
               "upkeep: see the table. Ranges, not quotes."
    if "Which one is right" in prompt:
        return "1"
    return "Solo answer from the laptop."


def make_ads(*, worker=None, laptop=None, checker=None, helm=None, extra=()):
    FIRST_SHIFT["bad"] = True
    ws = [Fake(f"V{i}", worker or worker_answer, family="small", size_b=2,
               roles=("step", "check")) for i in (1, 2, 3)]
    ads = {a.id: a for a in ws}
    ads["L1"] = Fake("L1", laptop or laptop_answer, family="small", size_b=9, roles=("step", "plan", "merge", "check"))
    ads["X1"] = Fake("X1", checker or (lambda p: PASS), family="other", size_b=4, roles=("check",))
    ads["helm"] = Fake("helm", helm or (lambda p: json.dumps(CODE_PLAN)), family="claude", roles=("plan",))
    ads["code"] = adapters.Code("code")
    for a in extra:
        ads[a.id] = a
    return ads


def every_prompt(ads):
    out = []
    for a in ads.values():
        for m in getattr(a, "calls", []):
            out.append((a.id, m["prompt"] + "\n" + m["system"]))
        for sub in getattr(a, "members", []):
            for m in getattr(sub, "calls", []):
                out.append((sub.id, m["prompt"]))
    return out


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def run_task(self, text, ads, **kw):
        kw.setdefault("job_dir", self.dir / "job")
        kw.setdefault("budget_s", 120)
        return splitrun.run_task(text, ads, **kw)


class Walkthroughs(Base):
    def test_coding_steps_verified_by_tests_and_assembled(self):
        ads = make_ads()
        rep = self.run_task(CODING, ads, arm="D", tests=CASE_TESTS)
        self.assertFalse(rep["fallback"], rep["tags"])
        self.assertEqual(rep["route"], "SPLIT")
        for sid in ("s2", "s3", "s4"):
            self.assertTrue(rep["steps"][sid]["code_verified"], sid)
        s3 = [e for e in splitlog.load(self.dir / "job") if e["kind"] == "result" and e.get("step") == "s3"]
        self.assertEqual([e["ok"] for e in s3], [False, True])     # the wrong shift failed its tests ...
        self.assertIn("tests fail", s3[0]["why"])
        self.assertNotEqual(s3[0]["device"], s3[1]["device"])      # ... and another phone redid it
        self.assertEqual(rep["steps"]["s3"]["by"], [s3[1]["device"]])
        ans = rep["answer"]
        self.assertTrue(ans.startswith("```python"))
        self.assertEqual(ans.count("def parse_srt"), 1)
        self.assertIn("def shift_folder", ans)
        self.assertLess(ans.index("import os"), ans.index("def parse_srt"))    # imports on top, once
        self.assertGreaterEqual(rep["score"], 0.5)
        self.assertFalse(ads["helm"].calls)                       # arm D: helm never asked
        self.assertTrue(ads["L1"].calls[0]["prompt"].startswith("You plan a job"))

    def test_research_votes_on_json_ranges(self):
        ads = make_ads()
        rep = self.run_task(RESEARCH, ads, arm="D")
        self.assertFalse(rep["fallback"], rep)
        self.assertEqual(rep["plan"]["planner"], "template")
        self.assertEqual(len(rep["steps"]), 4)
        for s in rep["steps"].values():
            self.assertEqual(s["votes"], 2)
            self.assertEqual(json.loads(s["answer"])["heat_pump"]["low"], 4000)
        self.assertIn("upfront cost", rep["answer"])
        self.assertIn("2 agree", "".join(c["prompt"] for c in ads["L1"].calls))
        self.assertTrue(any("You check another model" in c["prompt"] for c in ads["X1"].calls))   # final check
        self.assertIn("V1", rep["tokens"])
        self.assertEqual(rep["helm_tokens"], {"in": 0, "out": 0})

    def test_personal_name_never_leaves_and_comes_back(self):
        ads = make_ads()
        rep = self.run_task(PERSONAL, ads, arm="D", names=("Sam",))
        self.assertFalse(rep["fallback"], rep)
        self.assertEqual(rep["steps"]["s1"]["by"], ["code"])        # the schedule is solved by code
        self.assertTrue(rep["steps"]["s1"]["code_verified"])
        sched = json.loads(rep["steps"]["s1"]["answer"])
        self.assertEqual(sorted(sched["order"]), ["dentist", "groceries", "gym", "post office"])
        times = {t["name"]: t for t in sched["times"]}
        self.assertEqual(times["dentist"]["start"], "10:00")
        self.assertLessEqual(times["post office"]["end"], "12:00")   # done (30 min) before it closes at noon
        self.assertIn("Sam", rep["answer"])
        self.assertNotIn("P_1", rep["answer"])
        self.assertEqual(rep["needs_yes"], ["text"])
        prompts = every_prompt(ads)
        self.assertTrue(prompts)
        for who, p in prompts:
            self.assertNotIn("Sam", p, who)
        log = (self.dir / "job" / "job.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("Sam", log)                                # nothing personal on disk either


class Fallbacks(Base):
    def test_merge_failure_falls_back_to_solo(self):
        def laptop(p):
            if p.startswith("Write the final answer"):
                raise adapters.AdapterError("merge model down")
            return laptop_answer(p)
        ads = make_ads(laptop=laptop)
        rep = self.run_task(RESEARCH, ads, arm="D")
        self.assertTrue(rep["fallback"])
        self.assertIn("merge", rep["tags"])
        self.assertEqual(rep["answer"], "Solo answer from the laptop.")
        self.assertEqual(ads["L1"].calls[-1]["system"], splitrun.SOLO_SYSTEM)

    def test_failed_final_check_falls_back(self):
        ads = make_ads(checker=lambda p: FAIL if "Compare a heat pump" in p else PASS)
        rep = self.run_task(RESEARCH, ads, arm="D")
        self.assertTrue(rep["fallback"])
        self.assertIn("check", rep["tags"])

    def test_no_plan_goes_solo_with_plan_tag(self):
        ads = make_ads(laptop=lambda p: "no idea" if "You plan a job" in p else laptop_answer(p))
        rep = self.run_task(CODING, ads, arm="D")
        self.assertIsNone(rep["plan"])
        self.assertTrue(rep["fallback"])
        self.assertEqual(rep["tags"], ["plan"])
        self.assertEqual(rep["answer"], "Solo answer from the laptop.")
        # N6: the job log says why the plan was refused, not just "no valid plan"
        fb = [e for e in splitlog.load(self.dir / "job") if e["kind"] == "fallback"]
        self.assertEqual(len(fb), 1)
        self.assertTrue(fb[0]["why"].startswith("no valid plan: L1 attempt 2: "), fb[0]["why"])
        self.assertIn("no JSON plan in the reply", fb[0]["reason"])
        gave_up = [e for e in splitlog.load(self.dir / "job") if e.get("what") == "give_up"]
        self.assertEqual(gave_up[0]["why"], fb[0]["reason"])
        heads = [e.get("reply_head") for e in splitlog.load(self.dir / "job") if e.get("what") == "plan"]
        self.assertEqual(heads, ["no idea", "no idea"])


class Roles(Base):
    def test_helm_plans_in_arm_c_and_never_merges(self):
        ads = make_ads()
        rep = self.run_task(CODING, ads, arm="C", tests=CASE_TESTS)
        self.assertEqual(rep["plan"]["planner"], "helm")
        self.assertEqual(len(ads["helm"].calls), 1)
        self.assertTrue(ads["helm"].calls[0]["prompt"].startswith("You plan a job"))
        self.assertGreater(rep["helm_tokens"]["out"], 0)
        self.assertNotIn("helm", rep["tokens"])
        self.assertFalse(any(c["prompt"].startswith("You plan a job") for c in ads["L1"].calls))

    def test_riddle_with_the_answer_in_its_goal_plans_in_arm_c(self):
        """N6 (complexity-d02): a Fable-style plan (prose, fenced json, trailing words) that quotes the goal's
        "5 minutes" is no answer leak; arm C plans instead of falling back with "no valid plan"."""
        riddle = "If it takes 5 machines 5 minutes to make 5 parts, how long do 100 machines take to make 100 parts?"
        steps = [{"id": "s1", "kind": "reason", "size": "M", "format": "short_text",
                  "title": "How long does one machine take to make one part, if 5 machines make 5 parts in 5 minutes?"},
                 {"id": "s2", "kind": "reason", "size": "M", "format": "short_text", "deps": ["s1"],
                  "title": "Using the result of s1, how long do 100 machines take to make 100 parts?"}]
        fable = ("I'll keep each step small.\n```json\n" + json.dumps({"facts": ["5 machines, 5 minutes, 5 parts"],
                                                                         "trap": "saying 100", "steps": steps})
                 + "\n```\nThat should do it.")
        ads = make_ads(helm=lambda p: fable)
        rep = self.run_task(riddle, ads, arm="C", expected_answer="5 minutes.")
        self.assertIsNotNone(rep["plan"], [e for e in splitlog.load(self.dir / "job") if e["kind"] == "plan_check"])
        self.assertEqual(rep["plan"]["planner"], "helm")
        self.assertEqual(len(ads["helm"].calls), 1)
        self.assertNotIn("plan", rep["tags"])

    def test_helm_may_not_merge_or_check(self):
        ads = make_ads()
        with self.assertRaises(splitrun.HelmRole):
            self.run_task(RESEARCH, ads, merge_id="helm")
        with self.assertRaises(splitrun.HelmRole):
            self.run_task(RESEARCH, ads, checker_id="helm")
        self.assertFalse(ads["helm"].calls)

    def test_helm_cap_falls_back_to_l1_plan(self):
        ads = make_ads(helm=lambda p: (_ for _ in ()).throw(Exhausted("usage limit")))
        rep = self.run_task(CODING, ads, arm="C", tests=CASE_TESTS)
        self.assertIsNotNone(rep["plan"])
        self.assertTrue(any(c["prompt"].startswith("You plan a job") for c in ads["L1"].calls))

    def test_paid_adapter_refused(self):
        paid = Fake("D1", lambda p: "paid answer", family="deepseek", size_b=30, cost="paid", roles=("step", "check"))
        ads = make_ads(extra=[paid])
        rep = self.run_task(RESEARCH, ads, arm="D")
        self.assertFalse(paid.calls)
        self.assertNotIn("D1", rep["tokens"])
        with self.assertRaises(splitrun.PaidRefused):
            self.run_task(RESEARCH, ads, checker_id="D1")
        self.assertFalse(paid.calls)
        rep = self.run_task(RESEARCH, ads, checker_id="D1", allow_paid=True, job_dir=self.dir / "j2")
        self.assertTrue(paid.calls)                                   # cfg picked it: now it may check

    def test_arm_a_uses_smallest_worker_and_b_the_laptop(self):
        ads = make_ads(worker=lambda p: "worker solo")
        a = self.run_task("What is 2+2?", ads, arm="A", job_dir=self.dir / "a")
        self.assertEqual((a["route"], a["answer"]), ("SOLO_N30", "worker solo"))
        self.assertEqual(len(ads["V1"].calls), 1)
        b = self.run_task("What is 2+2?", ads, arm="B", job_dir=self.dir / "b")
        self.assertEqual((b["route"], b["answer"]), ("SOLO_LAPTOP", "Solo answer from the laptop."))
        self.assertEqual(list(b["tokens"]), ["L1"])

    def test_arm_a_scrubs_names(self):
        ads = make_ads(worker=lambda p: "Say hi to P_1.")
        rep = self.run_task("Write a note to Sam", ads, arm="A", names=("Sam",))
        self.assertNotIn("Sam", ads["V1"].calls[0]["prompt"])
        self.assertEqual(rep["answer"], "Say hi to Sam.")


class Privacy(Base):
    def test_privacy_gate_hit_stops_the_step_and_goes_solo(self):
        def guard(payload, route="split", worker=None):
            if "Zed" in json.dumps(payload):
                raise adapters.Refused("a name on the deny list")
            return payload
        ads = make_ads()
        for i in (1, 2, 3):
            ads[f"V{i}"] = Fake(f"V{i}", worker_answer, family="small", size_b=2, roles=("step", "check"),
                                leaves_home=True, guard=guard)
        rep = self.run_task("Compare Zed's heat pump and a gas furnace: upfront cost, running cost, lifespan.",
                            ads, arm="D")
        self.assertIn("privacy", rep["tags"])
        self.assertTrue(rep["fallback"])
        self.assertEqual(rep["answer"], "Solo answer from the laptop.")
        self.assertFalse(any(ads[f"V{i}"].calls for i in (1, 2, 3)))      # refused before sending


    def test_slot_value_never_reaches_a_model_even_in_an_unscrubbed_card(self):
        ads = make_ads()
        card = {"card": "task.v1", "id": "c1", "level": 3, "kind": "CHAT", "route": "SOLO_LAPTOP",
                "goal": "Write a note to Sam about the same plan", "budget_s": 60}
        rep = self.run_task(card, ads, arm="B", slots={"P_1": "Sam"})
        self.assertIn("privacy", rep["tags"])
        self.assertEqual(ads["L1"].calls, [])                                # refused before sending
        rep = self.run_task(dict(card, goal="Write a note to P_1 about the same plan"), ads, arm="B",
                            slots={"P_1": "Sam"}, job_dir=self.dir / "job2")
        self.assertEqual(rep["tags"], [])                                    # "same" is not "Sam"
        self.assertEqual(len(ads["L1"].calls), 1)


class Context(Base):
    def test_fit_context_cuts_longest_first(self):
        got = splitrun.fit_context({"s1": "a" * 50, "s2": "b" * 1000, "s3": "c" * 400}, 650)
        self.assertEqual(got["s1"], "a" * 50)                                # short answers stay whole
        self.assertLessEqual(sum(len(v) for v in got.values()), 650)
        self.assertTrue(got["s2"].endswith(splitrun.CUT) and got["s3"].endswith(splitrun.CUT))
        self.assertEqual(len(got["s2"]), len(got["s3"]))
        self.assertEqual(splitrun.fit_context({"s1": "x"}, 10), {"s1": "x"})

    def test_dep_answers_fit_the_steps_ctx_tokens(self):
        job = splitrun.Job(make_ads(), job_dir=self.dir / "j")
        job.answers = {"s1": "word " * 4000}
        small = contract.step("s2", "draft", "use s1", deps=["s1"], ctx_tokens=512, max_tokens=100)
        prompt = contract.render(small, job.dep_answers(small))
        self.assertLessEqual(len(prompt), 512 * splitrun.CHARS_PER_TOKEN)
        self.assertIn(splitrun.CUT, prompt)
        big = contract.step("s3", "draft", "use s1", deps=["s1"], ctx_tokens=8192, max_tokens=100)
        self.assertEqual(job.dep_answers(big)["s1"], "word " * 4000)


class ChainsAndPower(Base):
    def test_chain_exhaustion_mid_run_switches_member(self):
        state = self.dir / "chain.json"
        groq = [Fake(f"V{i}/groq", None, family="gpt-oss", size_b=2) for i in (1, 2, 3)]
        haiku = [Fake(f"V{i}/haiku", None, family="claude", size_b=2) for i in (1, 2, 3)]
        n = {"groq": 0}
        lock = threading.Lock()

        def groq_answer(p):
            with lock:
                n["groq"] += 1
                if n["groq"] > 2:
                    raise Exhausted("daily cap", until=time.time() + 3600)
            return worker_answer(p)
        for g in groq:
            g.answer = groq_answer
        for h in haiku:
            h.answer = worker_answer
        ads = make_ads()
        for i in (1, 2, 3):
            ads[f"V{i}"] = Chain(f"V{i}", [groq[i - 1], haiku[i - 1]], state_path=state, size_b=2,
                                 roles=("step", "check"))
        rep = self.run_task(RESEARCH, ads, arm="D")
        self.assertFalse(rep["fallback"], rep)
        self.assertTrue(all(s["status"] == "done" for s in rep["steps"].values()))
        self.assertTrue(sum(len(h.calls) for h in haiku) > 0)
        self.assertTrue(json.loads(state.read_text()))            # the exhausted member is remembered

    def test_power_gate_never_more_than_three_phones(self):
        gate = waves.Gate(max_active=3, gap_s=0, gpu=lambda: False)
        live = {"n": 0, "peak": 0}
        lock = threading.Lock()

        def phone_answer(p):
            with lock:
                live["n"] += 1
                live["peak"] = max(live["peak"], live["n"])
            time.sleep(0.05)
            with lock:
                live["n"] -= 1
            return worker_answer(p)
        ads = make_ads()
        for i in (1, 2, 3):
            del ads[f"V{i}"]
        phones = []
        for i in range(1, 7):
            f = Fake(f"P{i}", phone_answer, family="small", size_b=2, roles=("step", "check"))
            f.phone = True
            phones.append(f)
            ads[f.id] = f
        rep = self.run_task(RESEARCH, ads, arm="D", gate=gate)
        self.assertFalse(rep["fallback"], rep)
        self.assertLessEqual(live["peak"], 3)
        self.assertEqual(len(gate.started), sum(len(p.calls) for p in phones))   # every phone call went through it
        self.assertGreaterEqual(len(gate.started), 8)


class Resume(Base):
    def test_resume_after_crash_keeps_verified_steps(self):
        class Crash(BaseException):
            pass

        def crashing(p):
            if p.startswith("Write the final answer"):
                raise Crash()
            return laptop_answer(p)
        ads = make_ads(laptop=crashing)
        jd = self.dir / "crash"
        with self.assertRaises(Crash):
            self.run_task(RESEARCH, ads, arm="D", job_dir=jd)
        kinds = [e["kind"] for e in splitlog.load(jd)]
        self.assertNotIn("done", kinds)
        self.assertEqual(kinds.count("step"), 4)
        ads2 = make_ads()
        rep = splitrun.resume(jd, ads2)
        self.assertFalse(rep["fallback"], rep)
        self.assertIn("upfront cost", rep["answer"])
        self.assertFalse(any(getattr(ads2[v], "calls") for v in ("V1", "V2", "V3")))    # no step ran again
        self.assertEqual(rep["job"], splitlog.load(jd)[0]["job"])
        again = splitrun.resume(jd, make_ads())                       # finished: the saved report comes back
        self.assertEqual(again["job"], rep["job"])
        self.assertEqual(again["answer"], rep["answer"])

    def test_resume_fills_slots_when_given(self):
        class Crash(BaseException):
            pass

        def crashing(p):
            if p.startswith("Write the final answer"):
                raise Crash()
            return laptop_answer(p)
        jd = self.dir / "crash2"
        with self.assertRaises(Crash):
            self.run_task(PERSONAL, make_ads(laptop=crashing), arm="D", job_dir=jd, names=("Sam",))
        rep = splitrun.resume(jd, make_ads(), slots={"P_1": "Sam"})
        self.assertIn("Sam", rep["answer"])


class Logs(Base):
    def test_every_call_logged_with_tokens_and_safe_discord_lines(self):
        outbox = self.dir / "outbox.jsonl"
        ads = make_ads()
        rep = self.run_task(PERSONAL, ads, arm="D", names=("Sam",), outbox=outbox)
        evs = splitlog.load(self.dir / "job")
        calls = [e for e in evs if e["kind"] == "call"]
        n_calls = sum(len(a.calls) for a in ads.values() if hasattr(a, "calls")) + 1      # + the code step
        self.assertEqual(len(calls), n_calls)
        self.assertEqual(evs[-1]["kind"], "done")
        self.assertEqual(sum(1 for e in evs if e["kind"] == "tokens"), n_calls)
        lines = [json.loads(x)["text"] for x in outbox.read_text().splitlines()]
        self.assertTrue(lines)
        for x in lines:
            self.assertNotIn("Sam", x)
            self.assertNotIn("dentist", x)
        self.assertEqual(rep["job_dir"], str(self.dir / "job"))

    def test_default_job_dir(self):
        p = splitrun.default_job_dir("j-1")
        self.assertEqual(p.name, "j-1")
        self.assertEqual(p.parent.name, "jobs")


class Cli(Base):
    def test_cli_runs_with_a_profile(self):
        cfg = {"profiles": {"t": {"adapters": [{"id": "code", "type": "code"}]}}}
        f = self.dir / "a.json"
        f.write_text(json.dumps(cfg))
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = splitrun.main(["What is 2+2?", "--config", str(f), "--profile", "t", "--arm", "B",
                                "--job-dir", str(self.dir / "cli"), "--json"])
        self.assertEqual(rc, 0)
        rep = json.loads(out.getvalue())
        self.assertEqual(rep["route"], "SOLO_LAPTOP")
        self.assertIn("route", rep["tags"])                         # no laptop model in this profile

    def test_cli_dry_runs_offline(self):
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = splitrun.main(["Compare a heat pump and a gas furnace: upfront cost, running cost, lifespan.",
                                "--dry", "--arm", "D", "--job-dir", str(self.dir / "dry"), "--json"])
        self.assertEqual(rc, 0)
        rep = json.loads(out.getvalue())
        self.assertEqual(rep["route"], "SPLIT")
        self.assertTrue(rep["simulated"])
        self.assertTrue(rep["answer"])


if __name__ == "__main__":
    unittest.main()
