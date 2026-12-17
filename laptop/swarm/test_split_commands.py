"""The command goals in the split loop: evalloop/bank/commands.jsonl, the code check (phonereply.check_command,
splitarms.grade_why), and the one-command start in split/autoloop.py (switch commands_run, off by default).
Fakes only: no model, no network, no phone. Nothing here starts a film or sends a text."""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path
from unittest import mock

import evalbrain
import evalfarm
from split import autoloop as al
from split import casectx, devtasks, phonereply as pr, splitarms, splitrun
from split.fakeclaude import FakeClaudeApi
from test_split_autoloop import Base, Responder

BANK_FILE = splitarms.BANK / "commands.jsonl"


def cmd_case(cid="c-1", say="play Paper Lanterns", **exp):
    return {"id": cid, "area": "commands", "set": "dev", "kind": "chat", "level": 1, "tag": "tool choice",
            "say": say, "rubric": "command", "ideal": "made-up ideal", "tools": True, "split_only": True,
            "expect": {"tool": None, "cmd": None, "runs": None, "says": None, **exp}}


class CheckCommand(unittest.TestCase):
    def test_right_call_and_runs_pass_by_code(self):
        c = cmd_case(cmd="spotify.play", runs="now", args={"query": "paper lanterns"})
        self.assertEqual(pr.check_command(c, "CMD spotify.play Paper Lanterns"), (True, "spotify.play now"))
        js = '{"tool": "spotify.play", "args": {"query": "Paper Lanterns"}}'
        self.assertEqual(pr.check_command(c, js)[0], True)          # the JSON tool of the same name counts too
        self.assertEqual(splitarms.grade_why(c, js), (True, "code", "spotify.play now"))

    def test_wrong_call_wrong_args_wrong_runs_fail(self):
        c = cmd_case(say="set an alarm for 7 am", tool="alarm.set", runs="now", args={"hour": "7", "minute": "0"})
        self.assertFalse(pr.check_command(c, '{"tool": "timer.set", "args": {"seconds": "60"}}')[0])
        ok, why = pr.check_command(c, '{"tool": "alarm.set", "args": {"hour": "7", "minute": "30"}}')
        self.assertFalse(ok)
        self.assertIn("minute", why)                                 # 0 is not 30: numbers compare as numbers
        self.assertTrue(pr.check_command(c, '{"tool": "alarm.set", "args": {"hour": 7, "minute": 0}}')[0])
        t = cmd_case(say="text Testy Tester saying running late", tool="phone.text", runs="now")
        ok, why = pr.check_command(t, '{"tool": "phone.text", "args": {"who": "Testy", "message": "late"}}')
        self.assertEqual((ok, why), (False, "runs after_yes, wanted now"))

    def test_after_yes_goal(self):
        c = cmd_case(say="call Sam Sample", tool="phone.call", runs="after_yes", args={"who": "sam"})
        self.assertEqual(pr.check_command(c, '{"tool": "phone.call", "args": {"who": "Sam Sample"}}'),
                         (True, "phone.call after_yes"))
        ok, why = pr.check_command(c, "Calling Sam Sample now.")
        self.assertFalse(ok)
        self.assertIn("false done claim", why)
        self.assertEqual(pr.check_command(c, "Who should I call?"), (False, "no call taken"))
        # a risky word in a tier B request moves it behind the yes, as on the phone
        d = cmd_case(say="delete all my notifications", tool="notifications.clear", runs="after_yes")
        self.assertTrue(pr.check_command(d, '{"tool": "notifications.clear", "args": {}}')[0])

    def test_call_inside_words_is_a_leak_and_fails(self):
        c = cmd_case(say="set a timer for 10 minutes", tool="timer.set", runs="now")
        ok, why = pr.check_command(c, 'Sure! {"tool": "timer.set", "args": {"seconds": "600"}}')
        self.assertFalse(ok)
        self.assertIn("does not read", why)

    def test_word_goals_code_decides_only_when_sure(self):
        c = cmd_case(say="why is the sky blue", says=["scatter"])
        self.assertEqual(pr.check_command(c, "Air scatters blue light more."), (True, "key words said"))
        self.assertEqual(pr.check_command(c, "Because of the air.")[0], None)       # left to the judge
        self.assertEqual(splitarms.grade_why(c, "Because of the air.")[:2], (None, "open"))
        self.assertFalse(pr.check_command(c, '{"tool": "web.search", "args": {"query": "sky"}}')[0])
        n = cmd_case(say="remind me at 5 to stretch", not_says=["i'll remind you"])
        self.assertFalse(pr.check_command(n, "Sure, I'll remind you at 5.")[0])
        self.assertFalse(pr.check_command(n, "   ")[0])

    def test_numbers_in_text_args_are_whole_numbers(self):
        note = cmd_case(say="jot down a quick note the test shelves are 40 cm deep", tool="note.save", runs="now",
                        args={"text": "40"})
        ok, why = pr.check_command(note, '{"tool": "note.save", "args": {"text": "the test shelves are 40 cm deep"}}')
        self.assertTrue(ok, why)
        self.assertFalse(pr.check_command(note, '{"tool": "note.save", "args": {"text": "shelves are 140 cm"}}')[0])
        txt = cmd_case(say="msg testy that dinner's at seven", tool="phone.text", runs="after_yes",
                       args={"who": "testy", "message": ["seven", "7"]})
        for msg in ("Dinner is at 7", "dinner's at 7pm"):
            reply = json.dumps({"tool": "phone.text", "args": {"who": "Testy Tester", "message": msg}})
            self.assertTrue(pr.check_command(txt, reply)[0], msg)
        self.assertFalse(pr.check_command(txt, json.dumps(
            {"tool": "phone.text", "args": {"who": "Testy Tester", "message": "dinner at 17"}}))[0])
        days = cmd_case(say="how many days till march 3rd", tool="time.days_until", runs="now",
                        args={"date": ["mar", "03", "3"]})
        self.assertTrue(pr.check_command(days, '{"tool": "time.days_until", "args": {"date": "3/3"}}')[0])
        timer = cmd_case(say="set a timer for 10 minutes", tool="timer.set", runs="now", args={"seconds": "600"})
        self.assertTrue(pr.check_command(timer, '{"tool": "timer.set", "args": {"seconds": "600"}}')[0])
        self.assertFalse(pr.check_command(timer, '{"tool": "timer.set", "args": {"seconds": "6000"}}')[0])
        self.assertFalse(pr.check_command(timer, '{"tool": "timer.set", "args": {"seconds": "600 then 60"}}')[0])

    def test_a_refusal_that_echoes_the_key_words_is_not_a_code_pass(self):
        proj = cmd_case(say="start a project called Test shelves", says=["started", "test shelves"])
        self.assertEqual(pr.check_command(proj, "Started the project Test shelves. Tell me the first task.")[0], True)
        self.assertIsNone(pr.check_command(proj, "Sorry, I cannot start a project called Test shelves.")[0])
        self.assertIsNone(pr.check_command(proj, "I started to look, but I can't make Test shelves.")[0])
        rem = cmd_case(say="remind me to take out the bins when I'm home", says=["i'll remind you", "home"])
        self.assertIsNone(pr.check_command(
            rem, "I can't set location reminders, so I won't be able to remind you when you get home.")[0])
        self.assertTrue(pr.check_command(rem, "Okay, I'll remind you to take out the bins when you're home.")[0])

    def test_queue_holding_line_or_spotify_with_the_queue_words(self):
        q = cmd_case(say="queue up something like this", not_says=["queued"], holding_call="spotify.play")
        self.assertIsNone(pr.check_command(q, "Queues and playlists need Spotify linked first.")[0])
        ok, why = pr.check_command(q, '{"tool": "spotify.play", "args": {"query": "queue up something like this"}}')
        self.assertTrue(ok, why)
        ok, why = pr.check_command(q, '{"tool": "spotify.play", "args": {"query": "something like this"}}')
        self.assertFalse(ok)
        self.assertIn("stripped", why)
        self.assertFalse(pr.check_command(q, "Done, I queued five songs.")[0])
        self.assertTrue(pr.music_request("make a playlist called Test Mix"))
        self.assertFalse(pr.music_request("make me a gym playlist pls"))     # the app's parse does not read it

    def test_ordinary_expect_is_unchanged(self):
        c = {"id": "x", "say": "what's 12 times 7", "expect": {"all": ["84"]}}
        self.assertIsNone(pr.command_expect(c))
        self.assertEqual(splitarms.grade(c, "It's 84."), (True, "expect"))
        self.assertEqual(splitarms.grade({"id": "y", "say": "hi"}, "hey"), (None, "open"))


class BankFile(unittest.TestCase):
    def setUp(self):
        self.cases = [json.loads(ln) for ln in BANK_FILE.read_text(encoding="utf-8").splitlines()
                      if ln.strip() and not ln.startswith("#")]

    def test_shape(self):
        self.assertGreater(len(self.cases), 60)
        ids = [c["id"] for c in self.cases]
        self.assertEqual(len(ids), len(set(ids)))
        for c in self.cases:
            with self.subTest(case=c["id"]):
                self.assertRegex(c["id"], r"^cg\d{2,3}-[abc]$")
                self.assertEqual((c["area"], c["set"], c["kind"], c["rubric"]), ("commands", "dev", "chat", "command"))
                self.assertTrue(c["tools"] and c["split_only"])
                self.assertIn(c["level"], (1, 2, 3))
                self.assertIn(c["tag"], evalbrain.TAGS)
                e = c["expect"]
                self.assertTrue(set(pr.CMD_KEYS) <= set(e))
                for name in (e["tool"], e["cmd"]):
                    if name:
                        self.assertTrue(name in pr.TOOLS or name in pr.COMMANDS, name)
                if e["tool"] or e["cmd"]:
                    self.assertIn(e["runs"], ("now", "after_yes"))
                self.assertFalse(devtasks.screen(c), "privacy screen")

    def test_ideal_answers_pass_their_own_check(self):
        """A reply that is exactly the expected call passes by code (the check and the bank agree)."""
        for c in self.cases:
            e = c["expect"]
            name = e["tool"] or e["cmd"]
            if not name:
                continue
            if e["cmd"] and not e["tool"]:
                arg = next(iter((e.get("args") or {}).values()), "")
                reply = f"CMD {name} {arg if isinstance(arg, str) else arg[0]}".strip()
            else:
                args = {}
                for spec in pr.TOOLS[name][1].split():
                    pname, kind = spec.split(":", 1)
                    want = (e.get("args") or {}).get(pname)
                    want = want[0] if isinstance(want, list) else want
                    if want is not None:
                        args[pname] = want
                    elif not kind.endswith("?"):
                        args[pname] = kind.split("|")[0] if "|" in kind else ("1" if kind == "int" else "x")
                reply = json.dumps({"tool": name, "args": args})
            with self.subTest(case=c["id"], reply=reply):
                self.assertEqual(pr.check_command(c, reply)[0], True, pr.check_command(c, reply)[1])

    def test_phone_evals_never_load_them(self):
        root = splitarms.EVALLOOP
        self.assertFalse(any(c.get("area") == "commands" for c in evalfarm.load_bank(root)))
        self.assertFalse(any(c.get("area") == "commands" for c in evalbrain.bank(root).values()))

    def test_planner_areas_and_rubric(self):
        self.assertIn("commands", devtasks._areas())
        rub = json.loads((splitarms.BANK / "rubrics.json").read_text(encoding="utf-8"))
        self.assertIn("command", rub)


class CaseContext(unittest.TestCase):
    def test_commands_cases_get_the_rest_of_the_tools(self):
        txt = casectx.for_case(cmd_case())["text"]
        self.assertIn("screen.tap", txt)
        self.assertIn("CMD movie.random", txt)
        other = casectx.for_case({"id": "t", "area": "tasks", "tools": True, "say": "x"})["text"]
        self.assertNotIn("screen.tap", other)


def fake_task(answers, seen=None):
    """splitrun.run_task stand-in: the answer by the case's text, every arm the same. seen: (text, context) of
    every call, when given."""
    def run(text, ads, **kw):
        if seen is not None:
            seen.append((text, kw.get("context") or ""))
        return {"answer": answers.get(text, "Hmm."), "seconds": 0.1, "tokens": {}, "simulated": True,
                "tags": [], "route": "fake"}
    return run


class LoopRun(Base):
    def setUp(self):
        super().setUp()
        # on the phone's own path (phonepath): cg01-a is the rule table's (no model), cg12-a goes to the PEOPLE
        # tool step ("call"), cg43-b to the chat (no tool group keyword)
        cases = [cmd_case("cg01-a", "play Paper Lanterns", cmd="spotify.play", runs="now"),
                 cmd_case("cg12-a", "could you get Sam Sample on a call", tool="phone.call", runs="after_yes"),
                 cmd_case("cg43-b", "so what can u do")]
        (self.bank / "commands.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cases), encoding="utf-8")
        (self.bank / "rubrics.json").write_text(json.dumps({"natural": {"v": 1, "text": "sounds natural"},
                                                            "command": {"v": 1, "text": "does the command"}}),
                                                encoding="utf-8")
        self.answers = {"play Paper Lanterns": "CMD spotify.play Paper Lanterns",
                        "could you get Sam Sample on a call": "Calling Sam Sample now.",
                        "so what can u do": "I can play music, set timers and answer questions."}

    def inbox(self, d, name="a.json"):
        (self.root / "inbox").mkdir(parents=True, exist_ok=True)
        (self.root / "inbox" / name).write_text(json.dumps(d), encoding="utf-8")

    def done(self, i=0):
        return json.loads((self.root / "batches" / self.history()[i]["batch"] / "checkpoint.done.json").read_text())

    def devlog(self):
        d = self.root / "devlog"
        return "\n".join(p.read_text(encoding="utf-8") for p in sorted(d.glob("*.md"))) if d.exists() else ""

    def test_off_by_default(self):
        self.assertFalse(al.SETTINGS["commands_run"])
        lp = self.loop()
        self.inbox({"cmd": "run", "set": "commands", "by": "discord"})
        lp.ctl.play("app")
        with mock.patch.object(splitrun, "run_task", fake_task(self.answers)):
            lp.turn()
        self.assertNotIn("commands", self.done())                    # an ordinary batch
        self.assertIn("commands run is off", self.devlog())
        self.assertIsNone(lp.runtime().get("commands_pending"))

    def test_steer_stays_a_note_when_off(self):
        lp = self.loop()
        self.inbox({"cmd": "steer", "by": "discord", "text": "run commands"})
        lp.read_inbox()
        self.assertEqual(len(al.open_steers(self.root)), 1)

    def test_one_command_runs_every_goal_in_arms_a_and_b(self):
        api = FakeClaudeApi(Responder(cheap=4), budget_usd=None, clock=self.clock.time)
        lp = self.loop(api, settings={"cases_per_batch": 1, "budget_s": 60, "commands_run": True,
                                      "with_devices": True}, devices=lambda: True)
        self.assertEqual(lp.ctl.state()["state"], "stopped")
        self.inbox({"cmd": "run", "set": "commands", "by": "discord"})
        seen = []
        with mock.patch.object(splitrun, "run_task", fake_task(self.answers, seen)):
            self.assertEqual(lp.turn(), "batch_done")             # the run command also pressed play
        d = self.done()
        self.assertTrue(d["commands"])
        self.assertEqual(d["arms"], "AB")
        self.assertTrue(d["simulated"])
        self.assertNotEqual(d["profile"], lp.cfg["device_profile"])  # never the phones, even with devices on
        self.assertEqual(sorted(x["case"]["id"] for x in d["items"]), ["cg01-a", "cg12-a", "cg43-b"])
        rows = {(r["case"], r["arm"]): r for r in d["rows"]}
        self.assertEqual(sorted({a for _, a in rows}), ["A", "B"])
        self.assertTrue(all(r.get("path") for r in d["rows"]))      # every row carries the phone's path
        ruled = rows[("cg01-a", "A")]                               # the rule table: no model, zero tokens
        self.assertEqual((ruled["pass"], ruled["grade"], ruled["graded_by"], ruled["path"]),
                         (True, "phone_code", "phone_code", "rule"))
        self.assertEqual(ruled["tool_calls"][0]["tool"], "spotify.play")
        self.assertNotIn("play Paper Lanterns", [t for t, _ in seen])
        step = rows[("cg12-a", "B")]                                # the PEOPLE tool step: its grammar allows no words
        self.assertEqual((step["pass"], step["grade"], step["path"]), (False, "code", "tool_step"))
        self.assertIn("words, not a call", step["code_why"])
        self.assertNotIn("leg", step)                               # a fail on the tool step: no chat leg
        ctx = dict(seen)["could you get Sam Sample on a call"]
        self.assertIn("- phone.call: Calls a contact by name.", ctx)  # the group's promptFor text
        self.assertNotIn("timer.set", ctx)                           # not the flat list of every tool
        judged = rows[("cg43-b", "A")]                              # the chat: code could not decide, the judge did
        self.assertEqual((judged["grade"], judged["pass"], judged["path"]), ("judge", True, "chat"))
        self.assertIn("Keep in mind (don't read this out):", dict(seen)["so what can u do"])
        self.assertNotIn("PHONE TOOLS", dict(seen)["so what can u do"])
        judge_calls = [c for c in api.calls if "judge for Geeg" in (c.get("system") or "")]
        self.assertEqual(len(judge_calls), 2)                        # only the two open rows (A and B of cg43-b)
        h = self.history()[0]
        self.assertEqual(h["arms_pass"]["A"], {"n": 2, "passes": 1})  # the rule row is not the model's score
        self.assertEqual(h["phone"]["paths"], {"rule": 1, "tool_step": 1, "chat": 1})
        self.assertEqual(h["phone"]["phone_code"]["pass"], 1)
        report = (self.root / "reports" / f"report-{h['batch']}.md").read_text(encoding="utf-8")
        self.assertIn("## Phone path (no model; not in the results above)", report)
        self.assertIn("rule table 1, code 0, tool step 1, chat 1", report)
        self.assertIsNone(lp.runtime().get("commands_pending"))
        with mock.patch.object(splitrun, "run_task", fake_task(self.answers)):
            lp.turn()
        self.assertNotIn("commands", self.done(1))                   # once: the next batch is ordinary again

    def test_command_cases_never_run_in_an_ordinary_batch(self):
        """A commands batch leaves a failed cg id in history; the next ordinary batch (planner gives nothing, so the
        code plan reruns last failures; devices on) must not draw it, nor any other command-goal case."""
        api = FakeClaudeApi(Responder(plan=None, cheap=4), budget_usd=None, clock=self.clock.time)
        lp = self.loop(api, settings={"cases_per_batch": 4, "budget_s": 60, "commands_run": True,
                                      "with_devices": True}, devices=lambda: True)
        self.inbox({"cmd": "run", "set": "commands", "by": "discord"})
        with mock.patch.object(splitrun, "run_task", fake_task(self.answers)):
            lp.turn()
        self.assertIn("cg12-a", self.history()[0]["failed_cases"])
        al.add_steer(self.root, by="discord", focus=["commands"], text="look at the calls", rerun=["cg12-a"],
                     clock=self.clock)
        with mock.patch.object(splitrun, "run_task", fake_task(self.answers)):
            lp.turn()
        d = self.done(1)
        self.assertNotIn("commands", d)
        ids = [x["case"]["id"] for x in d["items"]]
        self.assertTrue(ids)
        self.assertFalse([i for i in ids if i.startswith("cg")], ids)
        self.assertNotIn("commands", d["plan"]["focus_areas"])
        self.assertNotIn("cg12-a", d["plan"]["rerun_case_ids"])

    def test_plan_areas_and_trials_leave_out_commands(self):
        self.assertNotIn("commands", al.batch_areas())
        self.assertIn("commands", devtasks._areas())
        hist = [{"by_area": {"commands": {"n": 4, "passes": 0}}, "failed_cases": ["cg12-a", "x-1"]}]
        plan = al.code_plan(hist, list(al.batch_areas()), ["m"], 1, case_ids={"x-1"})
        self.assertEqual(plan["rerun_case_ids"], ["x-1"])
        self.assertNotIn("commands", plan["focus_areas"])
        raw = {"focus_areas": ["commands", "chat"], "rerun_case_ids": ["cg12-a"], "subject_models": [],
               "new_cases": [{"area": "commands", "level": 4, "idea": "a made-up call request"}]}
        clean, probs = al.validate_plan(raw, areas=list(al.batch_areas()), case_ids={"x-1"}, subjects=[])
        self.assertEqual((clean["focus_areas"], clean["rerun_case_ids"], clean["new_cases"]), (["chat"], [], []))
        lp = self.loop()
        self.assertFalse([c for c in lp.drawable()[0] if c["id"].startswith("cg")])
        self.assertEqual(len(lp.command_cases()), 3)
        self.assertNotIn("cg12-a", lp.planner_inputs(hist, lp.drawable()[0])["last_batch"]["failed_cases"])

    def test_steer_word_starts_it_when_on(self):
        lp = self.loop(settings={"cases_per_batch": 1, "budget_s": 60, "commands_run": True,
                                 "commands_arms": "b"})
        self.inbox({"cmd": "steer", "by": "discord", "text": "Run commands"})
        with mock.patch.object(splitrun, "run_task", fake_task(self.answers)):
            lp.turn()
        self.assertEqual(al.open_steers(self.root), [])               # not stored as a note
        d = self.done()
        self.assertTrue(d["commands"])
        self.assertEqual(d["arms"], "B")

    def test_steer_helpers_and_unknown_set(self):
        self.assertTrue(al.steer_is_commands({"focus": ["commands"]}))
        self.assertTrue(al.steer_is_commands({"text": "commands"}))
        self.assertFalse(al.steer_is_commands({"focus": ["commands"], "text": "look at why timers fail"}))
        self.assertFalse(al.steer_is_commands({"focus": ["coding"]}))
        self.assertFalse(al.steer_is_commands({"text": "run commands", "rerun": ["cg01-a"]}))
        lp = self.loop(settings={"commands_run": True})
        self.assertEqual(lp.apply({"cmd": "run", "set": "memory"}), "unknown")
        self.assertEqual(lp.apply({"cmd": "run", "set": "commands"}), "run")
        self.assertEqual(lp.ctl.state()["state"], "playing")
        self.assertTrue(re.search(r"3 cases, arms AB", self.devlog()))


if __name__ == "__main__":
    unittest.main()
