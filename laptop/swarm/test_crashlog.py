import os
import tempfile
import time
import unittest
from pathlib import Path

import crashlog


class CrashLogTest(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())

    def run_fake(self, cmd, **kw):
        class R:
            stdout = ""
        if cmd[0] == "nvidia-smi":
            R.stdout = "71, 78.20, 96, 5321\n" if "--query-gpu" in cmd[1] else "C:\\Tools\\llama.cpp\\llama-server.exe, 5100\n"
        elif os.path.basename(cmd[0]).lower().startswith("adb"):
            R.stdout = "List of devices attached\nde55e241\tdevice\nabc\tunauthorized\nxyz\tdevice\n"
        return R

    def test_off_in_tests_unless_a_folder_is_named(self):
        self.assertIsNone(crashlog.folder())
        self.assertFalse(crashlog.event("nothing"))

    def test_a_line_holds_the_readings_and_the_last_request(self):
        crashlog.note("last", "n30 BIG_THINKING: write a plan, with\n commas")
        self.assertTrue(crashlog.once(lambda: {"l1_writing": "1", "busy": "L1 P3"}, self.d, self.run_fake))
        rows = crashlog.read_trace(self.d)
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual((r["gpu_c"], r["gpu_w"], r["vram_mb"], r["adb"], r["l1_writing"], r["busy"]), ("71", "78.20", "5321", "2", "1", "L1 P3"))
        self.assertEqual(r["gpu_apps"], "llama-server.exe:5100")
        self.assertEqual(r["last"], "n30 BIG_THINKING: write a plan, with commas")

    def write(self, at, **f):
        row = {"time": crashlog.stamp(at), "gpu_c": "70", "gpu_w": "75", "ac": "1", "battery": "100", "adb": "9", **f}
        crashlog._append("crash_trace.csv", crashlog.line(row), self.d)

    def test_a_gap_without_a_clean_stop_is_written_up_once(self):
        t = time.time() - 4000
        for i in range(30):
            self.write(t + i * 5, gpu_c=str(60 + i), adb="9" if i < 20 else "0", l1_writing="1" if i > 25 else "", last="n30 QUICK: who wrote dune")
        (self.d / "crash_events.log").write_text(
            f"{crashlog.stamp(t + 140)} request n30 QUICK: who wrote dune\n{crashlog.stamp(t + 141)} laptop model starts an answer\n", encoding="utf-8")
        for i in range(3):
            self.write(t + 400 + i * 5)                    # back up after the cut
        (self.d / "crash_events.log").open("a").write(f"{crashlog.stamp(t + 416)} service stop\n")
        self.write(t + 900)                                # a clean restart: not a crash
        self.assertEqual(crashlog.report(self.d, win=lambda at: "23:51:25 Microsoft-Windows-Kernel-Power 41 The system has rebooted"), 1)
        text = (self.d / "crash_report.txt").read_text()
        self.assertIn("graphics card heat: last 89 C, highest 89 C", text)
        self.assertIn("phones on adb: 0 at the end, was 9 ten minutes before", text)
        self.assertIn("laptop model starts an answer", text)
        self.assertIn("last request: n30 QUICK: who wrote dune", text)
        self.assertIn("Kernel-Power 41", text)
        self.assertEqual(crashlog.report(self.d, win=lambda at: ""), 0)      # not written twice


if __name__ == "__main__":
    unittest.main()
