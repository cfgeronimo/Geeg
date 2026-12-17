"""Design step 2: the worker agent and its deploy, cleaned up (docs/SWARM_WORKER_DESIGN.md section 8).
No device, no network: a fake adb and a fake model server."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "worker-agent"))
sys.path.insert(0, str(HERE))
import agent  # noqa: E402
import deploy  # noqa: E402

AGENT_SRC = (HERE / "worker-agent" / "agent.py").read_text(encoding="utf-8")


class FakeModel(BaseHTTPRequestHandler):
    """Answers every chat call with a fixed code block; records the requests."""
    seen: list = []
    reply = "```python\ndef f(x):\n    return x + 1\nassert f(1) == 2\n```"

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        FakeModel.seen.append(body)
        out = json.dumps({"choices": [{"message": {"content": FakeModel.reply}}], "timings": {}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


class AgentStep2(unittest.TestCase):
    def setUp(self):
        import importlib
        importlib.reload(agent)   # other test files patch agent's functions in place; start from the real code
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = Path(self.tmp.name)
        self.saved = (agent.WORK, agent.DB, agent.WM_PATH, dict(agent.CONF), agent.llm_post)
        agent.WORK, agent.DB, agent.WM_PATH = t / "work", t / "log.db", t / "wm.db"
        (t / "work").mkdir()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        agent.CONF.clear()
        agent.CONF.update({"llm": f"http://127.0.0.1:{self.srv.server_address[1]}", "token": "t"})
        FakeModel.seen = []
        self.calls = []
        self.real_run = subprocess.run

        def spy(argv, *a, **kw):
            self.calls.append(list(argv))
            return self.real_run(argv, *a, **kw)
        agent.subprocess.run = spy

    def tearDown(self):
        agent.subprocess.run = self.real_run
        self.srv.shutdown()
        self.srv.server_close()
        agent.WORK, agent.DB, agent.WM_PATH, conf, agent.llm_post = self.saved
        agent.CONF.clear()
        agent.CONF.update(conf)

    def job(self, **kw):
        return dict({"task": 5, "type": "shell", "template": "direct", "prompt": "id"}, **kw)

    @unittest.skipUnless(os.name == "posix", "the worker agent runs on the phones (Termux); its shell task runs a "
                                             "POSIX command, and on Windows that name can resolve to a laptop tool")
    def test_a_root_task_runs_nothing_as_root(self):
        out = agent.work(self.job(root=True, switches={"worker_shell_task": True}))
        self.assertTrue(self.calls)
        for argv in self.calls:
            self.assertNotIn("su", argv)
        self.assertNotIn("su -c", AGENT_SRC)
        self.assertNotIn('"su"', AGENT_SRC)
        self.assertTrue(out["ok"])

    def test_shell_task_is_refused_when_the_switch_is_off(self):
        for job in (self.job(), self.job(switches={"worker_shell_task": False}), self.job(root=True)):
            out = agent.work(job)
            self.assertEqual(out.get("status"), "refused")
            self.assertEqual(self.calls, [])

    def test_no_web_code_in_the_agent(self):
        for word in ("ddgs", "trafilatura", "duckduckgo", "wikipedia", "fetch_url", "def fetch", "def web_search",
                     "def read_page"):
            self.assertNotIn(word, AGENT_SRC.lower() if word.islower() else AGENT_SRC, word)
        with self.assertRaises(PermissionError):
            agent._open(agent.urllib.request.Request("https://example.com/"), timeout=1)
        with self.assertRaises(PermissionError):
            agent._open(agent.urllib.request.Request("http://192.168.1.7:8770/"), timeout=1)

    def test_research_and_multistep_jobs_are_refused(self):
        for typ in ("research", "multistep"):
            out = agent.work(self.job(type=typ, template="search-read-cite", prompt="when was x made"))
            self.assertEqual(out.get("status"), "refused", typ)
            self.assertFalse(out["ok"])
        self.assertEqual(FakeModel.seen, [])          # not even a query was written by the model

    def test_no_self_written_memory_under_worker_profile_or_memory_off(self):
        # (worker_profile's own path, code_job, is covered in test_workerprof.py: no memory there either)
        for extra in ({"extra": {"memory_off": True}}, {"memory_off": True}):
            out = agent.work(self.job(type="coding", template="write-run", prompt="add one", **extra))
            self.assertTrue(out["verified"])
            self.assertEqual(out["memory"], [])
            self.assertFalse(agent.WM_PATH.exists())
        out = agent.work(self.job(type="coding", template="write-run", prompt="add one"))
        self.assertTrue(out["memory"])                # unchanged when both are off

    def test_the_repair_prompt_changes_code_only(self):
        FakeModel.reply = "```python\ndef f(x):\n    return x\nassert f(1) == 2\n```"
        try:
            agent.work(self.job(type="coding", template="write-test-fix", prompt="add one"))
        finally:
            FakeModel.reply = "```python\ndef f(x):\n    return x + 1\nassert f(1) == 2\n```"
        fix = [m["content"] for b in FakeModel.seen for m in b["messages"] if m["role"] == "user" and "failed" in m["content"]]
        self.assertTrue(fix)
        self.assertIn("Fix the code only", fix[0])
        self.assertNotIn("or the test", fix[0])

    def test_the_packet_is_not_in_the_job_folder(self):
        seen = []
        orig = agent.shell_task
        agent.shell_task = lambda run, task, cwd: seen.extend(p.name for p in cwd.iterdir()) or {"ok": True, "verified": True, "result": ""}
        try:
            agent.work(self.job(extra={"files": [{"name": "in.txt", "text": "x"}]}))
        finally:
            agent.shell_task = orig
        self.assertEqual(seen, ["in.txt"])


class FakeAdb:
    def __init__(self):
        self.cmds, self.reverse = [], set()

    def adb(self, s, *args, check=True, **kw):
        self.cmds.append(("adb", s) + args)
        if args[:2] == ("reverse", "--remove-all"):
            self.reverse = set()
        elif args[:1] == ("reverse",) and args[1] != "--list":
            self.reverse.add(args[1])
        elif args[:2] == ("reverse", "--list"):
            return "".join(f"UsbFfs {p} {p}\n" for p in sorted(self.reverse))
        return ""

    def su(self, s, cmd, **kw):
        self.cmds.append(("su", s, cmd))
        return "10123" if cmd.startswith("stat") else ""


class DeployStep2(unittest.TestCase):
    def setUp(self):
        self.fake = FakeAdb()
        self.saved = (deploy.p.adb, deploy.p.su, deploy.p.load_workers)
        deploy.p.adb, deploy.p.su = self.fake.adb, self.fake.su
        deploy.p.load_workers = lambda: {"P5": {"serial": "ZD222MQC7Z"}, "P2": {"serial": "4aa30875"}}

    def tearDown(self):
        deploy.p.adb, deploy.p.su, deploy.p.load_workers = self.saved

    def test_reverse_is_exactly_8771_and_8772_without_the_env_variable(self):
        import os
        os.environ.pop("GEEG_SWARM_PORT", None)
        out = deploy.reverse_ports("ZD222MQC7Z")
        self.assertEqual(out["reverse"], ["tcp:8771", "tcp:8772"])
        sets = [c[3] for c in self.fake.cmds if c[2] == "reverse" and c[3].startswith("tcp:")]
        self.assertEqual(sorted(sets), ["tcp:8771", "tcp:8772"])
        flat = " ".join(" ".join(c[1:]) for c in self.fake.cmds)
        for bad in ("8770", "8091"):
            self.assertNotIn(bad, flat)
        self.assertEqual(deploy.COORD_PORT, 8771)

    def test_a_leftover_reverse_stops_the_deploy(self):
        orig = self.fake.adb

        def sticky(s, *args, **kw):
            r = orig(s, *args, **kw)
            if args[:2] == ("reverse", "--list"):
                return r + "UsbFfs tcp:8770 tcp:8770\n"
            return r
        deploy.p.adb = sticky
        with self.assertRaises(RuntimeError):
            deploy.reverse_ports("ZD222MQC7Z")

    def test_no_magisk_grant_is_ever_written(self):
        out = deploy.no_root("ZD222MQC7Z", "10123")
        self.assertEqual(out, {"root": "none"})
        text = " ".join(str(c) for c in self.fake.cmds) + (HERE / "worker-agent" / "deploy.py").read_text(encoding="utf-8")
        self.assertNotIn("REPLACE INTO policies", text)
        self.assertNotIn("INSERT INTO policies", text)
        self.fake.su = lambda s, cmd, **kw: "10123" if "SELECT" in cmd else ""
        deploy.p.su = self.fake.su
        with self.assertRaises(RuntimeError):
            deploy.no_root("ZD222MQC7Z", "10123")

    def test_the_n30_and_unknown_serials_are_refused(self):
        for s in ("de55e241", "nope123"):
            with self.assertRaises(PermissionError):
                deploy.worker_serial(s)
            with self.assertRaises(PermissionError):
                deploy.reverse_ports(s)
        self.assertEqual(self.fake.cmds, [])
        self.assertEqual(deploy.worker_serial("4aa30875"), "4aa30875")

    def test_setup_installs_no_web_or_agent_packages(self):
        sh = (HERE / "worker-agent" / "setup-termux.sh").read_text(encoding="utf-8")
        for pkg in ("ddgs", "trafilatura", "smolagents", "aider-chat"):
            self.assertNotIn(f"pip install --no-cache-dir \"$p\"", sh)
            self.assertIn(pkg, sh.split("pip remove")[1])


if __name__ == "__main__":
    unittest.main()
