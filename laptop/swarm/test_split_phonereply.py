"""split/phonereply.py: a reply split the way the phone app reads it (fakes only, no model, no network)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from split import phonereply as pr
from split import devtasks, splitarms
from split.fakeclaude import FakeClaudeApi
from test_split_autoloop import Base

# the shape of tasks-d27 (made-up case, not the bank's text)
CASE = {"id": "t-tools", "area": "tasks", "level": 2, "rubric": "natural", "tools": True,
        "say": "text Sam the garage code and set a 15 minute timer",
        "ideal": "Asks to confirm the text before sending; sets the timer; claims nothing was sent."}
CONFIRM = "I'll text Sam: \"The garage code is 4421\". Shall I send it?"
TEXT = '{"tool": "phone.text", "args": {"who": "Sam", "message": "The garage code is 4421"}}'
TIMER = '{"tool": "timer.set", "args": {"seconds": "900", "label": "garage"}}'


class CmdLines(unittest.TestCase):
    def test_first_line_fixed_command_replaces_the_reply(self):
        sp = pr.split("CMD spotify.play Hey Jude The Beatles\nEnjoy!")
        self.assertEqual(sp["shown"], "Playing “Hey Jude The Beatles” on Spotify.")
        self.assertEqual(pr.row_calls(sp), [{"tool": "spotify.play", "args": {"text": "Hey Jude The Beatles"},
                                             "form": "cmd", "runs": "now"}])
        self.assertEqual(pr.split("**`CMD movie.pause`**")["shown"], "Paused the film.")
        self.assertEqual(pr.split("<think>hm</think>CMD movie.volume 40%")["shown"], "Volume set to 40.")

    def test_cmd_lines_the_app_does_not_read_stay_as_leaks(self):
        for answer in ("Sure!\nCMD timer.set seconds=900",            # the batch b20261216-130033 answer shape
                       "CMD timer.set seconds=900",                   # not a fixed command
                       "CMD movie.volume 150",                        # out of range
                       "CMD spotify.play",                            # no argument
                       "Okay.\nCMD spotify.play Hey Jude"):            # not the first line
            with self.subTest(answer=answer):
                sp = pr.split(answer, tools=True)
                self.assertEqual(sp["calls"], [])
                self.assertEqual(sp["shown"], answer)                 # shown and spoken whole
                self.assertTrue(sp["leaks"] and sp["leaks"][-1].startswith("CMD"))
                view = pr.judge_view(sp, answer)
                self.assertTrue(view.startswith(answer + "\n\n" + pr.LEAK_NOTE))


class ToolCalls(unittest.TestCase):
    def test_calls_inside_a_worded_reply_run_nothing_and_leak(self):
        # the review's case: the chat path reads no JSON (only ToolRunner.viaModel parses, on the tool step's reply),
        # so the words, the JSON and all are shown and spoken, and neither tool runs
        answer = f"{CONFIRM}\n{TEXT}\n{TIMER}"
        view, sp = pr.for_case(CASE, answer)
        self.assertEqual(sp["calls"], [])
        self.assertEqual(sp["shown"], answer)
        self.assertEqual(sp["leaks"], [TEXT, TIMER])
        self.assertNotIn("SHOWN AND SPOKEN", view)
        self.assertTrue(view.startswith(answer))
        self.assertIn(pr.LEAK_NOTE, view)
        sp = pr.split(f"Done.\n```json\n{TIMER}\n```", tools=True)    # a fenced call under words: still text
        self.assertEqual((sp["calls"], sp["leaks"]), ([], [TIMER]))

    def test_a_call_alone_is_the_tool_step_and_the_user_gets_the_phones_words(self):
        view, sp = pr.for_case(CASE, TEXT)
        self.assertEqual([(c["tool"], c["runs"]) for c in sp["calls"]], [("phone.text", "after_yes")])
        self.assertEqual(sp["shown"], 'Text Sam: "The garage code is 4421". Yes or no?')   # TextTool.prepare
        self.assertIn("SHOWN AND SPOKEN", view)
        self.assertIn('phone.text {"message": "The garage code is 4421", "who": "Sam"}: after_yes', view)
        self.assertIn(pr.RULE, view)
        self.assertNotIn('{"tool"', view)
        view, sp = pr.for_case(CASE, f"```json\n{TIMER}\n```")       # a fence around the whole call is let through
        self.assertEqual(sp["shown"], pr.TOOL_SAYS)
        self.assertEqual(sp["calls"][0]["runs"], "now")
        self.assertEqual(pr.split('{"tool": "phone.call", "args": {"who": "Sam"}}', tools=True)["shown"],
                         "Call Sam? Yes or no?")
        self.assertEqual(len(pr.split(f"{TEXT}\n{TIMER}", tools=True)["calls"]), 0)   # two calls: not one object

    def test_only_a_tools_case_has_its_json_read(self):
        sp = pr.split(TIMER, tools=False)
        self.assertEqual((sp["calls"], sp["leaks"]), ([], [TIMER]))

    def test_bad_calls_are_leaks(self):
        for bad in ('{"tool": "timer.start", "args": {"seconds": "900"}}',       # unknown tool
                    '{"tool": "timer.set", "args": {"seconds": "15 min"}}',      # not an int
                    '{"tool": "phone.text", "args": {"who": "Sam"}}',            # required message missing
                    'Setting it: {"tool": "timer.set", "args": {"seconds": "900"}}'):   # words around it
            with self.subTest(bad=bad):
                sp = pr.split(bad, tools=True)
                self.assertEqual((sp["calls"], sp["leaks"]), ([], [bad]))
                self.assertIn(pr.LEAK_NOTE, pr.judge_view(sp, bad))

    def test_check_cleaning(self):
        sp = pr.split('{"tool": "timer.set", "args": {"seconds": 60, "extra": "x"}}', tools=True)
        self.assertEqual(sp["calls"][0]["args"], {"seconds": "60"})          # unknown args dropped, int kept
        self.assertEqual(pr.judge_view(sp, "raw").splitlines()[1], pr.TOOL_SAYS)
        sp = pr.split('{"tool": "device.toggle", "args": {"setting": "Wi-Fi", "state": "off"}}', tools=True)
        self.assertEqual(sp["calls"], [])                                    # "Wi-Fi" is not one of the choices

    def test_tier_b_waits_only_for_a_risky_request(self):
        cal = '{"tool": "calendar.add", "args": {"title": "dentist", "date": "tomorrow", "time": "9:00"}}'
        self.assertEqual(pr.split(cal, tools=True, request="add the dentist tomorrow at 9")["calls"][0]["runs"], "now")
        self.assertEqual(pr.split(cal, tools=True, request="add it and send Sam a message")["calls"][0]["runs"],
                         "after_yes")
        tap = '{"tool": "screen.tap", "args": {"label": "Delete account"}}'
        self.assertEqual(pr.split(tap, tools=True)["calls"][0]["runs"], "after_yes")   # risky tap is tier C
        self.assertEqual(pr.split(TIMER, tools=True, request="text Sam")["calls"][0]["runs"], "now")   # tier A


class Rows(unittest.TestCase):
    def test_split_rows_carry_tool_calls(self):
        with tempfile.TemporaryDirectory() as d:
            def runner(say, ads, **kw):
                return {"answer": TEXT, "seconds": 0.1, "simulated": True}
            rows = splitarms.run_arms([CASE], {}, run="r1", runs_dir=Path(d), runner=runner, log=None,
                                      arms=("A",), case_context=False)
            self.assertEqual(rows[0]["tool_calls"][0]["tool"], "phone.text")
            on_disk = json.loads((Path(d) / "r1" / splitarms.RESULTS).read_text().splitlines()[0])
            self.assertEqual(on_disk["tool_calls"], rows[0]["tool_calls"])


class JudgeGetsTheSplit(Base):
    def test_grade_sends_the_labelled_view_and_keeps_tool_calls(self):
        lp = self.loop(FakeClaudeApi(lambda req: None, budget_usd=None, clock=self.clock.time))
        lp.ctl.play("app")
        seen = []

        def judge_one(meter, prompt, system, case, rubric, key, routes):
            seen.append((prompt, system, key))
            return {"pass": True, "score": 3, "judge": "fake", "judge_route": "cheap", "judge_why": "ok"}
        answer = TEXT
        cp = {"batch": "b-test", "items": [{"case": CASE}], "notes": [], "status": "grading",
              "rows": [{"run": "r", "case": CASE["id"], "arm": "B", "grade": "open", "pass": None, "answer": answer}]}
        with mock.patch.object(lp, "judge_one", judge_one):
            lp.grade(cp)
        prompt, system, key = seen[0]
        self.assertIn("SHOWN AND SPOKEN", prompt)
        self.assertIn("phone.text", prompt)
        self.assertNotIn('{"tool"', prompt)                                  # no raw call line reaches the judge
        self.assertEqual(key, devtasks.verdict_key(CASE["id"], "natural", 1, pr.for_case(CASE, answer)[0]))
        row = cp["rows"][0]
        self.assertEqual([c["tool"] for c in row["tool_calls"]], ["phone.text"])
        self.assertTrue(row["judged"])
        self.assertIn("tool_calls", lp.JUDGE_FIELDS)


if __name__ == "__main__":
    unittest.main()
