"""The split and the always-on test loop as the laptop app serves them (laptop_app.py: /loop..., /split...).
All offline: a temp GEEG_SPLIT_ROOT, splitarms' scripted dry adapters for every model, no network."""
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import laptop_app as a
from split import adapters as split_ads
from split import autoloop as al
from split import devtasks, intake
from split.splitarms import dry_adapters
from test_laptop_app import PHONE, TOKEN, fresh

TEXT = ("Plan a made-up picnic for four friends: list the food, work out the total cost at 3 dollars each, "
        "and write a short invite.")


class SplitAppTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.root = self.dir / "split"
        env = {"GEEG_SPLIT_ROOT": str(self.root), "GEEG_DISCORD_OUTBOX": str(self.dir / "outbox"),
               "GEEG_ROOT": str(self.dir / "geeg"), "GEEG_SPLITLOOP_PORT": "0", "GEEG_ROLES": str(self.dir / "roles.json")}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)
        self.ads_calls = []

        def ads(profile):
            self.ads_calls.append(profile)
            return dry_adapters()
        p2 = mock.patch.object(a, "split_adapters", ads)
        p2.start()
        self.addCleanup(p2.stop)
        a.SPLIT_RESULTS.clear()
        self.s, self.l = fresh()
        self.jobs = a.Jobs(self.s, self.l)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), a.make_app_handler(self.s, self.l, self.jobs, TOKEN, PHONE))
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def call(self, path, body=None, tok=TOKEN):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body is not None else None,
                                     method="POST" if body is not None else "GET")
        if tok:
            req.add_header("Authorization", "Bearer " + tok)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def wait_job(self, job, timeout=60):
        end = time.time() + timeout
        while time.time() < end:
            code, v = self.call(f"/split/{job}")
            self.assertEqual(code, 200)
            if v["state"] != "running":
                return v
            time.sleep(0.1)
        self.fail(f"split job {job} still running")

    # ----- auth -----
    def test_every_route_needs_the_full_token(self):
        gets = ["/loop", "/loop/reports", "/loop/yes", "/split/j-20261216-120000-abcd"]
        posts = ["/loop/play", "/loop/stop", "/loop/pause", "/loop/yes", "/split"]
        for p in gets:
            for tok in (None, PHONE, "x" * 32):
                self.assertEqual(self.call(p, tok=tok)[0], 401, (p, tok))
        for p in posts:
            for tok in (None, PHONE):
                self.assertEqual(self.call(p, {"text": TEXT}, tok=tok)[0], 401, (p, tok))
        self.assertFalse((self.root / "control.json").exists())         # nothing changed
        self.assertFalse((self.root / "jobs").exists())

    # ----- the loop's switch -----
    def test_loop_state_play_stop_pause(self):
        code, s = self.call("/loop")
        self.assertEqual(code, 200)
        self.assertEqual((s["state"], s["queue"]), ("stopped", 0))
        code, s = self.call("/loop/play", {})
        self.assertEqual((code, s["state"], s["by"]), (200, "playing", "app"))
        self.assertEqual(al.Control(self.root).state()["state"], "playing")       # what the loop reads
        code, s = self.call("/loop/pause", {"reason": "phones charging"})
        self.assertEqual((code, s["state"], s["reason"]), (200, "paused", "phones charging"))
        code, s = self.call("/loop/pause", {})
        self.assertEqual(s["reason"], "paused from the app")
        code, s = self.call("/loop/stop", {})
        self.assertEqual((code, s["state"]), (200, "stopped"))
        self.assertTrue((self.root / "loop.stop").exists())                        # a batch in flight stops too
        code, s = self.call("/loop/play", {})
        self.assertEqual(s["state"], "playing")
        self.assertFalse((self.root / "loop.stop").exists())
        self.assertEqual(self.call("/loop")[1]["state"], "playing")
        self.assertEqual(self.call("/loop/nope", {})[0], 404)
        self.assertEqual(self.call("/loop/nope")[0], 404)

    def test_loop_state_shows_spent_and_queue(self):
        al.Control(self.root).update(spent_usd=1.25, last_report="x.md")
        al.CfgYes(self.root).add("model_swap", "put the 4B on P7", "it won two batches")
        s = self.call("/loop")[1]
        self.assertEqual((s["spent_usd"], s["queue"], s["last_report"]), (1.25, 1, "x.md"))

    # ----- reports -----
    def test_reports_last_ten_and_latest_text(self):
        code, r = self.call("/loop/reports")
        self.assertEqual((code, r), (200, {"reports": [], "latest": None, "text": ""}))
        rd = self.root / "reports"
        rd.mkdir(parents=True)
        for i in range(12):
            p = rd / f"report-b{i:02d}.md"
            p.write_text(f"# batch {i}\n", encoding="utf-8")
            os.utime(p, (1_000_000 + i, 1_000_000 + i))
        (rd / "notes.txt").write_text("not a report")
        code, r = self.call("/loop/reports")
        self.assertEqual(code, 200)
        self.assertEqual(r["reports"], [f"report-b{i:02d}.md" for i in range(11, 1, -1)])
        self.assertEqual((r["latest"], r["text"]), ("report-b11.md", "# batch 11\n"))
        code, r = self.call("/loop/reports?name=report-b03.md")
        self.assertEqual((code, r["latest"], r["text"]), (200, "report-b03.md", "# batch 3\n"))
        self.assertEqual(self.call("/loop/reports?name=report-zz.md")[0], 404)
        self.assertEqual(self.call("/loop/reports?name=..%2Fcontrol.json")[0], 404)     # only files in reports/

    # ----- cfg-yes -----
    def test_yes_queue_and_answer_goes_to_the_inbox(self):
        self.assertEqual(self.call("/loop/yes"), (200, {"items": []}))
        q = al.CfgYes(self.root)
        y1 = q.add("model_swap", "put the 4B on P7", "it won two batches")
        y2 = q.add("bank_add", "add 2 trial cases", "they ran as trial cases")
        code, r = self.call("/loop/yes")
        self.assertEqual(code, 200)
        self.assertEqual([i["id"] for i in r["items"]], [y1, y2])
        self.assertEqual(r["items"][0]["what"], "put the 4B on P7")
        code, r = self.call("/loop/yes", {"id": y1, "answer": "yes"})
        self.assertEqual((code, r["id"], r["answer"]), (202, y1, "yes"))
        files = list((self.root / "inbox").glob("*.json"))
        self.assertEqual([f.name for f in files], [r["queued"]])
        self.assertEqual(json.loads(files[0].read_text()), {"cmd": "yes", "id": y1, "by": "app"})
        self.assertEqual(self.call("/loop/yes", {"id": y2, "answer": "No"})[0], 202)
        self.assertEqual(self.call("/loop/yes", {"id": y2, "answer": "maybe"})[0], 400)
        self.assertEqual(self.call("/loop/yes", {"id": "y9999", "answer": "yes"})[0], 404)
        self.assertEqual(len(list((self.root / "inbox").glob("*.json"))), 2)
        # the app only writes the command; the loop applies it on its next turn
        self.assertEqual(len(self.call("/loop/yes")[1]["items"]), 2)
        lp = al.AutoLoop(self.root, dry=True, outbox=self.dir / "outbox", bank=[], failures=self.dir / "f.jsonl")
        self.assertEqual(lp.read_inbox(), 2)
        items = al.CfgYes(self.root).items()
        self.assertEqual((items[y1]["status"], items[y2]["status"], items[y1]["by"]), ("yes", "no", "app"))
        self.assertEqual(self.call("/loop/yes")[1]["items"], [])

    # ----- /split -----
    def test_split_text_runs_in_the_background_and_reports(self):
        code, r = self.call("/split", {"text": TEXT + " Send it to sam@example.com."})
        self.assertEqual(code, 202, r)
        job = r["job"]
        self.assertRegex(job, a.SPLIT_JOB_ID.pattern)
        self.assertEqual(self.ads_calls, [a.SPLIT_PROFILE])
        v = self.wait_job(job)
        self.assertEqual(v["state"], "done", v)
        self.assertEqual(v["job"], job)
        rep = v["report"]
        self.assertEqual((rep["job"], rep["arm"], rep["route"]), (job, "D", "SPLIT"))
        self.assertTrue(rep["simulated"])
        self.assertTrue(rep["answer"].strip())
        d = self.root / "jobs" / job
        self.assertTrue((d / "app.json").exists() and (d / "job.jsonl").exists())
        on_disk = "".join(p.read_text(encoding="utf-8", errors="replace") for p in d.rglob("*") if p.is_file())
        self.assertNotIn("sam@example.com", on_disk)                    # personal words never reach the job folder
        # after a restart of the app (nothing in memory) the job folder still answers
        a.SPLIT_RESULTS.clear()
        v2 = self.call(f"/split/{job}")[1]
        self.assertEqual((v2["state"], v2["report"]["job"]), ("done", job))
        self.assertGreater(v2["events"], 0)

    def test_split_takes_a_task_card(self):
        card = intake.make_card(TEXT, id="n30-1", test_arm="D")
        code, r = self.call("/split", card)
        self.assertEqual(code, 202, r)
        v = self.wait_job(r["job"])
        self.assertEqual((v["state"], v["route"]), ("done", "SPLIT"))
        code, r = self.call("/split", {**card, "arm": "B"})
        self.assertEqual(code, 202)
        v = self.wait_job(r["job"])
        self.assertEqual((v["state"], v["report"]["arm"]), ("done", "B"))

    def test_split_card_screened_whole(self):
        card = intake.make_card(TEXT, id="n30-2", test_arm="D")
        card["constraints"] = list(card.get("constraints") or []) + ["Send the result to sam@example.com"]
        code, r = self.call("/split", card)
        self.assertEqual(code, 422, r)                                  # a personal constraint never reaches Groq

    def test_split_bad_requests(self):
        self.assertEqual(self.call("/split", {})[0], 400)
        self.assertEqual(self.call("/split", {"text": "   "})[0], 400)
        self.assertEqual(self.call("/split", {"text": TEXT, "arm": "Z"})[0], 400)
        code, r = self.call("/split", {"card": "task.v1", "goal": "x", "level": 9, "route": "SPLIT"})
        self.assertEqual(code, 400)
        self.assertIn("bad card", r["error"])
        self.assertEqual(self.call("/split/j-20261216-120000-abcd")[0], 404)       # no such job
        self.assertEqual(self.call("/split/..")[0], 404)
        self.assertEqual(self.call("/split/x%2F..%2Fcontrol.json")[0], 404)
        self.assertEqual(self.call("/split/a/b")[0], 404)
        self.assertEqual(self.ads_calls, [])
        self.assertFalse((self.root / "jobs").exists())

    def test_split_refuses_personal_text(self):
        with mock.patch.object(devtasks, "screen", lambda x, names=(): "a personal note"):
            code, r = self.call("/split", {"text": TEXT})
        self.assertEqual(code, 422)
        self.assertIn("stays on the laptop", r["error"])
        self.assertEqual(self.ads_calls, [])

    def test_split_never_names_the_laptop_models_own_server(self):
        ads = dry_adapters()
        ads["L9"] = type("Bad", (), {"id": "L9", "url": "http://127.0.0.1:8091/v1"})()
        with mock.patch.object(a, "split_adapters", lambda profile: ads):
            code, r = self.call("/split", {"text": TEXT})
        self.assertEqual(code, 503)
        self.assertIn("laptop model", r["error"])
        self.assertFalse((self.root / "jobs").exists())
        chain = type("C", (), {"id": "V1", "url": None,
                               "members": [type("M", (), {"url": "http://localhost:8091"})()]})()
        with self.assertRaises(ValueError):
            a.split_no_laptop_model({"V1": chain})
        a.split_no_laptop_model(dry_adapters())                            # the gate adapter (:8770) is fine
        a.split_no_laptop_model({"L1": split_ads.LaptopGate("L1", "http://127.0.0.1:8770")})
        with self.assertRaises(ValueError):
            split_ads.LaptopGate("L1", "http://127.0.0.1:8091")

    def test_split_job_failure_is_reported_not_raised(self):
        from split import splitrun
        from split.fakeclaude import BudgetExhausted

        def out_of_credit(*args, **kw):
            raise BudgetExhausted("credit")
        with mock.patch.object(splitrun, "run_task", out_of_credit):
            code, r = self.call("/split", {"text": TEXT})
            self.assertEqual(code, 202)
            v = self.wait_job(r["job"])
        self.assertEqual(v["state"], "failed")
        self.assertIn("BudgetExhausted", v["error"])
        self.assertNotIn("report", v)
        self.assertEqual(self.call("/health")[0], 200)                    # the app keeps serving

    def test_unavailable_adapters_start_nothing(self):
        def boom(profile):
            raise FileNotFoundError("keys.json")
        with mock.patch.object(a, "split_adapters", boom):
            code, r = self.call("/split", {"text": TEXT})
        self.assertEqual(code, 503)
        self.assertFalse((self.root / "jobs").exists())

    def test_windows_root_here_is_refused_not_created(self):
        cwd = os.getcwd()
        os.chdir(self.dir)
        try:
            with mock.patch.dict(os.environ, {"GEEG_SPLIT_ROOT": ""}):
                if os.name == "nt":
                    self.skipTest("a Windows path is the real root on Windows")
                for p, b in (("/loop", None), ("/loop/play", {}), ("/loop/yes", None), ("/loop/reports", None),
                             ("/split", {"text": TEXT}), ("/split/j-20261216-120000-abcd", None)):
                    self.assertEqual(self.call(p, b)[0], 503, p)
            self.assertEqual([x.name for x in self.dir.iterdir() if x.name.startswith("C:")], [])
        finally:
            os.chdir(cwd)

    # ----- the Desktop page -----
    def test_desktop_page_has_the_test_loop_panel(self):
        with urllib.request.urlopen(self.base + "/", timeout=5) as r:
            html = r.read()
        self.assertIn(b"Geeg Desktop", html)
        self.assertEqual(html.count(b'id="tloop"'), 1)
        for b in (b'id="tlplay"', b'id="tlstop"', b'id="tlspent"', b'id="tlrep"', b'id="tlyes"', b"/loop/yes"):
            self.assertIn(b, html)
        self.assertLess(html.index(b'id="tloop"'), html.rindex(b"</body>"))
        self.assertEqual(a.with_loop_panel(html), html)                       # added once
        self.assertEqual(a.with_loop_panel(b"<h1>Geeg</h1>"), b"<h1>Geeg</h1>")


if __name__ == "__main__":
    unittest.main()
