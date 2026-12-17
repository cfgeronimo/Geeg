"""Products: a document, a spreadsheet and a code project are each checked, redone and moved up before 'done'."""
import tempfile
import unittest
import zipfile
from pathlib import Path

import products

DOC = "# Beach day plan\n\n## Morning\n\n" + "We pack the car and drive to the coast early. " * 20 + "\n\n## Afternoon\n\n" + \
      "We swim, eat lunch and rest in the shade. " * 12 + "\n"
SHEET = "```csv\nitem,cost,store\nmilk,3.5,\"Fred, Meyer\"\nbread,2,Safeway\n```"
GOOD = ("`add.py`\n```python\ndef add(a, b):\n    return a + b\n```\n`test_add.py`\n```python\nimport unittest\nfrom add import add\n\n"
        "class T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n```\n")
BAD = GOOD.replace("return a + b", "return a - b")


def brain(*answers):
    left, seen = list(answers), []

    def ask(msgs, max_tokens):
        seen.append(msgs)
        return left.pop(0)
    ask.seen = seen
    return ask


class Products(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_document_saved_in_three_forms(self):
        r = products.make("document", "Write a plan for a beach day", [("L1", brain(DOC))], self.root)
        self.assertTrue(r["ok"], r)
        self.assertEqual(sorted(Path(f).suffix for f in r["files"]), [".docx", ".html", ".md"])
        docx = next(f for f in r["files"] if f.endswith(".docx"))
        with zipfile.ZipFile(Path(r["dir"]) / docx) as z:
            self.assertIn("Beach day plan", z.read("word/document.xml").decode())
        self.assertEqual((r["tries"], r["by"]), (1, "L1"))

    def test_outline_is_redone_then_moved_up(self):
        small = brain("# Plan\n\nHere is an outline. Would you like me to write it?", "# Plan\n\nShort.")
        big = brain(DOC)
        steps = []
        r = products.make("document", "Write a plan for a beach day", [("L1", small), ("Claude", big)], self.root, on_step=steps.append)
        self.assertTrue(r["ok"], r)
        self.assertEqual((r["tries"], r["by"]), (3, "Claude"))
        self.assertIn("Problems found by the check", small.seen[1][-1]["content"])
        self.assertTrue(any("moved up to Claude" in s for s in steps))

    def test_document_fails_honestly(self):
        r = products.make("document", "Write a 600 word report on tea", [("L1", brain("# Tea\n\nTea is nice.", "# Tea\n\nTea is nice."))], self.root)
        self.assertFalse(r["ok"])
        self.assertTrue(any("Too short" in p for p in r["problems"]))

    def test_spreadsheet(self):
        r = products.make("spreadsheet", "Make a shopping budget sheet", [("L1", brain(SHEET))], self.root)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["summary"], "2 rows, 3 columns")
        with zipfile.ZipFile(Path(r["dir"]) / next(f for f in r["files"] if f.endswith(".xlsx"))) as z:
            sheet = z.read("xl/worksheets/sheet1.xml").decode()
        self.assertIn("<v>3.5</v>", sheet)
        self.assertIn("Fred, Meyer", sheet)

    def test_ragged_sheet_is_redone(self):
        ask = brain("```csv\na,b\n1,2,3\n4,5\n```", SHEET)
        r = products.make("spreadsheet", "budget", [("L1", ask)], self.root)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["tries"], 2)
        self.assertIn("Row 2 has 3 columns", ask.seen[1][-1]["content"])

    def test_code_runs_its_tests(self):
        r = products.make("code", "Write an add function", [("L1", brain(GOOD))], self.root)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["files"], ["add.py", "test_add.py"])
        self.assertIn("1 tests passed", r["summary"])

    def test_failing_tests_go_back_with_the_output(self):
        ask = brain(BAD, GOOD)
        r = products.make("code", "Write an add function", [("L1", ask)], self.root)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["tries"], 2)
        self.assertIn("AssertionError", ask.seen[1][-1]["content"])

    def test_code_without_tests_or_with_todo_is_not_done(self):
        r = products.make("code", "add", [("L1", brain("`add.py`\n```python\ndef add(a, b):\n    pass  # TODO\n```"))], self.root, redo=0)
        self.assertFalse(r["ok"])
        self.assertTrue(any("no test file" in p for p in r["problems"]))
        self.assertTrue(any("not complete" in p for p in r["problems"]))

    def test_file_names_cannot_leave_the_folder(self):
        self.assertIsNone(products.safe_name("../../evil.py"))
        self.assertIsNone(products.safe_name("C:/Windows/x.py"))
        self.assertEqual(products.safe_name("./pkg/a.py"), "pkg/a.py")

    def test_a_brain_that_errors_moves_up(self):
        def broken(msgs, max_tokens):
            raise RuntimeError("down")
        r = products.make("spreadsheet", "budget", [("P2", broken), ("L1", brain(SHEET))], self.root)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["by"], "L1")

    def test_tests_run_without_secrets(self):
        seen = {}

        def run(cmd, **kw):
            seen.update(kw["env"])
            raise OSError("no")
        import os
        os.environ["GEEG_TOKEN"] = "x"
        try:
            ok, _ = products.run_tests(Path(self.root), run)
        finally:
            del os.environ["GEEG_TOKEN"]
        self.assertFalse(ok)
        self.assertNotIn("GEEG_TOKEN", seen)



class RedoKeepsTests(unittest.TestCase):
    def test_a_redo_that_drops_the_tests_keeps_the_old_ones(self):
        import tempfile
        first = "slug.py\n```python\ndef slug(s):\n    return s.upper()\n```\ntest_slug.py\n```python\nimport unittest\nfrom slug import slug\n\nclass T(unittest.TestCase):\n    def test_it(self):\n        self.assertEqual(slug('A b'), 'a-b')\n```\n"
        second = "slug.py\n```python\ndef slug(s):\n    return s.lower().replace(' ', '-')\n```\n"
        gave, seen = [first, second], []

        def ask(msgs, max_tokens):
            seen.append(msgs)
            return gave[len(seen) - 1]
        with tempfile.TemporaryDirectory() as d:
            r = products.make("code", "write slug(s)", [("L1", ask)], d)
        self.assertTrue(r["ok"], r["problems"])
        self.assertEqual(r["files"], ["slug.py", "test_slug.py"])
        self.assertIn("the test file too", seen[1][-1]["content"])

if __name__ == "__main__":
    unittest.main()
