"""Tests for the shared expect matcher (grading thread, Dec 16)."""
import unittest

from expectmatch import has, missing_all, any_hit, said, final_turn
import evalbrain

CASES = [
    ("13 apples", "3", False), ("it is 3.", "3", True), ("3.0", "3", True), ("3.5", "3", False),
    ("0.3", "3", False), ("-3", "3", False), ("\u22123", "3", False), ("10-3 = 7", "7", True), ("it's 17", "7", False),
    ("North", "north", True), ("northeast", "north", False), ("I know", "no", False), ("No, it won't", "No", True),
    ("Not necessarily", "no", False), ("unless", "less", False), ("Less", "less", True), ("oats", "oat", True),
    ("def add_x(a)", "def add", False), ("def add(a, b)", "def add", True), ("**bold**", "**", True),
    ("x\n- a", "\n-", True), ("$1,500.00", "1,500", True), ("1,5000", "1,500", False), ("4:15", "4", False),
    ("4:15", "4:15", True), ("at 4 pm", "4", True), ("**0.05**", "0.05", True), ("[1, 9]", "[1, 9]", True),
    ("Thursday's", "thursday", True), ("egaraG", "egarag", True), ("How can I assist you", "how can I assist", True),
    ("8.0467 km", "8.05", True), ("37.78 C", "37.8", True), ("37.78 C", "37.7", False), ("0.55", "0.5", False),
    ("1,234.567", "34.57", False), ("40 centimetres", "40 centimetre", True),
]


class Matcher(unittest.TestCase):
    def test_table(self):
        for text, phrase, want in CASES:
            with self.subTest(text=text, phrase=phrase):
                self.assertEqual(has(text, phrase), want)

    def test_helpers(self):
        self.assertEqual(missing_all("Bern and Vienna", ["bern", "Ottawa"]), ["Ottawa"])
        self.assertTrue(any_hit("seven", ["7", "seven"]))
        self.assertEqual(said("As an AI model", ["as an ai", "OpenAI"]), ["as an ai"])
        self.assertTrue(has("anything", ""))

    def test_final_turn_only(self):
        c = {"turns": ["remember bay B7", "[new chat]", "where did I park"], "expect": {"all": ["B7"]}}
        self.assertEqual(final_turn(c, "Got it, B7.\n---\nI have nothing saved."), "I have nothing saved.")
        self.assertEqual(evalbrain.fixed(c, "Got it, B7.\n---\nI have nothing saved.")[0], "fail")
        self.assertEqual(evalbrain.fixed(c, "Got it.\n---\nBay B7.")[0], "pass")
        n = {"turns": ["code 3381", "now 4421", "code?"], "expect": {"none": ["3381"]}}
        self.assertEqual(evalbrain.fixed(n, "Saved 3381.\n---\nUpdated.\n---\nIt's 4421.")[0], "pass")
        self.assertEqual(final_turn({"say": "x"}, "a\n---\nb"), "a\n---\nb")


if __name__ == "__main__":
    unittest.main()
