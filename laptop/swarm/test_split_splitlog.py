"""Tests for split/splitlog.py (design section 11). Temp folders only; nothing is sent anywhere."""
import json
import tempfile
import unittest
from pathlib import Path

from split import splitlog

STEP_TEXT = "Write the shift_times function for Sam's subtitles"
ANSWER = "def shift_times(lines, seconds): ..."
GOAL = "Fix the subtitles for Sam's movie night"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        self.t += 1.5
        return self.t


class DiscordLine(unittest.TestCase):
    def test_step_line_has_no_text(self):
        ev = {"kind": "result", "job": "j-7", "step": "s3", "step_kind": "draft", "device": "P3", "ok": True,
              "seconds": 28.4, "title": STEP_TEXT, "answer": ANSWER, "goal": GOAL, "why": "Sam said so"}
        line = splitlog.discord_line(ev)
        self.assertEqual(line, "P3 draft s3 pass 28 s")
        for word in ("shift_times", "Sam", "subtitles", "def", "movie"):
            self.assertNotIn(word, line)

    def test_unsafe_fields_dropped(self):
        ev = {"kind": "check", "step": "Sam's step", "step_kind": "gossip about Sam", "device": "P4",
              "status": "Sam is late", "verdict": "fail"}
        self.assertEqual(splitlog.discord_line(ev), "P4 fail")
        self.assertEqual(splitlog.discord_line({"kind": "result", "device": "Sam", "ok": True}), "")

    def test_odd_numbers_do_not_crash(self):
        self.assertEqual(splitlog.discord_line({"kind": "result", "device": "P3", "ok": True,
                                                "seconds": float("nan")}), "P3 pass")
        self.assertEqual(splitlog.discord_line({"kind": "deliver", "score": float("inf")}), "job deliver")

    def test_job_line_and_silent_kinds(self):
        self.assertEqual(splitlog.discord_line({"kind": "deliver", "job": "j-7", "ok": True, "score": 0.82,
                                                "steps": 4, "seconds": 41, "goal": GOAL}),
                         "job j-7 deliver pass score 0.82 4 steps 41 s")
        self.assertEqual(splitlog.discord_line({"kind": "card", "goal": GOAL}), "")


class Log(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "jobs" / "j-7"
        self.outbox = Path(self.tmp.name) / "outbox.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def test_round_trip(self):
        log = splitlog.JobLog(self.dir, "j-7", clock=Clock(), outbox=self.outbox)
        log.event("card", goal=GOAL)
        log.event("result", step="s3", step_kind="draft", device="P3", ok=True, seconds=28.4, answer=ANSWER)
        log.event("check", step="s3", step_kind="draft", device="P1", verdict="fail", seconds=3)
        log.tokens("P3", 600, 290)
        log.tokens("P3", 100, 10)
        log.tokens("helm", 2000, 500)
        log.event("deliver", ok=True, score=0.8, steps=1, seconds=40)
        evs = splitlog.load(self.dir)
        self.assertEqual([e["kind"] for e in evs], ["card", "result", "check", "tokens", "tokens", "tokens", "deliver"])
        self.assertEqual(evs[1]["answer"], ANSWER)                    # the job log keeps text: it stays on the laptop
        self.assertEqual(evs[0]["job"], "j-7")
        self.assertEqual(splitlog.JobLog.load(self.dir), evs)

        s = log.summary()
        self.assertEqual(s["tokens"], {"P3": {"in": 700, "out": 300, "calls": 2}})
        self.assertEqual((s["tokens_in"], s["tokens_out"]), (700, 300))
        self.assertEqual(s["helm"], {"in": 2000, "out": 500, "calls": 1})
        self.assertEqual(s["steps"], {"s3": "fail"})
        self.assertEqual(s["events"], 7)
        self.assertAlmostEqual(s["seconds"], 9.0)

        posts = [json.loads(x) for x in self.outbox.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(posts, [{"channel": "P3", "text": "P3 draft s3 pass 28 s"},
                                 {"channel": "P1", "text": "P1 draft s3 fail 3 s"},
                                 {"channel": "swarm", "text": "job j-7 deliver pass score 0.80 1 step 40 s"}])
        self.assertNotIn("Sam", self.outbox.read_text(encoding="utf-8"))

    def test_resume_keeps_tokens(self):
        splitlog.JobLog(self.dir, "j-7").tokens("L1", 50, 5)
        again = splitlog.JobLog(self.dir, "j-7")
        again.tokens("L1", 50, 5)
        self.assertEqual(again.summary()["tokens"]["L1"], {"in": 100, "out": 10, "calls": 2})

    def test_writing_never_fails_the_job(self):
        log = splitlog.JobLog(self.dir, "j-7")
        loop = {}
        loop["self"] = loop
        log.event("result", device="P3", extra=loop)          # not JSON-able: skipped, no exception
        log.tokens("P3", "lots", None)
        self.assertEqual(log.summary()["tokens"]["P3"], {"in": 0, "out": 0, "calls": 1})

    def test_bad_lines_skipped_and_missing_dir(self):
        self.assertEqual(splitlog.load(self.dir), [])
        log = splitlog.JobLog(self.dir, "j-7")
        log.event("plan", steps=2)
        with (self.dir / "job.jsonl").open("a", encoding="utf-8") as f:
            f.write("not json\n")
        self.assertEqual(len(splitlog.load(self.dir)), 1)


if __name__ == "__main__":
    unittest.main()
