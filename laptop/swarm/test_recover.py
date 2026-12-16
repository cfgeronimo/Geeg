import json
import tempfile
import unittest
from pathlib import Path

import recover


class FakeP:
    ADB = "adb"

    def __init__(self, root):
        self.GEEG_ROOT = root
        self.calls = []

    def load_workers(self):
        return {"P1": {"serial": "s1"}, "P2": {"serial": "s2"}, "PX": {"serial": recover.N30}}

    def adb(self, s, *a, check=True, timeout=300):
        self.calls.append(("adb", s) + a)
        return "package:app.geeg.test" if "pm list" in " ".join(a) and s == "s1" else ""

    def su(self, s, cmd, check=True, timeout=300):
        self.calls.append(("su", s, cmd))
        return ""


class W:
    def __init__(self, wid, w):
        self.wid = wid

    def ready(self, t):
        return self.wid == "P1"


class RecoverTest(unittest.TestCase):
    def test_sweeps_forwards_and_reports_without_touching_the_n30_or_the_kill_switch(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            p = FakeP(root)
            import subprocess
            old = subprocess.run
            subprocess.run = lambda *a, **k: type("R", (), {"stdout": b"List\ns1\tdevice\ns2\tdevice\n"})()
            try:
                rep = recover.recover(p, W, root, tries=1)
            finally:
                subprocess.run = old
            self.assertEqual((rep["ok"], rep["of"]), (1, 2))
            self.assertTrue(all(c[1] != recover.N30 for c in p.calls))
            self.assertIn(("adb", "s1", "forward", "tcp:18091", "tcp:8092"), p.calls)
            self.assertIn(("adb", "s1", "uninstall", "app.geeg.test"), p.calls)
            self.assertNotIn(("adb", "s2", "uninstall", "app.geeg.test"), p.calls)
            cmds = " ".join(c[2] for c in p.calls if c[0] == "su")
            self.assertNotIn("rm -f /data/geeg/disable", cmds)
            self.assertIn("pause-until", cmds)
            self.assertTrue(json.loads((root / "recover.json").read_text())["phones"]["P1"]["answers"])


if __name__ == "__main__":
    unittest.main()
