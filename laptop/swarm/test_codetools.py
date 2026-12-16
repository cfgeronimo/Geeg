import datetime as dt
import unittest

import codetools as t

TODAY = dt.date(2026, 12, 16)


class CodeToolsTest(unittest.TestCase):
    def test_units(self):
        self.assertEqual(t.convert("convert 5 miles to km"), "Converter: 5 miles = 8.05 km")
        self.assertEqual(t.convert("What is 72 F in C?"), "Converter: 72 °F = 22.2 °C")
        self.assertEqual(t.convert("how many ounces in 2 pounds"), "Converter: 2 pounds = 32 ounces")
        self.assertEqual(t.convert("2.5 hours in minutes"), "Converter: 2.5 hours = 150 minutes")
        self.assertIsNone(t.convert("convert 5 miles to kg"))            # not the same kind of thing
        self.assertIsNone(t.convert("convert this to a table"))

    def test_dates(self):
        self.assertIn("9 days away", t.dates("how many days until Christmas?", TODAY))
        self.assertIn("March 3, 2027 is 77 days away", t.dates("How many days until March 3?", TODAY))      # next year's
        self.assertIn("14 weeks and 6 days", t.dates("how many weeks between March 3 and June 15", TODAY))
        self.assertEqual(t.dates("what day is March 3, 2027?", TODAY), "Calendar: March 3, 2027 is a Wednesday")
        self.assertIn("Wednesday, January 6, 2027", t.dates("what is the date 3 weeks from now", TODAY))
        self.assertIn("349 days ago", t.dates("how many days since 2026-01-01", TODAY))
        self.assertIsNone(t.dates("how long until dinner", TODAY))

    def test_counting(self):
        self.assertIn("3 times", t.count("How many r's in strawberry?"))
        self.assertIn("4 words", t.count('how many words are in "the quick brown fox"?'))
        self.assertIn("2 times", t.count('how many times does "the" appear in "the cat and the dog"?'))
        self.assertIsNone(t.count("how many people live in Peru"))

    def test_only_plain_requests_are_taken(self):
        for q in ("What is the capital of France?", "Write a poem about miles and kilometres", "how long to boil an egg",
                  "Who wrote Dune?", "what did I decide about the garage shelves"):
            self.assertIsNone(t.which(q), q)
        self.assertEqual((t.which("10 kg to lbs"), t.which("how many days until Christmas"), t.which("how many e's in excellence")),
                         ("units", "dates", "count"))

    def test_the_hub_routes_them_and_hands_over_the_exact_line(self):
        import sqlite3
        import threading
        from hub import Hub
        from triage import Triage
        import laptop_app as a
        db = sqlite3.connect(":memory:", check_same_thread=False)
        db.row_factory = sqlite3.Row
        lock = threading.RLock()
        tr = Triage(db, lock, a.classify, ["QUICK_ANSWER", "LONG_RESEARCH", "BIG_THINKING"], None, a._KIND_RULES)
        hub = Hub(db, lock, tr, lambda: [], lambda kind, d: True)
        d = hub.route("convert 5 miles to km")
        self.assertEqual((d["route"], d["tool"]), ("tool", "units"))
        self.assertEqual(hub.run_helper("units", "convert 5 miles to km"), "Converter: 5 miles = 8.05 km")
        self.assertEqual(hub.route("what time is it")["tool"], "clock")
        self.assertEqual(hub.route("what is 17 times 23")["tool"], "calculator")


if __name__ == "__main__":
    unittest.main()
