"""The Step 10 live guide walked by the Test agent (liveguide.py; testagent.py switch "live_guide", off by default),
and the Test agent's pool words. All offline: FakeClaudeApi, temp folders, no model call for the guide."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import liveguide as lg
import testagent as ta
from test_testagent import Base as AgentBase

NOW = time.mktime((2026, 12, 16, 22, 0, 0, 0, 0, -1))

MINI = """# guide
## 1. Before you start
Stuff.
## 2. Ten-minute quick pass
| # | Do this | Pass if | ✓ |
|---|---|---|---|
| 1 | Open Geeg | Opens | [ ] |
| 2 | Say "hi" | Says hi | [ ] |
## 3. Step 10 live checks, part by part
### 10.3 Voice (after it is built)
Switches: one per item.
- [ ] **d, filler:** say "set a timer". You hear "On it."
- [ ] **n1, stop:** talk over it.
## 4. Command goals checklist
### Built (2)
**Music**
| Id | Say this | Pass if | ✓ |
|---|---|---|---|
| CG01 | "play a song" | It plays | [ ] |
| CG97 | Tap the call button | Greets you | [ ] |
### Planned (1): after it is built
| Id | Name | Say this | Pass if | ✓ |
|---|---|---|---|---|
| CG10 | N28 Watch | "what should I watch" | The laptop's answer | [ ] |
## 5. How to note a failure
- [ ] not a check
"""


class Clock:
    def __init__(self):
        self.t = NOW

    def time(self):
        return self.t


class ParseTests(unittest.TestCase):
    def test_mini_guide(self):
        cs = lg.parse_guide(MINI, goals={"CG01"})
        self.assertEqual([c["id"] for c in cs], ["S1", "Q1", "Q2", "10.3 d", "10.3 n1", "CG01", "CG97", "CG10"])
        by = {c["id"]: c for c in cs}
        self.assertEqual(by["CG01"]["kind"], "loop")          # built with bank cases: the loop checks it
        self.assertEqual(by["CG97"]["kind"], "live")          # built, tap-only: cfg
        self.assertEqual((by["CG10"]["kind"], by["CG10"]["status"]), ("live", "planned"))
        self.assertEqual(by["10.3 d"]["status"], "after_build")
        self.assertEqual(by["10.3 d"]["note"], "Switches: one per item.")
        self.assertEqual(by["Q2"]["pass_if"], "Says hi")

    def test_repo_copy_and_checks_file_agree(self):
        d = lg.build(lg.REPO)
        on_disk = json.loads((lg.REPO / lg.CHECKS).read_text(encoding="utf-8"))
        self.assertEqual(on_disk, d, "run: python liveguide.py build")
        cs = d["checks"]
        loop = [c for c in cs if c["kind"] == "loop"]
        self.assertEqual(len(loop), len(lg.bank_goals(lg.REPO / "evalloop" / "bank")))
        self.assertTrue(all(c["status"] == "built" for c in loop))
        live_built = sorted(c["id"] for c in cs if c["part"] == "commands" and c["status"] == "built"
                            and c["kind"] == "live")
        self.assertEqual(live_built, ["CG97", "CG99"])        # the two tap-only goals
        self.assertEqual(sum(c["status"] == "planned" for c in cs), 44)
        self.assertEqual(sum(c["part"] == "quick" for c in cs), 12)
        self.assertEqual(lg.load_checks(lg.REPO), cs)

    def test_answers(self):
        ids = {"CG12": 1, "10.3 g": 1, "Q3": 1}
        self.assertEqual(lg.parse_answer("pass"), {"verb": "pass", "note": "", "check": None})
        self.assertEqual(lg.parse_answer("Fail: too slow, quiet room")["note"], "too slow, quiet room")
        self.assertEqual(lg.parse_answer("FAIL CG12: read-back said Testy", ids),
                         {"verb": "fail", "note": "read-back said Testy", "check": "CG12"})
        self.assertEqual(lg.parse_answer("fail 10.3 g: no alarm", ids)["check"], "10.3 g")
        self.assertEqual(lg.parse_answer("odd felt laggy")["verb"], "odd")
        self.assertEqual(lg.parse_answer("skip part")["verb"], "skip_part")
        self.assertEqual(lg.parse_answer("back")["verb"], "back")
        self.assertIsNone(lg.parse_answer("what does CG12 test?"))
        for t in ("ok so how is the loop doing?", "done with that, what failed last night?",
                  "x marks the spot, explain the report", "later can you check the pool", "s what?"):
            self.assertIsNone(lg.parse_answer(t, ids), t)
        self.assertEqual(lg.parse_answer("ok")["verb"], "pass")
        self.assertEqual(lg.parse_answer("x CG12 read-back said Testy", ids)["check"], "CG12")
        self.assertEqual(lg.parse_answer("skip not installed yet")["note"], "not installed yet")


class WalkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        self.split = d / "split"
        self.split.mkdir()
        self.bank = d / "bank"
        self.bank.mkdir()
        (self.bank / "commands.jsonl").write_text("".join(json.dumps(
            {"id": f"cg01-{x}", "area": "commands", "set": "dev", "goal": "CG01", "say": "play"}) + "\n"
            for x in "ab"), encoding="utf-8")
        self.root = d / "agent"
        self.clock = Clock()
        self.checks = lg.parse_guide(MINI, lg.bank_goals(self.bank))

    def guide(self, **kw):
        return lg.Guide(self.root, self.checks, split_root=self.split, bank=self.bank, clock=self.clock, **kw)

    def test_walk_resume_back_skip_part_and_summary(self):
        scr = lambda s: "a phone number" if "555" in s else None      # noqa: E731
        g = self.guide(screen=scr)
        out = g.start(build="42a5413")
        self.assertIn("**S1**", out)
        box = list((self.split / "inbox").glob("*.json"))
        self.assertEqual(len(box), 1)                           # the loop's part: one run command
        self.assertEqual(json.loads(box[0].read_text())["cmd"], "run")
        self.assertIn("commands run is off", out)
        self.assertIn("**Q1**", g.answer("pass"))
        self.assertIn("**Q2**", g.answer("fail", "slow"))
        # a new Guide (another chat, an app restart) goes on where it stopped; no second run command
        g2 = self.guide(screen=scr)
        self.assertIn("Picking up round 1", g2.start())
        self.assertIn("**Q2**", g2.prompt())
        self.assertEqual(len(list((self.split / "inbox").glob("*.json"))), 1)
        self.assertIn("Back to Q1", g2.back())
        self.assertIn("**Q2**", g2.answer("odd", "call 555 0100 to check"))
        rows = [json.loads(x) for x in (self.root / "live_checks.jsonl").read_text().splitlines()]
        self.assertFalse([r for r in rows if "555" in json.dumps(r)])     # a note failing the screen is not kept
        out = g2.skip_part()
        self.assertIn("Skipped 1", out)
        self.assertIn("**10.3 d**", out)
        self.assertIn("skip part", out)                         # after-build parts say how to skip them
        g2.answer("skip")
        g2.answer("pass")
        self.assertIn("**CG97**", g2.prompt())                  # CG01 is the loop's: never asked
        g2.answer("fail", "no greeting")
        g2.answer("pass")
        end = g2.prompt()
        self.assertIn("last live check", end)
        self.assertIn("build 42a5413", end)
        self.assertIn("FAIL CG97: no greeting", end)
        self.assertIn("ODD Q1", end)
        self.assertIn("no commands batch has finished", end)
        # the loop's results, mapped to goals through the bank
        b = "b20261216-230000"
        (self.split / "batches" / b).mkdir(parents=True)
        (self.split / "batches" / b / "checkpoint.done.json").write_text(json.dumps({"rows": [
            {"case": "cg01-a", "pass": True}, {"case": "cg01-b", "pass": False}]}))
        (self.split / "history.jsonl").write_text(json.dumps(
            {"batch": b, "planned_by": "commands (asked by test-agent-guide)", "ended": "2026-12-16T23:10"}) + "\n")
        self.assertIn("0 of 1 built command goals pass, 1 fail (CG01)", g2.summary())
        # a new round
        self.assertIn("round 2", g2.start(restart=True))
        self.assertEqual(g2.state()["answers"], {})


class AgentGuideTests(AgentBase):
    def agent2(self, *replies, settings=None):
        ag = self.agent(*replies)
        ag._settings = dict(settings or {})
        ag.clock = Clock()
        return ag

    def say(self, ag, cid, text):
        out, ev = self.run_turn(ag, cid, text)
        return out, "".join(d["text"] for e, d in ev if e == "text")

    def test_off_by_default_goes_to_claude(self):
        self.assertFalse(ta.SETTINGS["live_guide"])
        ag = self.agent2("Sure, here is the guide.")
        cid = ag.new_conversation()["id"]
        out, text = self.say(ag, cid, "start guide")
        self.assertNotEqual(out["model"], ta.CODE_MODEL)
        self.assertEqual(len(self.claude.seen), 1)

    def test_guide_by_code_no_tokens_and_never_sent_later(self):
        ag = self.agent2("The loop is fine.", settings={"live_guide": True})
        cid = ag.new_conversation()["id"]
        out, text = self.say(ag, cid, "start guide")
        self.assertEqual((out["model"], out["cost_usd"]), (ta.CODE_MODEL, 0.0))
        self.assertIn("**S1**", text)
        self.assertEqual(self.claude.seen, [])                 # no model call at all
        out, text = self.say(ag, cid, "pass")
        self.assertIn("**Q1**", text)
        out, text = self.say(ag, cid, "fail settings were reset")
        self.assertIn("Q1: fail", text)
        self.assertTrue((ag.root / "live_checks.jsonl").exists())
        self.assertEqual(self.claude.seen, [])
        self.assertEqual(self.api.spent("test-agent"), 0)
        # another chat resumes the same round
        cid2 = ag.new_conversation()["id"]
        out, text = self.say(ag, cid2, "resume guide")
        self.assertIn("Picking up round 1", text)
        # a real question still goes to Claude, without the guide turns in its history
        out, text = self.say(ag, cid, "how is the loop doing?")
        self.assertEqual(len(self.claude.seen), 1)
        blob = json.dumps(self.claude.seen[0]["messages"])
        self.assertNotIn("settings were reset", blob)
        self.assertNotIn("start guide", blob)
        self.assertEqual(self.claude.seen[0]["messages"][0]["role"], "user")
        v = ag.view(cid)
        self.assertEqual([i["kind"] for i in v["items"]].count("user"), 4)
        self.assertEqual(v["items"][1]["model"], ta.CODE_MODEL)
        # stop: a bare "pass" is an ordinary message again
        self.say(ag, cid, "stop guide")
        self.say(ag, cid, "pass")
        self.assertEqual(len(self.claude.seen), 2)

    def test_loose_words_start_chat_not_answers(self):
        ag = self.agent2("The loop is fine.", "Nothing failed.", "It means x.", "Sure.", settings={"live_guide": True})
        cid = ag.new_conversation()["id"]
        self.say(ag, cid, "start guide")
        for i, t in enumerate(["ok so how is the loop doing?", "done with that, what failed last night?",
                               "x marks the spot, explain the report", "later can you check the pool"]):
            self.say(ag, cid, t)
            self.assertEqual(len(self.claude.seen), i + 1, t)
        self.assertEqual(ag.guide().state()["answers"], {})      # nothing recorded
        out, text = self.say(ag, cid, "ok")                      # the whole message is still an answer
        self.assertIn("S1: pass", text)
        self.assertEqual(len(self.claude.seen), 4)

    def test_finished_round_hands_the_chat_back_to_claude(self):
        ag = self.agent2("Here you go.", settings={"live_guide": True})
        cid = ag.new_conversation()["id"]
        self.say(ag, cid, "start guide")
        g = ag.guide()
        for _ in range(len(g.live())):
            out, text = self.say(ag, cid, "skip")
        self.assertIn("last live check", text)
        self.assertFalse(ag.guide_active(cid))
        self.assertEqual(self.claude.seen, [])
        self.say(ag, cid, "pass")                                # an ordinary message again
        self.assertEqual(len(self.claude.seen), 1)

    def test_switched_off_tools_are_not_sent(self):
        ag = self.agent2("Fine.")
        cid = ag.new_conversation()["id"]
        self.say(ag, cid, "how is the loop doing?")
        names = {t["name"] for t in self.claude.seen[0]["tools"]}
        self.assertNotIn("live_checks", names)
        self.assertNotIn("task_pool", names)
        self.assertIn("loop_status", names)
        ag._settings = {"live_guide": True}
        (self.split / "settings.json").write_text(json.dumps({"rotating_pool": True}))
        self.assertTrue({"live_checks", "task_pool"} <= {t["name"] for t in ag.tools()})

    def test_pool_words_only_when_the_pool_is_on(self):
        ag = self.agent2("I don't know.")
        cid = ag.new_conversation()["id"]
        out, _ = self.say(ag, cid, "today's pool")
        self.assertEqual(len(self.claude.seen), 1)
        (self.split / "settings.json").write_text(json.dumps({"rotating_pool": True}))
        out, text = self.say(ag, cid, "today's pool")
        self.assertEqual(out["model"], ta.CODE_MODEL)
        self.assertIn("Today's pool", text)
        self.assertNotIn("chat-h01", text)
        reqs = []
        real = self.api.complete

        def spy(prompt, **kw):
            reqs.append((prompt, kw))
            return real(prompt, **kw)
        with mock.patch.object(self.api, "complete", spy):
            out, text = self.say(ag, cid, "reassess now")
        self.assertIn("skipped (nothing graded)", text)         # nothing graded yet: no call at all
        self.assertEqual(reqs, [])
        p = ag.pool()
        e = p.draw("b1", 2, "ab")
        p.record([{"case": i, "pass": False} for i in e["ids"]], e["ids"], "b1")
        with mock.patch.object(self.api, "complete", spy):
            out, text = self.say(ag, cid, "reassess now")
        self.assertIn("Pool reassessed", text)
        self.assertEqual(len(reqs), 1)
        self.assertEqual(reqs[0][1]["model"], "claude-haiku-5-5")
        self.assertNotIn("chat-h01", reqs[0][0])
        self.assertIn("Pool reassess:", text)                  # this fake gave no JSON: the code-only fallback
        self.assertEqual(len(self.claude.seen), 1)              # no chat (converse) call for either


if __name__ == "__main__":
    unittest.main()
