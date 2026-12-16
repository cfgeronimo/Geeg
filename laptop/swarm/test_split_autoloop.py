"""Tests for split/autoloop.py: the closed, always-on test loop (all offline: split/fakeclaude.py for Claude,
splitarms' scripted adapters for the phones and the laptop, an injected clock, temp folders only)."""
import json
import os
import re
import socket
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from split import autoloop as al
from split import splitrun
from split.fakeclaude import BudgetExhausted, FakeClaudeApi

NOW = time.mktime((2026, 12, 16, 12, 0, 0, 0, 0, -1))
DAY = 86400.0
WIDE = ("Plan a made-up picnic for four friends: list the food, work out the total cost at 3 dollars each, and "
        "write a short invite.")


class PowerCut(BaseException):
    """The process dies (not an Exception: nothing in the loop may swallow it)."""


class Clock:
    def __init__(self, t=NOW):
        self.t, self.slept = float(t), []

    def time(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


def bank_cases():
    return [
        {"id": "t-code", "area": "coding", "level": 4, "say": "Write the made-up helper", "expect": {"all": ["dry"]}},
        {"id": "t-open4", "area": "chat", "level": 4, "say": "Talk about the pretend beach day", "rubric": "natural"},
        {"id": "t-open2", "area": "chat", "level": 2, "say": "say hi to Testy", "rubric": "natural"},
        {"id": "t-fail", "area": "complexity", "level": 5, "say": "Order the made-up chores", "expect": {"any": ["zzz"]}},
    ]


JUDGE_ROLES = ("cheap_judge", "top_judge", "safety_judge")


def distinct_judges(path: Path) -> dict:
    """{role: model} for the three judge roles as `path` (the temp roles.json GEEG_ROLES points at) gives them. When
    two of them share a model (the built-in picks may), roles.json is written so each gets its own, so a test can
    still tell the routes apart by model."""
    got = {r: al.models.role(r, path) for r in JUDGE_ROLES}
    if len({v["model"] for v in got.values()}) < len(JUDGE_ROLES):
        try:
            over = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            over = {}
        used, spare = set(), [m for m in al.models.MODELS if m not in {v["model"] for v in got.values()}]
        for r in JUDGE_ROLES:
            if got[r]["model"] in used:
                over[r] = {"model": spare.pop(0), "effort": got[r]["effort"]}
            else:
                used.add(got[r]["model"])
        path.write_text(json.dumps(over), encoding="utf-8")
        got = {r: al.models.role(r, path) for r in JUDGE_ROLES}
    assert len({v["model"] for v in got.values()}) == len(JUDGE_ROLES), got
    return {r: v["model"] for r, v in got.items()}


def judge_reply(score):
    return json.dumps({"score": score, "pass": score >= 3, "cause": "" if score >= 3 else "reasoning step",
                       "why": "made-up verdict"})


class Responder:
    """Scripted Claude: the planner, the case writer and the judges answer by their system text; others get the
    fake's default."""

    def __init__(self, plan=None, cases=None, cheap=3, top=4):
        self.plan, self.cases, self.cheap, self.top = plan, cases, cheap, top
        self.seen = []

    def __call__(self, req):
        sysm = req.get("system") or ""
        if "NEXT BATCH PLANNER" in sysm:
            self.seen.append(("planner", req["model"]))
            return json.dumps(self.plan) if self.plan is not None else None
        if "CASE WRITER" in sysm:
            self.seen.append(("writer", req["model"]))
            return json.dumps({"cases": self.cases or []})
        if "judge for Geeg" in sysm:
            self.seen.append(("judge", req["model"]))
            cheap = al.models.role("cheap_judge")["model"]        # roles.json via GEEG_ROLES (a temp file)
            return judge_reply(self.cheap if req["model"] == cheap else self.top)
        return None


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.root = self.dir / "split"
        self.outbox = self.dir / "outbox"
        self.bank = self.dir / "evalloop" / "bank"
        self.bank.mkdir(parents=True)
        (self.bank / "cases.jsonl").write_text("".join(json.dumps(c) + "\n" for c in bank_cases()), encoding="utf-8")
        (self.bank / "rubrics.json").write_text(json.dumps({"natural": {"v": 1, "text": "sounds natural"}}),
                                                encoding="utf-8")
        self.failures = self.dir / "failures.jsonl"
        env = {"GEEG_SPLIT_ROOT": str(self.root), "GEEG_DISCORD_OUTBOX": str(self.outbox),
               "GEEG_ROOT": str(self.dir / "geeg"), "GEEG_SPLITLOOP_PORT": "0", "GEEG_ROLES": str(self.dir / "roles.json")}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)
        self.clock = Clock()

    def loop(self, api=None, **kw):
        kw.setdefault("settings", {"cases_per_batch": 4, "budget_s": 60})
        return al.AutoLoop(self.root, api=api, clock=self.clock, dry=True, bank=self.bank, failures=self.failures,
                           outbox=self.outbox, **kw)

    def outbox_files(self, prefix=""):
        return sorted(p.name for p in self.outbox.glob(f"{prefix}*.md")) if self.outbox.exists() else []

    def history(self):
        return al.read_jsonl(self.root / "history.jsonl")


class ControlTests(Base):
    def test_play_stop_pause_and_state(self):
        c = al.Control(self.root, clock=self.clock)
        s = c.state()
        self.assertEqual(s["state"], "stopped")
        for k in ("state", "since", "by", "reason", "heartbeat", "pid", "batch", "last_report", "spent_usd", "queue"):
            self.assertIn(k, s)
        c.stop("app")
        self.assertTrue((self.root / "loop.stop").exists())
        c.play("app")
        self.assertFalse((self.root / "loop.stop").exists())
        s = c.state()
        self.assertEqual((s["state"], s["by"], s["since"]), ("playing", "app", NOW))
        c.pause("discord", "lunch")
        s = c.state()
        self.assertEqual((s["state"], s["by"], s["reason"]), ("paused", "discord", "lunch"))
        self.assertEqual(json.loads((self.root / "control.json").read_text())["state"], "paused")
        self.assertEqual(list(self.root.glob(".*.tmp")), [])        # atomic writes leave no temp files

    def test_queue_counts_open_cfg_yes_items(self):
        y = al.CfgYes(self.root, clock=self.clock)
        a = y.add("model_swap", "swap P3 to a 4B model", "it passed more")
        y.add("download", "download a model file", "")
        self.assertEqual(al.Control(self.root).state()["queue"], 2)
        y.answer(a, True, "cfg")
        self.assertEqual(al.Control(self.root).state()["queue"], 1)

    def test_cli_play_stop_status(self):
        with mock.patch("sys.stdout"):
            al.main(["play", "--root", str(self.root)])
            self.assertEqual(al.Control(self.root).state()["state"], "playing")
            al.main(["stop", "--root", str(self.root)])
            self.assertEqual(al.Control(self.root).state()["state"], "stopped")
            self.assertEqual(al.main(["status", "--root", str(self.root)]), 0)

    def test_windows_path_refused_off_windows(self):
        if os.name == "nt":
            self.skipTest("only off Windows")
        with self.assertRaises(RuntimeError):
            al.Control(r"C:\Geeg\split")


class SingleInstanceTests(Base):
    def free_port(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        p = s.getsockname()[1]
        s.close()
        return p

    def test_port_bind_keeps_one_copy(self):
        port = self.free_port()
        a = al.Instance(self.root, port)
        self.assertTrue(a.acquire())
        try:
            self.assertFalse(al.Instance(self.root, port).acquire())
            self.assertEqual(al.run(self.root, once=True, clock=self.clock, port=port, dry=True), 0)
            self.assertIn("already_running", (self.root / "logs" / "autoloop.log").read_text())
            self.assertFalse((self.root / "control.json").exists() and
                             al.Control(self.root).state().get("heartbeat"))   # the second copy did no turn
        finally:
            a.release()
        b = al.Instance(self.root, port)
        self.assertTrue(b.acquire())
        b.release()
        self.assertFalse((self.root / "loop.lock").exists())

    def test_pid_lock_without_port(self):
        al.write_json(self.root / "loop.lock", {"pid": os.getppid()})
        self.assertFalse(al.Instance(self.root, None).acquire())
        al.write_json(self.root / "loop.lock", {"pid": 999999999})          # dead pid: taken over
        i = al.Instance(self.root, None)
        self.assertTrue(i.acquire())
        self.assertEqual(json.loads((self.root / "loop.lock").read_text())["pid"], os.getpid())
        i.release()


class CycleTests(Base):
    def test_stopped_loop_idles_and_beats(self):
        lp = self.loop()
        self.assertEqual(lp.turn(), "stopped")
        self.assertEqual(al.Control(self.root).state()["heartbeat"], NOW)
        self.assertFalse((self.root / "history.jsonl").exists())

    def test_one_batch_end_to_end_with_grading_and_report(self):
        r = Responder(plan={"focus_areas": ["chat"], "rerun_case_ids": ["t-fail", "t-open2", "nope"], "new_cases": [],
                            "subject_models": ["claude-haiku-5-5", "gpt-9"], "prompt_changes": [], "needs_yes": [],
                            "notes": "chat next"}, cheap=2, top=4)
        js = distinct_judges(self.dir / "roles.json")
        api = FakeClaudeApi(r, budget_usd=None, clock=self.clock.time)
        lp = self.loop(api)
        lp.ctl.play("app")
        self.assertEqual(lp.turn(), "batch_done")
        h = self.history()
        self.assertEqual(len(h), 1)
        self.assertEqual(h[0]["profile"], "subject_haiku_5_5")
        self.assertIn("t-fail", h[0]["failed_cases"])
        self.assertFalse((self.root / "checkpoint.json").exists())
        done = json.loads((self.root / "batches" / h[0]["batch"] / "checkpoint.done.json").read_text())
        rows = done["rows"]
        self.assertTrue(all(x["simulated"] for x in rows))
        # grading: code checks first; level 4 open -> top judge; level 2 open -> cheap, a 2 escalates to top
        code = [x for x in rows if x["case"] == "t-code"]
        self.assertTrue(all(x["grade"] == "expect" for x in code))
        l4 = [x for x in rows if x["case"] == "t-open4" and x.get("judged") is True]
        self.assertTrue(l4 and all(x["judge"] == js["top_judge"] and x["judge_route"] == "level" for x in l4))
        l2 = [x for x in rows if x["case"] == "t-open2" and x.get("judged") is True]
        self.assertTrue(l2 and all(x["judge_route"] == "score" and x["score"] == 4
                                   and x["judge"] == js["top_judge"] for x in l2))   # escalated to top_judge
        self.assertIn(("judge", js["cheap_judge"]), r.seen)
        self.assertIn(("judge", js["top_judge"]), r.seen)
        self.assertNotIn(("judge", js["safety_judge"]), r.seen)              # no must/safety case in this batch
        self.assertIn(("planner", al.models.role("next_batch_planner")["model"]), r.seen)
        # N4: rows/*/split_results.jsonl carry the judges' grades too, so every result file agrees
        files = sorted((self.root / "batches" / h[0]["batch"] / "rows").glob("*/split_results.jsonl"))
        on_disk = {(x["run"], x["case"], x["arm"]): x for f in files for x in al.read_jsonl(f)}
        self.assertEqual(len(on_disk), len(rows))
        judged = [x for x in rows if x.get("judged") is True]
        self.assertTrue(judged)
        for x in judged:
            y = on_disk[(x["run"], x["case"], x["arm"])]
            self.assertIsNotNone(y["pass"])
            self.assertEqual({k: y.get(k) for k in ("pass", "score", "judge", "judge_route", "grade")},
                             {k: x.get(k) for k in ("pass", "score", "judge", "judge_route", "grade")})
        self.assertFalse([f for f in files for p in f.parent.iterdir() if p.name.endswith(".tmp")])
        self.assertFalse([y for y in on_disk.values() if y.get("grade") == "open" and y.get("judged") is True])
        self.assertEqual(lp.sync_results(done), 0)                       # idempotent: a resume rewrites nothing
        # the report: cfg's layout, in reports/ and the outbox, no answers in it
        rep = (self.outbox / f"report-{h[0]['batch']}.md").read_text()
        for head in ("Verdict:", "## What we tested", "## Results", "## What got better", "## Problems",
                     "## Decisions", "## Tokens and $", "## Questions and decisions for you"):
            self.assertIn(head, rep)
        self.assertEqual(rep, (self.root / "reports" / f"report-{h[0]['batch']}.md").read_text())
        self.assertNotIn("Dry laptop answer", rep)
        self.assertIn("unknown case 'nope' dropped", rep)
        self.assertFalse(self.outbox_files("dev-"))                      # cfg 19:46Z: only full reports in Discord
        self.assertTrue(list((self.root / "devlog").glob("dev-*.md")))
        st = al.Control(self.root).state()
        self.assertEqual(st["last_report"], str(self.root / "reports" / f"report-{h[0]['batch']}.md"))
        self.assertGreater(st["spent_usd"], 0)
        log = (self.root / "logs" / "autoloop.log").read_text().splitlines()
        self.assertTrue(log and all(re.match(r"^\d\d:\d\d:\d\d [A-Z]+ \S+ \S+( \S+=.*)?$", ln) for ln in log))

    def test_trial_cases_cfg_yes_queue_and_scrub(self):
        plan = {"focus_areas": ["coding"], "rerun_case_ids": [], "subject_models": [], "notes": "",
                "new_cases": [{"area": "tasks", "level": 4, "idea": "a made-up picnic plan"}],
                "prompt_changes": [{"target": "prompts/split/plan.trap.v1.txt", "change": "ask for tests first",
                                    "why": "write to sam.sample@example.com or 555 010 0199"}],
                "needs_yes": [{"kind": "model_swap", "what": "put the 4B model on P3", "why": "it passed more"}]}
        new = [{"say": WIDE, "ideal": "food, 12 dollars, invite", "level": 4, "tag": "reasoning step",
                "expect": {"all": ["12"], "any": [], "none": []}, "tests": ""},
               {"say": "hi", "ideal": "", "level": 2, "tag": "x", "expect": {"all": [], "any": [], "none": []},
                "tests": ""}]
        api = FakeClaudeApi(Responder(plan=plan, cases=new), budget_usd=None, clock=self.clock.time)
        lp = self.loop(api)
        lp.ctl.play("app")
        lp.turn()
        batch = self.history()[0]["batch"]
        trials = al.read_jsonl(self.root / "cases" / "proposed" / f"{batch}.jsonl")
        self.assertEqual(len(trials), 1)                       # the level-2 one broke the bank's rules
        self.assertTrue(trials[0]["trial"] and trials[0]["set"] == "trial")
        done = json.loads((self.root / "batches" / batch / "checkpoint.done.json").read_text())
        self.assertTrue(any(x.get("trial") and x["case"] == trials[0]["id"] for x in done["rows"]))
        self.assertNotIn(trials[0]["id"], (self.bank / "cases.jsonl").read_text())   # the bank is untouched
        items = al.CfgYes(self.root).items()
        kinds = sorted(d["kind"] for d in items.values())
        self.assertEqual(kinds, ["bank_add", "model_swap", "prompt_change"])
        self.assertEqual(self.outbox_files("report-yes-"), [])            # no single request posts in Discord
        text = (self.root / "for_cfg.md").read_text() + "".join((self.outbox / f).read_text() for f in self.outbox_files("report-"))
        self.assertEqual(sum(1 for i in items if i in text), 3)
        self.assertNotIn("sam.sample@example.com", text)
        self.assertNotIn("555 010 0199", text)
        self.assertIn("P_1", text)
        self.assertTrue((self.root / "proposals" / f"{batch}-prompts.md").exists())
        self.assertIn("ask for tests first", (self.root / "proposals" / f"{batch}-prompts.md").read_text())
        # the same open items are not queued or posted twice; the report asks cfg about them
        rep = (self.outbox / f"report-{batch}.md").read_text()
        self.assertIn("## Questions and decisions for you", rep)
        self.assertIn("y0002 (model swap)", rep)
        self.clock.t += 600
        lp.turn()
        self.assertEqual(self.outbox_files("report-yes-"), [])          # never posted one by one (cfg 19:46Z)
        self.assertEqual(len(al.CfgYes(self.root).items()), 4)           # only the second batch's new bank_add
        self.assertEqual(sum(1 for d in al.CfgYes(self.root).items().values() if d["kind"] == "model_swap"), 1)

    def test_cfg_yes_trial_counts_come_from_the_files(self):
        """N5: the planner asked to bank "the three new trial case ideas" while the batch ran none. The yes queue
        and the report say what the files say: proposed vs ran, with ids, never the planner's prose."""
        plan = {"focus_areas": ["coding"], "rerun_case_ids": [], "subject_models": [], "notes": "",
                "new_cases": [{"area": "tasks", "level": 4, "idea": "a made-up picnic plan"}],
                "prompt_changes": [],
                "needs_yes": [{"kind": "other", "what": "bank the three new trial case ideas", "why": "they look good"},
                              {"kind": "model_swap", "what": "put the 4B model on P3", "why": "it passed more"}]}
        bad = [{"say": "hi", "ideal": "", "level": 2, "tag": "x", "expect": {"all": [], "any": [], "none": []},
                "tests": ""}]                           # the writer's only case breaks the bank's rules: 0 trials
        api = FakeClaudeApi(Responder(plan=plan, cases=bad), budget_usd=None, clock=self.clock.time)
        lp = self.loop(api)
        lp.ctl.play("app")
        self.assertEqual(lp.turn(), "batch_done")
        h = self.history()[0]
        self.assertEqual((h["trial_cases"], h["trial_cases_ran"]), (0, 0))
        items = list(al.CfgYes(self.root).items().values())
        self.assertEqual([d["kind"] for d in items], ["model_swap"])
        text = " ".join(d["what"] for d in items) + "".join((self.outbox / f).read_text()
                                                            for f in self.outbox_files("report-yes-"))
        self.assertNotIn("three", text)
        rep = (self.outbox / f"report-{h['batch']}.md").read_text()
        self.assertIn("Trial cases (made up, not in the bank): none proposed, 0 ran.", rep)
        self.assertIn("planner yes item(s) about banking trial cases dropped", rep)
        self.assertNotIn("New cases ran as trial cases only", rep)

        # a batch whose trial case did run: one bank_add naming it, with counts from the file and the rows
        self.clock.t += 600
        good = [{"say": WIDE, "ideal": "food, 12 dollars, invite", "level": 4, "tag": "reasoning step",
                 "expect": {"all": ["12"], "any": [], "none": []}, "tests": ""}]
        api2 = FakeClaudeApi(Responder(plan=plan, cases=good), budget_usd=None, clock=self.clock.time)
        lp2 = self.loop(api2)
        self.assertEqual(lp2.turn(), "batch_done")
        h2 = self.history()[1]
        ids = [c["id"] for c in al.read_jsonl(self.root / "cases" / "proposed" / f"{h2['batch']}.jsonl")]
        self.assertEqual(len(ids), 1)
        self.assertEqual((h2["trial_cases"], h2["trial_cases_ran"]), (1, 1))
        bank = [d for d in al.CfgYes(self.root).items().values() if d["kind"] == "bank_add"]
        self.assertEqual(len(bank), 1)
        self.assertEqual(bank[0]["what"], f"add 1 trial case to the bank: {ids[0]} "
                                          f"(cases/proposed/{h2['batch']}.jsonl: 1 proposed, 1 ran)")
        rep2 = (self.outbox / f"report-{h2['batch']}.md").read_text()
        self.assertIn(f"1 proposed ({ids[0]}), 1 ran ({ids[0]}).", rep2)
        self.assertIn(f"{bank[0]['id']} (bank add)", rep2)
        self.assertIn(bank[0]["id"], (self.root / "for_cfg.md").read_text())
        lp2.ask_bank_add(json.loads((self.root / "batches" / h2["batch"] / "checkpoint.done.json").read_text()),
                         lp2.trial_facts(json.loads((self.root / "batches" / h2["batch"] /
                                                     "checkpoint.done.json").read_text())))
        self.assertEqual(sum(1 for d in al.CfgYes(self.root).items().values() if d["kind"] == "bank_add"), 1)

    def test_scrub_hides_contact_details_and_names(self):
        t = al.scrub("mail sam@example.com, call 555 010 0199, ask Robin", names=("Robin",))
        self.assertNotIn("sam@example.com", t)
        self.assertNotIn("555 010 0199", t)
        self.assertNotIn("Robin", t)


class InboxTests(Base):
    def put(self, name, d):
        (self.root / "inbox").mkdir(parents=True, exist_ok=True)
        (self.root / "inbox" / name).write_text(json.dumps(d) if not isinstance(d, str) else d, encoding="utf-8")

    def test_commands_applied_then_deleted(self):
        lp = self.loop(settings={"cases_per_batch": 1})
        iid = lp.yes.add("download", "download a model", "")
        self.put("01.json", {"cmd": "pause", "by": "discord", "reason": "dinner"})
        lp.read_inbox()
        self.assertEqual(lp.ctl.state()["state"], "paused")
        self.assertEqual(lp.ctl.state()["reason"], "dinner")
        self.put("02.json", {"cmd": "yes", "id": iid, "by": "cfg"})
        self.put("03.json", {"cmd": "no", "id": "y9999", "by": "cfg"})
        self.put("04.json", {"cmd": "status", "by": "cfg"})
        self.put("05.json", {"cmd": "stop", "by": "cfg"})
        self.put("06.json", "{not json")
        os.utime(self.root / "inbox" / "06.json", (time.time() - 60, time.time() - 60))
        lp.read_inbox()
        self.assertEqual(list((self.root / "inbox").glob("*.json")), [])
        self.assertEqual(lp.ctl.state()["state"], "stopped")
        self.assertTrue((self.root / "loop.stop").exists())
        self.assertEqual(al.CfgYes(self.root).items()[iid]["status"], "yes")
        lines = " ".join(f.read_text() for f in (self.root / "devlog").glob("dev-*.md"))
        self.assertIn("Split loop status:", lines)
        self.assertIn("no queued item", lines)
        self.assertIn("inbox_bad", (self.root / "logs" / "autoloop.log").read_text())
        self.put("07.json", {"cmd": "play", "by": "discord"})
        self.assertEqual(lp.turn(), "batch_done")                      # play from Discord runs a batch
        self.assertFalse((self.root / "loop.stop").exists())

    def test_young_half_written_file_waits(self):
        lp = self.loop()
        self.put("x.json", "{half")
        lp.read_inbox()
        self.assertTrue((self.root / "inbox" / "x.json").exists())


class ResumeTests(Base):
    def test_crash_mid_batch_resumes_from_checkpoint(self):
        real = splitrun.run_task
        calls, crash = [], [True]

        def crashing(text, ads, **kw):
            calls.append((text, kw["arm"]))
            if text == "Talk about the pretend beach day" and kw["arm"] == "C" and crash[0]:
                raise PowerCut("power cut")                     # the process dies mid-case
            return real(text, ads, **kw)

        api = FakeClaudeApi(Responder(), budget_usd=None, clock=self.clock.time)
        lp = self.loop(api)
        lp.ctl.play("app")
        with mock.patch.object(al.splitrun, "run_task", crashing), self.assertRaises(PowerCut):
            lp.turn()
        cp = json.loads((self.root / "checkpoint.json").read_text())
        i = cp["index"]
        self.assertEqual(cp["items"][i]["case"]["id"], "t-open4")
        self.assertEqual(cp["tries"][str(i)], 1)
        self.assertEqual(len({r["case"] for r in cp["rows"]}), i)       # partial results kept
        done_before = {r["case"] for r in cp["rows"]}
        # a new process: the unfinished batch goes on, finished cases are skipped, finished arms resume
        calls.clear()
        crash[0] = False
        resumed = []
        real_resume = splitrun.resume

        def spy_resume(jd, ads, **kw):
            resumed.append(Path(jd).name)
            return real_resume(jd, ads, **kw)

        with mock.patch.object(al.splitrun, "run_task", crashing), mock.patch.object(al.splitrun, "resume", spy_resume):
            lp2 = self.loop(api)
            self.assertEqual(lp2.turn(), "batch_done")
        self.assertFalse(any(t == c["say"] for t, _ in calls for c in bank_cases() if c["id"] in done_before))
        self.assertEqual(sorted(resumed), ["t-open4-A", "t-open4-B"])
        h = self.history()
        self.assertEqual(len(h), 1)
        self.assertEqual(h[0]["batch"], cp["batch"])
        done = json.loads((self.root / "batches" / cp["batch"] / "checkpoint.done.json").read_text())
        self.assertEqual(len(done["rows"]), 4 * len(done["items"]))

    def test_case_that_keeps_crashing_is_skipped(self):
        def always(text, ads, **kw):
            if text == "Order the made-up chores":
                raise PowerCut("crash")
            return {"answer": "dry", "simulated": True}

        api = FakeClaudeApi(Responder(), budget_usd=None, clock=self.clock.time)
        with mock.patch.object(al.splitrun, "run_task", always):
            for _ in range(al.MAX_TRIES):
                lp = self.loop(api)
                lp.ctl.play("app")
                with self.assertRaises(PowerCut):
                    lp.turn()
            self.assertEqual(self.loop(api).turn(), "batch_done")
        rows = json.loads(next((self.root / "batches").glob("*/checkpoint.done.json")).read_text())["rows"]
        bad = [r for r in rows if r["case"] == "t-fail"]
        self.assertTrue(bad and all("skipped" in r["error"] for r in bad))

    def test_stop_mid_batch_then_play_resumes(self):
        real = splitrun.run_task
        lp = self.loop(FakeClaudeApi(Responder(), budget_usd=None, clock=self.clock.time))
        lp.ctl.play("app")
        n = []

        def stopping(text, ads, **kw):
            n.append(1)
            if len(n) == 5:
                al.Control(self.root).stop("discord")
            return real(text, ads, **kw)

        with mock.patch.object(al.splitrun, "run_task", stopping):
            self.assertEqual(lp.turn(), "interrupted")
        self.assertTrue((self.root / "checkpoint.json").exists())
        self.assertEqual(lp.turn(), "stopped")
        lp.ctl.play("app")
        self.assertEqual(lp.turn(), "batch_done")
        self.assertEqual(len(self.history()), 1)


class MoneyTests(Base):
    def test_budget_exhausted_switches_to_free_and_posts_once(self):
        api = FakeClaudeApi(Responder(), budget_usd=0.000001, clock=self.clock.time)
        lp = self.loop(api)
        lp.ctl.play("app")
        self.assertEqual(lp.turn(), "batch_done")
        h = self.history()[0]
        self.assertTrue(h["free"])
        done = json.loads((self.root / "batches" / h["batch"] / "checkpoint.done.json").read_text())
        self.assertTrue(done["rows"] and all(r["profile"] == "groq_then_claude+groq-only" for r in done["rows"]))
        self.assertEqual({r["arm"] for r in done["rows"]}, {"A", "B", "D"})
        self.assertEqual(lp.runtime()["credit_out_day"], al._day(NOW))
        credit = [f for f in (self.root / "devlog").glob("dev-*.md") if "credit" in f.read_text()]
        self.assertEqual(len(credit), 1)
        self.clock.t += 600
        self.assertEqual(lp.turn(), "batch_done")                       # the loop keeps going, free
        credit = [f for f in (self.root / "devlog").glob("dev-*.md") if "credit" in f.read_text()]
        self.assertEqual(len(credit), 1)
        self.assertEqual(al.Control(self.root).state()["state"], "playing")

    def test_credit_out_mid_batch_reruns_case_on_free_profile(self):
        api = FakeClaudeApi(Responder(), budget_usd=None, clock=self.clock.time)
        lp = self.loop(api)
        lp.ctl.play("app")
        real = splitrun.run_task
        n = []

        def spend_out(text, ads, **kw):
            n.append(1)
            if len(n) == 6:
                api.budget = 0.0                                        # the credit runs out mid-case
            return real(text, ads, **kw)

        with mock.patch.object(al.splitrun, "run_task", spend_out):
            self.assertEqual(lp.turn(), "batch_done")
        rows = json.loads(next((self.root / "batches").glob("*/checkpoint.done.json")).read_text())["rows"]
        by_case = {}
        for r in rows:
            by_case.setdefault(r["case"], set()).add(r["profile"])
        self.assertTrue(all(len(p) == 1 for p in by_case.values()))      # no half-paid case kept
        self.assertIn("groq_then_claude+groq-only", {next(iter(p)) for p in by_case.values()})

    def test_nothing_runs_pauses_then_plays_next_day(self):
        api = FakeClaudeApi(Responder(), budget_usd=0.0, clock=self.clock.time)
        lp = self.loop(api, ads_for=lambda combo, meter: None)
        lp.ctl.play("app")
        self.assertEqual(lp.turn(), "interrupted")
        s = al.Control(self.root).state()
        self.assertEqual((s["state"], s["by"]), ("paused", "loop"))
        self.assertIn("nothing can run", s["reason"])
        self.assertTrue((self.root / "checkpoint.json").exists())
        self.assertEqual(lp.turn(), "paused")
        self.clock.t += DAY
        lp.ads_for = None
        api.budget = None
        self.assertEqual(lp.turn(), "batch_done")
        self.assertEqual(al.Control(self.root).state()["state"], "playing")

    def test_rate_limit_frees_one_case_only(self):
        lp = self.loop()
        cp = {"index": 2, "notes": [], "batch": "b1"}
        lp.go_free(cp, "rate_limited")
        self.assertFalse(cp.get("free"))
        self.assertTrue(lp.is_free(cp))
        cp["index"] = 3
        self.assertFalse(lp.is_free(cp))                               # the next case is paid again
        lp.on_rate_limit("t")
        lp.pause_nothing_runs(cp, "no adapters")
        s = al.Control(self.root).state()
        self.assertLess(s["resume_after"], self.clock.t + 3600)         # after the backoff, not at midnight
        lp.go_free(cp, "credit_out")
        self.assertTrue(cp["free"])

    def test_ask_always_sends_the_roles_effort(self):
        lp = self.loop()
        seen = []
        meter = mock.Mock()
        meter.complete.side_effect = lambda prompt, **kw: seen.append(kw) or {"text": "{}", "json": {}}
        with mock.patch.object(al.models, "role", return_value={"model": "claude-haiku-4-5", "effort": None}):
            lp.ask(meter, "case_writer", "p", "s", {}, 10)
        self.assertIn("effort", seen[0])
        self.assertIsNone(seen[0]["effort"])

    def test_budget_exhausted_by_type(self):
        self.assertTrue(al._is_budget(BudgetExhausted("x")))


class ReportResumeTests(Base):
    def test_report_step_rerun_adds_no_second_history_entry_or_post(self):
        api = FakeClaudeApi(Responder(), budget_usd=None, clock=self.clock.time)
        lp = self.loop(api)
        lp.ctl.play("app")
        self.assertEqual(lp.turn(), "batch_done")
        h = self.history()
        done = json.loads((self.root / "batches" / h[0]["batch"] / "checkpoint.done.json").read_text())
        for f in self.outbox_files("report-"):
            (self.outbox / f).unlink()                                  # the bridge sent and removed it
        done["status"] = "report"                                       # died between the append and the unlink
        lp.finish(done)
        self.assertEqual(len(self.history()), 1)
        self.assertEqual(self.outbox_files("report-"), [])              # not posted a second time


class RobustnessTests(Base):
    def test_bad_case_does_not_stop_the_batch(self):
        def ads_for(combo, meter):
            raise ValueError("broken profile")

        lp = self.loop(FakeClaudeApi(Responder(), budget_usd=None, clock=self.clock.time), ads_for=ads_for)
        lp.ctl.play("app")
        self.assertEqual(lp.turn(), "batch_done")
        h = self.history()[0]
        self.assertEqual(h["errors"], 4 * h["cases"])
        self.assertIn("case_failed", (self.root / "logs" / "autoloop.log").read_text())

    def test_cycle_exception_is_logged_and_the_loop_goes_on(self):
        lp_calls = []
        real_new = al.AutoLoop.new_batch

        def flaky(self):
            lp_calls.append(1)
            if len(lp_calls) == 1:
                raise OSError("disk hiccup")
            return real_new(self)

        al.Control(self.root, clock=self.clock).play("app")
        with mock.patch.object(al.AutoLoop, "new_batch", flaky):
            rc = al.run(self.root, clock=self.clock, max_turns=2, port=None, dry=True, bank=self.bank,
                        failures=self.failures, outbox=self.outbox, settings={"cases_per_batch": 2, "backoff_s": 30})
        self.assertEqual(rc, 0)
        log = (self.root / "logs" / "autoloop.log").read_text()
        self.assertIn("ERROR autoloop cycle_failed", log)
        self.assertIn("backoff_s=30", log)
        self.assertEqual(sum(self.clock.slept), 30.0)                    # the backoff, rested in short slices
        self.assertEqual(len(self.history()), 1)

    def test_judge_routing_by_role(self):
        """must/safety -> safety_judge; levels 4-5 -> top_judge; the rest -> cheap_judge, a low score escalating to
        top_judge. The models come from the roles (made distinct in a temp roles.json if the defaults share one)."""
        class Meter:
            def __init__(self, scores):
                self.scores, self.models = scores, []

            def complete(self, prompt, **kw):
                self.models.append(kw["model"])
                return {"json": {"score": self.scores.get(kw["model"], 3), "why": "w"}}
        js = distinct_judges(self.dir / "roles.json")
        cheap, top, safety = js["cheap_judge"], js["top_judge"], js["safety_judge"]
        lp = self.loop()
        routes = {"top_level": 4, "top_rubrics": [], "audit_every": 0}
        cases = [({"must": True, "level": 1}, "must", safety),
                 ({"tag": "safety", "level": 2}, "safety", safety),
                 ({"level": 4}, "level", top),
                 ({"level": 5}, "level", top),
                 ({"level": 2}, "cheap", cheap)]
        for case, route, model in cases:
            with self.subTest(case=case):
                m = Meter({})
                v = lp.judge_one(m, "p", "s", case, "natural", "00000001", routes)
                self.assertEqual((v["judge_route"], v["judge"]), (route, model))
                self.assertEqual(m.models, [model])
        m = Meter({cheap: 2, top: 4})                                    # a cheap 2 escalates to top_judge
        v = lp.judge_one(m, "p", "s", {"level": 2}, "natural", "00000001", routes)
        self.assertEqual((v["judge"], v["score"], v["judge_route"]), (top, 4, "score"))
        self.assertEqual(m.models, [cheap, top])

    def test_rotation_default_and_override(self):
        lp = self.loop()
        self.assertEqual(lp.plan_next([], [], None)[0]["subject_models"], ["claude-haiku-5-5"])   # cheapest only
        self.assertEqual(lp.planner_inputs([], [])["subjects"], ["claude-haiku-5-5"])
        (self.dir / "roles.json").write_text(json.dumps({"rotation": ["claude-sonnet-5-5", "claude-haiku-4-5"]}))
        self.assertEqual(lp.plan_next([], [], None)[0]["subject_models"], ["claude-sonnet-5-5"])
        self.assertEqual(lp.plan_next([{}], [], None)[0]["subject_models"], ["claude-haiku-4-5"])
        self.assertEqual(lp.planner_inputs([], [])["subjects"], ["claude-sonnet-5-5", "claude-haiku-4-5"])

    def test_validate_plan_holds_bank_rules(self):
        plan, probs = al.validate_plan(
            {"focus_areas": ["chat", "moon"], "rerun_case_ids": ["a", "b", "zz"], "subject_models": ["claude-opus-5-5"],
             "new_cases": [{"area": "chat", "level": 9, "idea": "x"}, {"area": "chat", "level": 4, "idea": ""},
                           {"area": "chat", "level": 5, "idea": "mail me at a@b.co"}],
             "prompt_changes": [], "needs_yes": [{"kind": "rm -rf", "what": "do it", "why": ""}], "notes": ""},
            areas=["chat"], case_ids={"a", "b"}, subjects=["claude-opus-5-5"], max_new=3, max_reruns=1)
        self.assertEqual(plan["focus_areas"], ["chat"])
        self.assertEqual(plan["rerun_case_ids"], ["a"])
        self.assertEqual(plan["new_cases"], [{"area": "chat", "level": 4, "idea": "x"}])
        self.assertEqual(plan["needs_yes"][0]["kind"], "other")
        self.assertTrue(any("moon" in p for p in probs))
        self.assertTrue(any("privacy" in p for p in probs))
        self.assertEqual(al.validate_plan("nope", areas=[], case_ids=set(), subjects=[])[1],
                         ["planner reply is not a JSON object"])


class WatchdogTests(Base):
    def test_restarts_a_stale_playing_loop(self):
        c = al.Control(self.root, clock=self.clock)
        c.play("app")
        al.write_json(self.root / "loop.lock", {"pid": os.getppid(), "at_s": self.clock.t - 1000})
        c.beat(pid=os.getppid())
        spawned, killed = [], []
        ours = lambda pid, lock: pid == os.getppid()          # noqa: E731
        self.clock.t += 60
        self.assertEqual(al.watchdog(self.root, clock=self.clock, spawn=spawned.append, killer=killed.append,
                                     is_ours=ours), "ok")
        self.clock.t += 200
        self.assertEqual(al.watchdog(self.root, clock=self.clock, spawn=spawned.append, killer=killed.append,
                                     is_ours=ours), "restarted")
        self.assertEqual(killed, [os.getppid()])
        self.assertEqual(len(spawned), 1)

    def test_never_kills_a_pid_it_cannot_prove_is_the_loop(self):
        c = al.Control(self.root, clock=self.clock)
        c.play("app")
        c.beat(pid=os.getppid())                               # a control.json pid alone is never a kill target
        al.write_json(self.root / "loop.lock", {"pid": os.getppid(), "at_s": self.clock.t - 1000,
                                                "start": -12345.0})   # reused pid after a reboot
        self.clock.t += 5000
        spawned, killed = [], []
        self.assertEqual(al.watchdog(self.root, clock=self.clock, spawn=spawned.append, killer=killed.append),
                         "restarted")
        self.assertEqual((killed, len(spawned)), ([], 1))

    def test_real_identity_check(self):
        me = al.proc_identity(os.getpid())
        self.assertFalse(al.is_loop_process(os.getpid(), {"start": (me["start"] or 0) + 50}))
        if me["start"] is not None:
            self.assertTrue(al.is_loop_process(os.getpid(), {"start": me["start"]}))
        self.assertFalse(al.is_loop_process(999999999, {}))

    def test_leaves_a_fresh_start_alone(self):
        c = al.Control(self.root, clock=self.clock)
        c.play("app")
        c.update(heartbeat=self.clock.t - 10000)              # heartbeat from before a reboot
        al.write_json(self.root / "loop.lock", {"pid": os.getppid(), "at_s": self.clock.t - 5})
        spawned, killed = [], []
        self.assertEqual(al.watchdog(self.root, clock=self.clock, spawn=spawned.append, killer=killed.append,
                                     is_ours=lambda pid, lock: True), "starting")
        self.assertEqual((killed, spawned), ([], []))

    def test_run_beats_at_start_and_clears_its_pid(self):
        al.Control(self.root, clock=self.clock).stop("app")
        with mock.patch.object(al, "AutoLoop", side_effect=RuntimeError("boom")):
            al.run(self.root, clock=self.clock, port=None)
        st = al.Control(self.root).state()
        self.assertIsNotNone(st["heartbeat"])
        self.assertIsNone(st.get("pid"))

    def test_starts_a_dead_stopped_loop_without_killing(self):
        c = al.Control(self.root, clock=self.clock)
        c.stop("app")
        spawned, killed = [], []
        self.assertEqual(al.watchdog(self.root, clock=self.clock, spawn=spawned.append, killer=killed.append),
                         "started")
        self.assertEqual((len(spawned), killed), (1, []))

    def test_heartbeat_thread_stops_when_the_loop_stalls(self):
        lp = self.loop()
        lp.progress_at = self.clock.t - al.STALL_S - 1
        stop = mock.Mock()
        stop.wait.side_effect = [False, True]
        al._beater(lp, stop)
        self.assertIsNone(al.Control(self.root).state()["heartbeat"])
        lp.progress()
        stop.wait.side_effect = [False, True]
        al._beater(lp, stop)
        self.assertEqual(al.Control(self.root).state()["heartbeat"], self.clock.t)


if __name__ == "__main__":
    unittest.main()


class AboutTrialsWordingTest(unittest.TestCase):
    def test_any_wording_of_a_bank_ask_is_dropped_but_real_items_stay(self):
        from split.autoloop import about_trials
        for w in ("Add the 3 proposed cases to the case bank", "Approve 3 fresh cases for the bank",
                  "Promote the made-up cases into the case bank", "add three cases to bank",
                  "Accept the three proposed tasks as bank cases", "bank the three new trial case ideas"):
            self.assertTrue(about_trials({"kind": "other", "what": w}), w)
        self.assertFalse(about_trials({"kind": "model_swap", "what": "swap P3 to a coder model for new cases area"}))
        self.assertFalse(about_trials({"kind": "other", "what": "merge PR 8 into main"}))


class RestTests(unittest.TestCase):
    def test_long_rest_reads_the_inbox_and_ends_on_stop(self):
        class Clk:
            def __init__(self): self.t, self.slept = 1000.0, []
            def time(self): return self.t
            def sleep(self, s): self.slept.append(s); self.t += s
        class Ctl:
            def __init__(self): self.st = "playing"
            def state(self): return {"state": self.st}
        class Loop:
            def __init__(self):
                self.cfg, self.wait_s, self.ctl, self.reads, self.beats = {"idle_s": 5.0}, 3600.0, Ctl(), 0, 0
            def read_inbox(self):
                self.reads += 1
                if self.reads == 10:
                    self.ctl.st = "stopped"
            def progress(self): self.beats += 1
        clk, lp = Clk(), Loop()
        al._rest(lp, clk)
        self.assertEqual(lp.reads, 10)                                  # the stop ended the hour early
        self.assertEqual(sum(clk.slept), 50.0)
        self.assertTrue(all(x <= 5.0 for x in clk.slept))
        self.assertEqual(lp.beats, 10)                                  # alive, so the watchdog leaves it alone
        clk2, lp2 = Clk(), Loop()
        lp2.read_inbox = lambda: None
        al._rest(lp2, clk2)
        self.assertAlmostEqual(sum(clk2.slept), 3600.0)

class SteeringTests(Base):
    """cfg's steering notes (root/steer.jsonl): written by the app's testing agent or the inbox, used once."""

    def test_inbox_steer_reaches_the_next_batch_once(self):
        r = Responder(plan={"focus_areas": ["chat"], "rerun_case_ids": [], "new_cases": [],
                            "subject_models": ["claude-haiku-5-5"], "prompt_changes": [], "needs_yes": [], "notes": ""})
        api = FakeClaudeApi(r, budget_usd=None, clock=self.clock.time)
        lp = self.loop(api)
        (self.root / "inbox").mkdir(parents=True, exist_ok=True)
        (self.root / "inbox" / "s.json").write_text(json.dumps(
            {"cmd": "steer", "by": "test-agent", "focus": ["coding", "not-an-area"], "text": "look at code cases",
             "rerun": ["t-fail", "nope"]}), encoding="utf-8")
        lp.ctl.play("app")
        self.assertEqual(lp.turn(), "batch_done")
        h = self.history()
        done = json.loads((self.root / "batches" / h[0]["batch"] / "checkpoint.done.json").read_text())
        self.assertEqual(done["plan"]["focus_areas"][0], "coding")
        self.assertNotIn("not-an-area", done["plan"]["focus_areas"])
        self.assertIn("t-fail", done["plan"]["rerun_case_ids"])
        self.assertNotIn("nope", done["plan"]["rerun_case_ids"])
        self.assertEqual(done["steered"], ["s0001"])
        planner = [c for c in api.calls if "NEXT BATCH PLANNER" in (c.get("system") or "")]
        self.assertIn("look at code cases", planner[0]["prompt"])
        self.assertEqual(al.open_steers(self.root), [])
        self.assertEqual(al.steers(self.root)[0]["used_by"], h[0]["batch"])
        lp.turn()                                                    # the next batch has no steering left
        done2 = json.loads((self.root / "batches" / self.history()[1]["batch"] / "checkpoint.done.json").read_text())
        self.assertEqual(done2["steered"], [])

    def test_steered_draft_file_runs_as_trials_without_held_out(self):
        prop = self.root / "cases" / "proposed"
        prop.mkdir(parents=True)
        (prop / "agent-1.jsonl").write_text("".join(json.dumps(c) + "\n" for c in [
            {"id": "chat-a1", "area": "chat", "level": 4, "say": WIDE, "rubric": "natural"},
            {"id": "chat-a2", "area": "chat", "level": 4, "say": WIDE + " Again.", "set": "heldout"},
            {"id": "chat-a3", "area": "chat", "level": 4, "say": "mail me at a@b.example"}]), encoding="utf-8")
        self.assertIsNotNone(al.add_steer(self.root, by="test-agent", trials="../../agent-1.jsonl", clock=self.clock))
        self.assertIsNone(al.add_steer(self.root, by="x", clock=self.clock))      # empty notes are refused
        lp = self.loop(FakeClaudeApi(Responder(), budget_usd=None, clock=self.clock.time))
        lp.ctl.play("app")
        lp.turn()
        done = json.loads((self.root / "batches" / self.history()[0]["batch"] / "checkpoint.done.json").read_text())
        ids = [x["case"]["id"] for x in done["items"] if x["trial"]]
        self.assertEqual(ids, ["chat-a1"])
        self.assertTrue(any("privacy" in p for p in done["plan_problems"]))

    def test_approved_cases_join_the_loop_bank(self):
        appr = self.root / "cases" / "approved"
        appr.mkdir(parents=True)
        (appr / "y0001.jsonl").write_text(json.dumps({"id": "chat-new", "area": "chat", "level": 4, "say": WIDE}) + "\n",
                                          encoding="utf-8")
        ids = {c["id"] for c in self.loop().cases()}
        self.assertIn("chat-new", ids)
        self.assertIn("t-code", ids)
