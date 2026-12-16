"""Ready answers: today's plan, open tasks and recent decisions come from the laptop's records, by code."""
import datetime
import tempfile
import time
import unittest

import precompute
from hub import Hub
from mind import Mind

NOW = time.mktime((2026, 12, 16, 9, 0, 0, 0, 0, -1))      # a Wednesday morning


class ReadyTest(unittest.TestCase):
    def setUp(self):
        self.m = Mind(tempfile.mkdtemp())
        self.r = precompute.Ready(self.m, now=lambda: NOW)

    def test_which_question_is_which(self):
        for q, k in (("what's my plan today", "plan"), ("What am I doing today?", "plan"), ("what do I have today", "plan"),
                     ("what are my open tasks", "tasks"), ("what's left to do", "tasks"), ("list my to-dos", "tasks"),
                     ("what did I decide recently", "decisions"), ("recent decisions", "decisions"),
                     ("what's the plan for the garage shelves", None), ("what time is it", None),
                     ("write a plan for today that covers " + "the launch " * 12, None)):
            self.assertEqual(precompute.which(q), k, q)

    def test_nothing_in_the_records_means_no_ready_answer(self):
        self.assertIsNone(self.r.answer("what's my plan today"))
        self.assertIsNone(self.r.answer("what are my open tasks"))
        self.assertIsNone(self.r.answer("what did I decide recently"))
        self.assertIsNone(self.r.answer("how tall is Everest"))

    def test_open_tasks_by_project(self):
        p = self.m.add_project("Garage")
        self.m.x("INSERT INTO task(project, text, done, updated) VALUES(?,?,0,?)", (p["id"], "Buy the brackets", NOW))
        self.m.x("INSERT INTO task(project, text, done, updated) VALUES(?,?,1,?)", (p["id"], "Measure the wall", NOW))
        a = self.r.answer("what are my open tasks?")
        self.assertIn("1 open task", a)
        self.assertIn("Garage:", a)
        self.assertIn("Buy the brackets", a)
        self.assertNotIn("Measure the wall", a)
        self.m.x("INSERT INTO task(project, text, done, updated) VALUES(?,?,0,?)", (p["id"], "Paint the shelf", NOW + 5))
        self.assertIn("2 open tasks", self.r.answer("what are my open tasks?"))      # the records changed: put together again

    def test_recent_decisions_only(self):
        p = self.m.add_project("Garage")
        self.m.x("INSERT INTO decision(project, text, at) VALUES(?,?,?)", (p["id"], "Steel shelves, open style", NOW - 86400))
        self.m.x("INSERT INTO decision(project, text, at) VALUES(?,?,?)", (p["id"], "An old choice", NOW - 40 * 86400))
        a = self.r.answer("what did I decide recently")
        self.assertIn("Dec 15, Garage: Steel shelves, open style", a)
        self.assertNotIn("old choice", a)

    def test_the_plan_is_only_what_names_today(self):
        add = lambda cat, text, at: self.m.x("INSERT INTO memory(category, text, source, created, updated) VALUES(?,?,?,?,?)", (cat, text, "n30", at, at))
        add("EVENT", "Dentist on Wednesday at 3 pm", NOW - 2 * 86400)
        add("PLAN", "Today I want to finish the shelf", NOW - 3600)
        add("PLAN", "Today I call the bank", NOW - 5 * 86400)            # said last week: that "today" is over
        add("EVENT", "Beach day next Wednesday", NOW - 86400)
        add("EVENT", "Pick up the parcel tomorrow", NOW - 86400)
        add("EVENT", "Flight on December 20", NOW - 86400)
        a = self.r.answer("what's my plan today")
        self.assertIn("Wednesday, December 16", a)
        for yes in ("Dentist", "finish the shelf", "parcel"):
            self.assertIn(yes, a)
        for no in ("bank", "Beach", "Flight"):
            self.assertNotIn(no, a)
        self.assertEqual(self.r.refresh(), {"plan": True, "tasks": False, "decisions": False})
        card = self.r.card()
        self.assertEqual((card["day"], card["tasks"], card["decisions"]), ("2026-12-16", None, None))
        self.assertIn("Dentist", card["plan"])

    def test_the_hub_routes_it_as_a_tool_with_no_model(self):
        p = self.m.add_project("Garage")
        self.m.x("INSERT INTO task(project, text, done, updated) VALUES(?,?,0,?)", (p["id"], "Buy the brackets", NOW))
        hub = Hub.__new__(Hub)
        hub.ready, hub.media_parse = self.r.answer, None
        d = {"product": "answer", "route": "direct", "tool": None}
        self.assertTrue(hub._tool(d, "what are my open tasks") is not False)
        self.assertEqual((d["route"], d["tool"]), ("tool", "ready"))
        d = {"product": "answer", "route": "direct", "tool": None}
        hub._tool(d, "what did I decide recently")           # nothing in the records: not a ready answer
        self.assertNotEqual(d["tool"], "ready")


if __name__ == "__main__":
    unittest.main()
