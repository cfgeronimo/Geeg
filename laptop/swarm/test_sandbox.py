"""The sandbox's test runner: what a farm reads from it, and what never leaves the laptop in an archive."""
import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import sandbox

GOOD = "import unittest\nclass T(unittest.TestCase):\n    def test_a(self): pass\n    def test_b(self): pass\n    @unittest.skip('later')\n    def test_c(self): pass\n"
BAD = "import unittest\nclass T(unittest.TestCase):\n    def test_a(self): self.assertEqual(1, 2)\n"
EMPTY = "x = 1\n"


class RunnerTest(unittest.TestCase):
    def run_files(self, **files):
        here = Path(tempfile.mkdtemp())
        for name, src in files.items():
            (here / f"{name}.py").write_text(src)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = sandbox.run_tests([f"{n}.py" for n in files], Path(tempfile.mkdtemp()), here=here)
        return code, [json.loads(ln) for ln in out.getvalue().splitlines()]

    def test_one_line_per_file_with_whole_numbers_and_a_last_line(self):
        code, lines = self.run_files(test_good=GOOD)
        self.assertEqual(code, 0)
        r = lines[0]
        self.assertEqual((r["file"], r["ok"], r["tests"], r["skipped"]), ("test_good.py", True, 3, 1))
        self.assertIsInstance(r["tests"], int)
        self.assertTrue(r["ran"].startswith("Ran 3 tests"))                 # unittest's own line stays for people
        self.assertEqual(lines[-1], {"done": True, "files": 1, "failed": 0})

    def test_a_failure_and_a_file_that_ran_nothing_are_not_green(self):
        code, lines = self.run_files(test_bad=BAD, test_empty=EMPTY, test_good=GOOD)
        self.assertEqual(code, 1)
        by = {r["file"]: r for r in lines[:-1]}
        self.assertFalse(by["test_bad.py"]["ok"])
        self.assertIn("FAIL:", by["test_bad.py"]["why"])
        self.assertEqual((by["test_empty.py"]["ok"], by["test_empty.py"]["tests"]), (False, 0))
        self.assertEqual(lines[-1], {"done": True, "files": 3, "failed": 2})

    def test_the_sandbox_refuses_the_live_folder_and_ports(self):
        for root, port in ((Path("c:" + chr(92) + "geeg"), 8779), (Path(tempfile.mkdtemp()), 8770)):
            with self.assertRaises(SystemExit):
                sandbox.check(root, port, None)


class ArchiveTest(unittest.TestCase):
    def test_an_archive_for_a_phone_leaves_out_cfgs_starter_memory_and_the_results(self):
        repo = Path(__file__).resolve().parents[2]
        if not (repo / ".gitattributes").exists():
            self.skipTest("an archive on a phone: the rule has already been applied")
        rules = (repo / ".gitattributes").read_text()
        for path in ("laptop/swarm/mind-seed/**", "laptop/swarm/results/**", "laptop/swarm/workers.json"):
            self.assertIn(path + " export-ignore", rules)
        if not (repo / ".git").exists():
            self.skipTest("not a git checkout (an archive on a phone): the rule has already been applied")
        r = subprocess.run(["git", "archive", "--worktree-attributes", "--format=tar", "HEAD", "laptop"], cwd=str(repo), capture_output=True)
        if r.returncode != 0:
            self.skipTest("git archive is not available here")
        import tarfile
        names = tarfile.open(fileobj=io.BytesIO(r.stdout)).getnames()
        self.assertTrue(any(n.endswith("laptop/swarm/sandbox.py") for n in names))
        left = [n for n in names if "mind-seed/" in n or n.endswith("workers.json") or ("/results/" in n and not n.endswith(("benchmark30.json", "/results/")))]
        self.assertFalse([n for n in left if not n.endswith("/")])
        self.assertTrue(any(n.endswith("results/benchmark30.json") for n in names))      # the 30 made-up tasks the tests read


if __name__ == "__main__":
    unittest.main()
