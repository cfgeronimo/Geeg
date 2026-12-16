import json
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import laptop_app as a
import swap
from experiments import Experiments
from test_laptop_app import WORKERS, FakeFetch, drain, fresh
from testsuite import SUITES, TestRunner, grade


class GradeTest(unittest.TestCase):
    def test_checks(self):
        self.assertTrue(grade({"re": r"\b391\b"}, "391"))
        self.assertFalse(grade({"re": r"\b391\b"}, "3910"))
        self.assertTrue(grade({"any": ["canberra"]}, "Canberra."))
        self.assertTrue(grade({"json": True, "all": ["dana"]}, 'Here: {"name": "Dana", "phone": "555"}'))
        self.assertFalse(grade({"json": True}, "{name: Dana}"))
        self.assertFalse(grade({"words": 3, "any": ["late"]}, "I will be a little late tonight"))
        self.assertTrue(grade({"any": ["yes"]}, "<think>maybe no</think>Yes"))
        self.assertFalse(grade({}, ""))

    def test_every_suite_has_tests(self):
        for k, v in SUITES.items():
            self.assertTrue(v, k)
            for t in v:
                self.assertTrue(t["p"] and t["t"] > 0)


class RunnerTest(unittest.TestCase):
    def setUp(self):
        self.s, self.l = fresh()
        self.e = Experiments(self.s.db, self.s.lock, self.l)
        self.r = TestRunner(self.s, self.l, self.e)

    def answers(self, b):
        p = b["messages"][-1]["content"]
        return {"17 times 23": "391", "capital of Australia": "Canberra", "3.5 hours": "210",
                "backwards": "yrassecen", "97 a prime": "No"}.get(next((k for k in (
                    "17 times 23", "capital of Australia", "3.5 hours", "backwards", "97 a prime") if k in p), ""), "?")

    def test_run_grades_learns_and_skips_auto_credit(self):
        exp = self.e.add("QUICK_ANSWER", "Huihui-Qwen3.5-2B-abliterated.Q8_0", worker="P1")
        d = a.LearningDispatcher(self.s, self.l, fetch=FakeFetch({"P1": self.answers}, tps={"P1": 6.0}))
        run = self.r.start(exp["id"], "P1")
        self.assertEqual(run["total"], 5)
        for _ in range(10):
            drain(d, None, 1)
            self.r.tick()
        run = self.r.get(run["id"])
        self.assertEqual((run["state"], run["passed"]), ("done", 4))   # "97 a prime" answered wrong
        self.assertEqual(run["tg_tps"], 6.0)
        self.assertEqual(self.l.quality("QUICK_ANSWER", WORKERS[1]["model"]), (4.0, 1.0))  # no extra 0.5 credits
        self.assertTrue(all(self.s.get(t)["worker"] == "P1" for t in run["tasks"]))

    def test_refuses_when_model_not_loaded_or_wrong_phone(self):
        exp = self.e.add("QUICK_ANSWER", "Other-4B.Q4_K_M")
        with self.assertRaisesRegex(ValueError, "load Other-4B"):
            self.r.start(exp["id"], "P1")
        exp2 = self.e.add("QUICK_ANSWER", "Huihui-Qwen3.5-2B-abliterated.Q8_0", worker="P5")
        with self.assertRaisesRegex(ValueError, "for P5"):
            self.r.start(exp2["id"], "P1")

    def test_start_all_one_run_per_loaded_phone(self):
        self.e.add("extract", "Huihui-Qwen3.5-0.8B-abliterated.Q8_0")
        self.e.add("check", "Huihui-Qwen3.5-0.8B-abliterated.Q8_0")
        self.e.add("draft", "Not-Loaded-2B.Q4_K_M")
        runs = self.r.start_all()
        self.assertEqual([x["worker"] for x in runs], ["P9"])   # one run per phone at a time


class SwapTest(unittest.TestCase):
    def test_load_pushes_when_missing_then_serves(self):
        s, l = fresh()
        d = Path(tempfile.mkdtemp())
        (d / "lib").mkdir()
        (d / "lib" / "M-2B.Q4_K_M.gguf").write_bytes(b"x")
        (d / "workers" / "P5").mkdir(parents=True)
        (d / "workers" / "P5" / "serve.json").write_text(json.dumps({"threads": 2, "cpumask": "c0", "ctx": 4096}))
        calls = []
        prov = mock.Mock(MODELS_DIR=d / "lib", GEEG_ROOT=d)
        prov.load_workers.return_value = {"P5": {"serial": "ZD222MQC7Z"}}
        prov.su.return_value = "No such file"
        prov.cmd_push_model.side_effect = lambda *x: calls.append(("push",) + x[2:])
        prov.cmd_serve.side_effect = lambda *x: calls.append(("serve",) + x[2:])
        st = swap.load(s, "P5", "M-2B.Q4_K_M", prov=prov, reload_workers=lambda: [])
        self.assertEqual(st["state"], "loaded")
        self.assertEqual(calls, [("push", "M-2B.Q4_K_M.gguf"), ("serve", "M-2B.Q4_K_M.gguf", "2", "c0", "4096")])

    def test_load_refusals(self):
        s, l = fresh()
        with self.assertRaisesRegex(ValueError, "by hand"):
            swap.load_async(s, "L1", "x")
        prov = mock.Mock(MODELS_DIR=Path(tempfile.mkdtemp()))
        prov.load_workers.return_value = {"P5": {"serial": "z"}}
        with self.assertRaisesRegex(ValueError, "download it"):
            swap.load(s, "P5", "missing-2B", prov=prov, reload_workers=lambda: [])


class LauncherTest(unittest.TestCase):
    def test_config_makes_tokens_once(self):
        import importlib.util
        from importlib.machinery import SourceFileLoader
        loader = SourceFileLoader("geeglaptop", str(Path(__file__).parent / "GeegLaptop.pyw"))
        m = importlib.util.module_from_spec(importlib.util.spec_from_loader("geeglaptop", loader))
        loader.exec_module(m)
        d = Path(tempfile.mkdtemp())
        with mock.patch.object(m, "ROOT", d), mock.patch.object(m, "CONF", d / "laptop.json"), \
                mock.patch.dict(os.environ, {"GEEG_SWARM_HOST": "192.168.1.7"}), \
                mock.patch.object(m, "host_here", lambda ip: True):
            c1 = m.config()
            c2 = m.config()
        self.assertEqual(c1, c2)
        self.assertGreaterEqual(len(c1["swarm_token"]), 24)
        self.assertNotEqual(c1["swarm_token"], c1["phone_token"])
        self.assertEqual(c1["host"], "192.168.1.7")
        # on another network (e.g. the N30's hotspot) the run uses today's address; the file keeps the home one
        with mock.patch.object(m, "ROOT", d), mock.patch.object(m, "CONF", d / "laptop.json"), \
                mock.patch.object(m, "host_here", lambda ip: ip == "192.168.21.229"), \
                mock.patch.object(m, "lan_ip", lambda: "192.168.21.229"):
            self.assertEqual(m.config()["host"], "192.168.21.229")
        self.assertEqual(json.loads((d / "laptop.json").read_text())["host"], "192.168.1.7")
        with mock.patch.object(m, "ROOT", d), mock.patch.object(m, "CONF", d / "laptop.json"), \
                mock.patch.object(m, "host_here", lambda ip: False):
            self.assertEqual(m.config()["host"], "127.0.0.1")

    def test_supervisor_restarts_a_crashed_service_and_stops_on_clean_exit(self):
        import importlib.util
        from importlib.machinery import SourceFileLoader
        loader = SourceFileLoader("geeglaptop3", str(Path(__file__).parent / "GeegLaptop.pyw"))
        m = importlib.util.module_from_spec(importlib.util.spec_from_loader("geeglaptop3", loader))
        loader.exec_module(m)
        d = Path(tempfile.mkdtemp())
        codes, naps = [1, 1, 0], []
        with mock.patch.object(m, "LOG", d / "log" / "service.log"), mock.patch.object(m, "PIDFILE", d / "pid"):
            self.assertEqual(m.supervise({}, spawn=lambda: codes.pop(0), sleep=naps.append), 0)
            self.assertEqual(len(naps), 2)
            self.assertIn("restarting", (d / "log" / "service.log").read_text())
            self.assertFalse((d / "pid").exists())
            self.assertEqual(m.supervise({}, spawn=lambda: 3, sleep=naps.append, max_restarts=1), 3)
        seen = []
        self.assertFalse(m.start_laptop_model(d / "none.pyw", popen=lambda *a, **k: seen.append(a)))
        (d / "l1.pyw").write_text("")
        self.assertTrue(m.start_laptop_model(d / "l1.pyw", popen=lambda *a, **k: seen.append(a)))
        self.assertEqual(len(seen), 1)

    def test_hide_child_consoles_adds_no_window_flag(self):
        import importlib.util
        import subprocess
        from importlib.machinery import SourceFileLoader
        loader = SourceFileLoader("geeglaptop2", str(Path(__file__).parent / "GeegLaptop.pyw"))
        m = importlib.util.module_from_spec(importlib.util.spec_from_loader("geeglaptop2", loader))
        loader.exec_module(m)
        seen = {}
        orig = subprocess.Popen.__init__
        try:
            subprocess.Popen.__init__ = lambda self, *a, **kw: seen.update(kw)
            with mock.patch.object(m.os, "name", "nt"):
                m.hide_child_consoles()
            subprocess.Popen(["x"], creationflags=0x10)
            self.assertEqual(seen["creationflags"], 0x10 | 0x08000000)
        finally:
            subprocess.Popen.__init__ = orig
            if hasattr(subprocess.Popen, "_geeg_hidden"):
                del subprocess.Popen._geeg_hidden


if __name__ == "__main__":
    unittest.main()
