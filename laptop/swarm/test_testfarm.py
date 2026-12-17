"""Test farm runner: sharding, phone choice, reruns, the report and the install gate (fake phones, made-up data)."""
import json
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

import testfarm as tf

OK_INSTR = "INSTRUMENTATION_STATUS: ...\n\nTime: 1.2\n\nOK (4 tests)\n\nINSTRUMENTATION_CODE: -1\n"
BAD_INSTR = ("There was 1 failure:\n1) seededFailure(app.geeg.farm.FarmSmokeTest)\njava.lang.AssertionError\n\n"
             "FAILURES!!!\nTests run: 4,  Failures: 1\n")


def py_lines(files, bad=(), done=True):
    return "\n".join([json.dumps({"file": f, "ok": f not in bad, "ran": 3, "seconds": 0.1,
                                  "why": "AssertionError" if f in bad else ""}) for f in files]
                     + ([json.dumps({"done": True, "files": len(files), "failed": len(bad)})] if done else []))


class FakePhones:
    def __init__(self, phones, drop=(), instr=OK_INSTR, bad=()):
        self.phones, self.drop, self.instr, self.bad = phones, set(drop), instr, set(bad)
        self.calls = []

    def list(self):
        return [dict(p) for p in self.phones]

    def sdk(self, ph):
        return ph.get("sdk", 29)

    def alive(self, ph):
        return "dropped" if ph["id"] in self.drop else None

    def run_python(self, ph, tarball, files, run, timeout):
        self.calls.append(("python", ph["id"], tuple(files)))
        return "" if ph["id"] in self.drop else py_lines(files, self.bad)

    TESTS = [f"app.geeg.farm.FarmSmokeTest#t{i}" for i in range(12)] + ["app.geeg.farm.FarmSmokeTest#seededFailure",
                                                                       "app.geeg.farm.FarmReplayTest#chat_01"]
    skip = {"app.geeg.farm.FarmReplayTest#chat_01"}   # a model-less chat case: skipped (-4)

    def install(self, ph, apk, test_apk):
        self.calls.append(("install", ph["id"], time.time()))

    def uninstall(self, ph):
        self.calls.append(("uninstall", ph["id"]))

    def list_tests(self, ph):
        return list(self.TESTS)

    def run_android(self, ph, tests, token, timeout):
        self.calls.append(("android", ph["id"], tuple(tests)))
        if ph["id"] in self.drop:
            return ""
        return raw(tests, fail={"app.geeg.farm.FarmSmokeTest#seededFailure"} if self.instr == BAD_INSTR else set(),
                   skip=self.skip)


def raw(tests, fail=(), skip=()):
    out = []
    for t in tests:
        c, m = t.split("#")
        head = f"INSTRUMENTATION_STATUS: class={c}\nINSTRUMENTATION_STATUS: test={m}\n"
        code = -2 if t in fail else -4 if t in skip else 0
        stack = "INSTRUMENTATION_STATUS: stack=java.lang.AssertionError: made-up\n\tat a.B.x(B.kt:9)\n" if code == -2 else ""
        out.append(head + "INSTRUMENTATION_STATUS_CODE: 1\n" + head + stack + f"INSTRUMENTATION_STATUS_CODE: {code}\n")
    return "".join(out) + "INSTRUMENTATION_RESULT: stream=\nINSTRUMENTATION_CODE: -1\n"


def mkapk(path, files):
    import zipfile
    with zipfile.ZipFile(path, "w") as z:
        for k, v in files.items():
            z.writestr(k, v)


def phone(i, **kw):
    d = {"id": f"P{i}", "serial": f"s{i}", "state": "device", "busy": False, "batt_level": 80, "cpu_c": 40,
         "batt_c": 30}
    d.update(kw)
    return d


class FarmTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.farm = Path(self.tmp.name) / "farm"
        self.tree = Path(self.tmp.name) / "tree"
        (self.tree / "laptop").mkdir(parents=True)
        self.apk = Path(self.tmp.name) / "app.apk"
        self.tapk = Path(self.tmp.name) / "test.apk"
        mkapk(self.apk, {"assets/farm/cases.jsonl": '{"id": "t1", "say": "what is the test garage code?"}\n'})
        mkapk(self.tapk, {"classes.dex": "made-up tests"})
        self.files = [f"test_{c}.py" for c in "abcdefghij"]
        self.laptop_runs = []

    def tearDown(self):
        self.tmp.cleanup()

    def laptop(self, tree, files, timeout):
        self.laptop_runs.append(tuple(files))
        return py_lines(files)

    def go(self, fake, **kw):
        return tf.run("c0ffee" * 6 + "abcd", self.tree, fake, str(self.apk), str(self.tapk), shard_timeout=60, pause=0, python=True,
                      laptop_rerun=self.laptop, python_files=self.files, farm=self.farm, **kw)

    def test_split_even_and_complete(self):
        parts = tf.split(self.files, 4)
        self.assertEqual(sorted(sum(parts, [])), sorted(self.files))
        self.assertLessEqual(max(map(len, parts)) - min(map(len, parts)), 1)
        self.assertEqual(tf.split(["a"], 8), [["a"]])

    def test_n30_busy_hot_low_and_dropped_phones_are_not_taken(self):
        self.assertEqual(tf.eligible(phone(1, serial="de55e241")), "live N30")
        self.assertEqual(tf.eligible(phone(2, busy=True)), "busy")
        self.assertEqual(tf.eligible(phone(3, cpu_c=86)), "hot")
        self.assertEqual(tf.eligible(phone(4, batt_level=20)), "low_battery")
        self.assertEqual(tf.eligible(phone(5, state="offline")), "dropped")
        self.assertIsNone(tf.eligible(phone(6)))

    def test_heat_follows_the_85_45_rule_with_70_40_resume(self):
        tf._HOT.clear()
        self.assertIsNone(tf.eligible(phone(7, cpu_c=75, batt_c=41)))   # warm, charging: still taken
        self.assertEqual(tf.eligible(phone(7, batt_c=45)), "hot")
        self.assertEqual(tf.eligible(phone(7, cpu_c=60, batt_c=42)), "hot")  # held until cool
        self.assertIsNone(tf.eligible(phone(7, cpu_c=60, batt_c=39)))
        self.assertIsNone(tf.eligible(phone(7, cpu_c=75, batt_c=41)))
        tf._HOT.clear()

    def test_green_run_shards_side_by_side_and_writes_the_report(self):
        fake = FakePhones([phone(i) for i in range(1, 9)] + [phone(9, serial="de55e241")])
        rep = self.go(fake)
        self.assertTrue(rep["green"])
        kinds = [s["kind"] for s in rep["shards"]]
        self.assertEqual(kinds.count("android"), 8)
        self.assertNotIn("P9", [c[1] for c in fake.calls])               # never the N30
        ran = sorted(f for c in fake.calls if c[0] == "python" for f in c[2])
        self.assertEqual(ran, sorted(self.files))                         # every file once
        ran = [t for c in fake.calls if c[0] == "android" for t in c[2]]
        self.assertEqual(sorted(ran), sorted(FakePhones.TESTS))           # every test once, split by class list
        inst = [c for c in fake.calls if c[0] == "install"]
        self.assertEqual(len(inst), 8)
        self.assertEqual(len([c for c in fake.calls if c[0] == "uninstall"]), 8)
        self.assertIn("app.geeg.farm.FarmReplayTest#chat_01", sum((s["skipped"] for s in rep["shards"]), []))
        saved = json.loads((self.farm / "latest.json").read_text())
        self.assertEqual(saved["commit"], rep["commit"])
        self.assertEqual(saved["apk_sha256"]["app"], tf.sha256(self.apk))
        self.assertEqual(json.loads((self.farm / "hold.json").read_text())["ids"], [])  # phones released
        self.assertEqual(tf.gate(rep["commit"], str(self.apk), str(self.tapk), farm=self.farm)[0], True)

    def test_unplugged_phone_shard_moves_to_the_laptop(self):
        fake = FakePhones([phone(i) for i in range(1, 4)], drop={"P2"})
        rep = self.go(fake)
        moved = [s for s in rep["shards"] if s["kind"] == "python" and s["rerun_on_laptop"]]
        self.assertEqual(len(moved), 1)
        self.assertEqual(moved[0]["reason"], "dropped")
        self.assertTrue(moved[0]["green"])
        self.assertEqual(len(self.laptop_runs), 1)
        a = [s for s in rep["shards"] if s["kind"] == "android" and s["reason"] == "dropped"]
        self.assertEqual(len(a), 1)
        self.assertNotEqual(a[0]["device"], "P2")                         # android shard went to another phone
        self.assertTrue(rep["green"])

    def test_seeded_failing_test_blocks_the_install(self):
        fake = FakePhones([phone(i) for i in range(1, 4)], instr=BAD_INSTR)
        rep = self.go(fake)
        self.assertFalse(rep["green"])
        self.assertTrue(any(f.startswith("app.geeg.farm.FarmSmokeTest#seededFailure: java.lang.AssertionError")
                            for s in rep["shards"] for f in s["failed"]))
        ok, why = tf.gate(rep["commit"], str(self.apk), str(self.tapk), farm=self.farm)
        self.assertFalse(ok)
        old, tf.FARM = tf.FARM, self.farm
        try:
            import inspect
            tf.gate.__defaults__ = (None, None, self.farm)
            self.assertEqual(tf.main(["gate", rep["commit"]]), 1)          # the exit code an install script checks
        finally:
            tf.FARM = old
            tf.gate.__defaults__ = (None, None, old)
        fake = FakePhones([phone(i) for i in range(1, 4)], bad={"test_c.py"})
        self.assertFalse(self.go(fake)["green"])

    def test_apk_with_a_seed_file_or_personal_text_is_never_installed(self):
        for files in ({"assets/mind-seed.tsv": "fact\tmade-up"},
                      {"assets/starter.json": '{"note": "cfg likes answers short"}'}):
            mkapk(self.apk, files)
            fake = FakePhones([phone(1), phone(2)])
            rep = self.go(fake)
            self.assertFalse(rep["green"])
            self.assertTrue(rep["refused"])
            self.assertEqual([c for c in fake.calls if c[0] == "install"], [])       # nothing reached a phone
            self.assertFalse(tf.gate(rep["commit"], farm=self.farm)[0])

    def test_allow_list_is_exact_path_and_hash(self):
        import hashlib
        body = b"# Playbook\nWorking through a task: cfg likes the result first.\n"
        allow = {"assets/mind/playbook.md": hashlib.sha256(body).hexdigest()}
        mkapk(self.apk, {"assets/mind/playbook.md": body})
        got = []
        self.assertEqual(tf.scan_apk(self.apk, got, allow), [])
        self.assertEqual(got, ["assets/mind/playbook.md"])
        mkapk(self.apk, {"assets/mind/playbook.md": body + b"!"})             # one byte more
        self.assertEqual(len(tf.scan_apk(self.apk, [], allow)), 1)
        mkapk(self.apk, {"assets/mind/playbook.md": body, "assets/mind/seed_v1.tsv": "fact\tmade-up"})
        self.assertIn("seed", tf.scan_apk(self.apk, [], allow)[0])
        mkapk(self.apk, {"assets/other/playbook.md": body})                   # same bytes, other path
        self.assertEqual(len(tf.scan_apk(self.apk, [], allow)), 1)
        self.assertEqual(tf.load_allow()["assets/mind/playbook.md"],
                         {"842493342b8ee628639898b13c9ff4e9f1d15095bdb544e46fceaad290df8290",
                          "f2cf0c36eb0b2f7347da50c2cea68ac07233ce37b799c24a9364993ec0c24109"})
        # the second (CRLF) hash: allowed at that path only; no line-ending normalising in the scanner
        crlf = body.replace(b"\n", b"\r\n")
        both = {"assets/mind/playbook.md": {hashlib.sha256(body).hexdigest(), hashlib.sha256(crlf).hexdigest()}}
        mkapk(self.apk, {"assets/mind/playbook.md": crlf})
        self.assertEqual(tf.scan_apk(self.apk, [], both), [])
        self.assertEqual(len(tf.scan_apk(self.apk, [], allow)), 1)          # not normalised: the LF hash alone refuses
        mkapk(self.apk, {"assets/mind/other.md": crlf})
        self.assertEqual(len(tf.scan_apk(self.apk, [], both)), 1)          # same hash, other path
        mkapk(self.apk, {"assets/mind/playbook.md": crlf + b"x"})
        self.assertEqual(len(tf.scan_apk(self.apk, [], both)), 1)

    def test_every_listed_test_is_accounted_for(self):
        fake = FakePhones([phone(i) for i in range(1, 4)])
        fake.skip = {"app.geeg.farm.FarmSmokeTest#t3"}
        rep = self.go(fake)
        self.assertEqual(rep["listed"], len(FakePhones.TESTS))
        self.assertEqual(rep["run"] + rep["skipped"], rep["listed"])
        self.assertFalse(rep["green"])                    # the fake's skip (t3) isn't a known model-less chat case
        self.assertEqual(rep["unexpected_skips"], ["app.geeg.farm.FarmSmokeTest#t3"])
        old = tf.KNOWN_SKIP
        tf.KNOWN_SKIP = __import__("re").compile("#t3$")
        try:
            self.assertTrue(self.go(fake)["green"])
        finally:
            tf.KNOWN_SKIP = old

    def test_installs_go_one_phone_at_a_time(self):
        fake = FakePhones([phone(i) for i in range(1, 4)])
        tf.run("ab" * 20, self.tree, fake, str(self.apk), str(self.tapk), shard_timeout=60, pause=0.2,
               laptop_rerun=self.laptop, python_files=[], farm=self.farm)
        ts = [c[2] for c in fake.calls if c[0] == "install"]
        self.assertTrue(all(b - a >= 0.19 for a, b in zip(ts, ts[1:])))

    def test_gate_needs_android_tests_and_the_app_hash(self):
        r = tf.report("d" * 40, [tf.Shard(0, "python", green=True, tests=3)], 0, {"app": "x", "test": "y"}, None)
        tf.finish(r, self.farm)
        self.assertEqual(tf.gate("d" * 40, farm=self.farm), (False, "no android tests ran"))
        r = tf.report("e" * 40, [tf.Shard(0, "android", green=True, tests=3)], 0, {"app": None, "test": "y"}, None)
        tf.finish(r, self.farm)
        self.assertEqual(tf.gate("e" * 40, farm=self.farm), (False, "report has no app APK hash"))

    def test_pulled_case_results_that_name_the_owner_are_dropped(self):
        out = Path(self.tmp.name) / "res"
        import privacy
        old = privacy.screen
        privacy.screen = lambda t, names=None: "made-up deny name" if "Zebulon Quarry" in t else None
        try:
            tripped = tf.keep_results("P1", ['{"id": "r1", "got": "You are Geeg, on cfg\'s phone"}',
                                             '{"id": "r2", "got": "Zebulon Quarry is at home"}'], out)
        finally:
            privacy.screen = old
        self.assertEqual(tripped, ["r2"])                       # case id only
        text = next(out.glob("*/P1.jsonl")).read_text()
        self.assertIn("r1", text)                               # the handle alone doesn't trip the gate
        self.assertNotIn("Zebulon", text)

    def test_raw_output_counts_skips_and_failures(self):
        out = raw(["a.B#x", "a.B#y", "a.B#z"], fail={"a.B#y"}, skip={"a.B#z"})
        self.assertEqual(tf.parse_raw(out),
                         (False, 2, ["a.B#y: java.lang.AssertionError: made-up | at a.B.x(B.kt:9)"], ["a.B#z"]))
        listing = raw(["a.B#x", "a.C#y"])
        self.assertEqual(tf.listed_tests(listing), ["a.B#x", "a.C#y"])

    def test_heavy_lock_is_reentrant_and_respects_a_waiter(self):
        import heavylock as hl
        old = hl.LOCK, hl.WAIT
        hl.LOCK, hl.WAIT = Path(self.tmp.name) / "heavy.lock", Path(self.tmp.name) / "heavy.wait"
        try:
            with hl.heavy("outer", log=lambda m: None):
                with hl.heavy("inner rerun", wait_s=0.01, log=lambda m: None):
                    self.assertTrue(hl.LOCK.exists())
            self.assertFalse(hl.LOCK.exists())
            hl.WAIT.write_text(json.dumps({"who": "laptop-thread", "what": "x", "at": time.time()}))
            self.assertTrue(hl.others_waiting("swarm-thread"))
            self.assertFalse(hl.others_waiting("laptop-thread"))
        finally:
            hl.LOCK, hl.WAIT = old

    def test_a_long_hold_keeps_its_lock_fresh(self):
        import heavylock as hl
        old = hl.LOCK, hl.WAIT, hl.BEAT_S
        hl.LOCK, hl.WAIT, hl.BEAT_S = Path(self.tmp.name) / "heavy.lock", Path(self.tmp.name) / "heavy.wait", 0.05
        try:
            with hl.heavy("eval run", log=lambda m: None):
                d = json.loads(hl.LOCK.read_text())
                d["at"] -= 46 * 60                      # as if the run had held it for 46 minutes
                hl.LOCK.write_text(json.dumps(d))
                self.assertFalse(hl.held())
                time.sleep(0.3)
                d2 = json.loads(hl.LOCK.read_text())
                self.assertTrue(hl.held())              # refreshed: waiters still see it as held
                self.assertEqual((d2["who"], d2["what"], d2["pid"]), (d["who"], d["what"], d["pid"]))
            self.assertFalse(hl.LOCK.exists())
        finally:
            hl.LOCK, hl.WAIT, hl.BEAT_S = old

    def test_a_dead_holder_frees_the_lock_and_the_hold_at_once(self):
        import os
        import heavylock as hl
        old = hl.LOCK
        hl.LOCK = Path(self.tmp.name) / "heavy.lock"
        try:
            now = time.time()
            me = hl.started(os.getpid())
            hl.LOCK.write_text(json.dumps({"who": "x", "what": "y", "at": now, "pid": os.getpid(), "started": me}))
            self.assertTrue(hl.held())                                           # alive: held
            self.assertFalse(hl.held(proc=lambda pid: None))                     # dead pid: free at once
            self.assertFalse(hl.held(proc=lambda pid: me + 600))                 # pid reused by another program
            self.assertFalse(hl.held(boot=lambda n: now + 60))                   # written before the last boot
            self.assertTrue(hl.mine({"pid": os.getpid(), "started": me}))
            self.assertFalse(hl.mine({"pid": os.getpid(), "started": me - 600}))   # a reused pid is not "ours"
            hl.LOCK.write_text(json.dumps({"who": "x", "what": "y", "at": now}))  # no pid: the 45 minutes rule
            self.assertTrue(hl.held(proc=lambda pid: None))
            d = json.loads(hl.LOCK.read_text())
            d["at"] = now - 46 * 60
            hl.LOCK.write_text(json.dumps(d))
            self.assertFalse(hl.held())
        finally:
            hl.LOCK = old
        tf.hold(["P1"], self.farm)
        self.assertEqual(tf.held(self.farm / "hold.json"), {"P1"})
        d = json.loads((self.farm / "hold.json").read_text())
        d["pid"] = 999999                                                        # a process that is gone
        (self.farm / "hold.json").write_text(json.dumps(d))
        self.assertEqual(tf.held(self.farm / "hold.json"), set())

    def test_our_lock_rule_agrees_with_the_laptop_apps_heavy_py(self):
        import importlib.util
        import os
        import subprocess
        src = Path(r"C:\projects\Geeg-laptop\laptop\swarm\heavy.py")
        if not src.exists():
            self.skipTest("the laptop app's heavy.py is not on this machine")
        spec = importlib.util.spec_from_file_location("laptop_heavy", src)
        lh = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(lh)
        import heavylock as hl
        now = time.time()
        me = hl.started(os.getpid())
        p = Path(self.tmp.name) / "heavy.lock"
        old = hl.LOCK
        hl.LOCK = p
        try:
            for d, proc, boot in (({"pid": os.getpid(), "started": me}, hl.started, hl.boot_time),
                                  ({"pid": 999999}, hl.started, hl.boot_time),
                                  ({"pid": os.getpid(), "started": me - 600}, hl.started, hl.boot_time),
                                  ({}, hl.started, lambda n: now + 60)):
                p.write_text(json.dumps({"who": "x", "what": "y", "at": now, **d}))
                theirs = lh.holder(now=now, p=p, boot=boot, proc=proc) is not None
                self.assertEqual(hl.held(boot=boot, proc=proc), theirs, d)
        finally:
            hl.LOCK = old

    def test_gate_refuses_a_different_apk_and_a_missing_report(self):
        rep = self.go(FakePhones([phone(1)]))
        self.assertTrue(rep["green"])
        self.apk.write_bytes(b"something else")
        self.assertFalse(tf.gate(rep["commit"], str(self.apk), farm=self.farm)[0])
        self.assertFalse(tf.gate("0" * 40, farm=self.farm)[0])

    def test_old_android_phone_gets_no_android_shard(self):
        fake = FakePhones([phone(1, sdk=27), phone(2)])
        rep = self.go(fake)
        self.assertEqual([s["device"] for s in rep["shards"] if s["kind"] == "android"], ["P2"])

    def test_coordinator_gives_held_phones_no_jobs(self):
        import sqlite3
        import threading
        import agent_hub as ah
        db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        db.row_factory = sqlite3.Row
        ws = [{"id": "P1", "token": "t", "model": "m"}]
        hub = ah.AgentHub(db, threading.RLock(), lambda: ws, archive=None, rng=lambda: 0.99)
        hub.submit({"type": "coding", "prompt": "write add(a, b)"})
        old = ah.FARM_HOLD
        ah.FARM_HOLD = self.farm / "hold.json"
        try:
            tf.hold(["P1"], self.farm)
            self.assertEqual(hub.next_for(ws[0]), {})
            tf.hold([], self.farm)
            self.assertTrue(hub.next_for(ws[0]))
        finally:
            ah.FARM_HOLD = old

    def test_held_phones_expire(self):
        tf.hold(["P1", "P2"], self.farm)
        self.assertEqual(tf.held(self.farm / "hold.json"), {"P1", "P2"})
        self.assertEqual(tf.held(self.farm / "hold.json", ttl=-1), set())

    def test_parse_outputs(self):
        self.assertEqual(tf.parse_instrument(OK_INSTR), (True, 4, []))
        self.assertEqual(tf.parse_instrument("INSTRUMENTATION_FAILED: x")[0], False)
        self.assertEqual(tf.parse_python(py_lines(["a.py"])), (True, 3, []))
        self.assertEqual(tf.parse_python("")[2], ["no result"])




class ReplayTest(unittest.TestCase):
    CASES = [
        {"id": "mem-1", "area": "memory", "turns": ["what is the test garage code?"], "target": "laptop",
         "checks": [{"type": "contains", "text": "4421"}, {"type": "max_seconds", "seconds": 30}]},
        {"id": "mem-miss", "area": "memory", "turns": ["what milk does Testy like?"], "target": "laptop",
         "checks": [{"type": "contains", "text": "oat"}]},  # seeded miss: the fake answers without the fact
        {"id": "calc-1", "area": "tools", "turns": ["what is 17 * 23?"], "target": "laptop",
         "checks": [{"type": "tool_call", "name": "calculator"}]},
        {"id": "tone-1", "area": "tone", "turns": ["say hi"], "target": "laptop",
         "checks": [{"type": "judge", "rubric": "friendly"}]},
    ]

    @staticmethod
    def ask(case):
        return {"mem-1": ("The test garage code is 4421.", "direct", None),
                "mem-miss": ("I don't know that.", "direct", None),
                "calc-1": ("391", "direct", "calculator"),
                "tone-1": ("Hi there!", "direct", None)}[case["id"]]

    def test_fixed_checks_and_the_seeded_memory_miss(self):
        import replay_client as rc
        rows = {r["id"]: r for r in rc.run(self.CASES, "http://x", ask=self.ask)}
        self.assertTrue(rows["mem-1"]["pass"])
        miss = rows["mem-miss"]
        self.assertIs(miss["pass"], False)
        self.assertEqual(miss["route"], "direct")             # recorded with its route and time
        self.assertIsInstance(miss["seconds"], float)
        self.assertTrue(rows["calc-1"]["pass"])
        self.assertTrue(rows["tone-1"]["needs_judge"])

    def test_shard_stops_at_first_hard_failure(self):
        import replay_client as rc

        def ask(case):
            if case["id"] == "mem-miss":
                raise ConnectionError("refused")
            return self.ask(case)
        rows = rc.run(self.CASES, "http://x", ask=ask)
        self.assertEqual([r["error"] for r in rows], [None, "unreachable", "not_run", "not_run"])

    def test_n30_case_without_the_hook_is_a_hard_failure(self):
        import replay_client as rc
        rows = rc.run([dict(self.CASES[0], target="n30")], "http://x")
        self.assertEqual(rows[0]["error"], "no_hook")

    def test_split_balances_by_seconds_not_count(self):
        t = {"a": 100, "b": 10, "c": 10, "d": 10, "e": 10}
        parts = tf.split(list(t), 2, t)
        self.assertEqual(sorted(map(sorted, parts)), [["a"], ["b", "c", "d", "e"]])

    def test_replay_spreads_cases_over_phones_and_writes_results(self):
        import replay_client as rc
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out, farm = Path(tmp.name) / "replay", Path(tmp.name) / "farm"

        class P(FakePhones):
            def replay(s, ph, cases, run):
                s.calls.append(("replay", ph["id"], tuple(c["id"] for c in cases)))
                return rc.run(cases, "http://x", ask=self.ask)
        fake = P([phone(1), phone(2), phone(3, serial="de55e241")])
        summ = tf.replay(self.CASES, fake, run_id="r1", out_dir=out, farm=farm)
        self.assertEqual(sorted(c[1] for c in fake.calls), ["P1", "P2"])      # never the N30
        self.assertEqual(summ["failed"], ["mem-miss"])
        self.assertEqual(summ["needs_judge"], ["tone-1"])
        self.assertTrue((out / "r1" / "P1.jsonl").exists() and (out / "r1" / "summary.json").exists())
        self.assertIn("mem-1", json.loads((farm / "timings.json").read_text()))


class ReviewFixesTest(unittest.TestCase):
    """The code review of 8920207: one test per fix."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        self.farm, self.tree = d / "farm", d / "tree"
        (self.tree / "laptop" / "swarm").mkdir(parents=True)
        (self.tree / "laptop" / "swarm" / "test_a.py").write_text("import unittest\n")
        self.apk, self.tapk = d / "app.apk", d / "test.apk"
        mkapk(self.apk, {"assets/farm/cases.jsonl": '{"id": "t1"}\n'})
        mkapk(self.tapk, {"classes.dex": "made-up tests"})

    def go(self, fake, **kw):
        kw.setdefault("laptop_rerun", lambda tree, files, timeout: py_lines(files))
        return tf.run("f" * 40, self.tree, fake, str(self.apk), str(self.tapk), shard_timeout=60, pause=0,
                      farm=self.farm, **kw)

    def test_1_phones_are_held_before_any_install(self):
        farm = self.farm

        class P(FakePhones):
            def install(s, ph, apk, test_apk):
                s.calls.append(("install", ph["id"], tf.held(farm / "hold.json")))
        fake = P([phone(1), phone(2)])
        self.go(fake)
        self.assertTrue(all(c[1] in c[2] for c in fake.calls if c[0] == "install"))
        self.assertEqual(tf.held(self.farm / "hold.json"), set())

    def test_2_python_shards_are_off_by_default_and_their_tarball_is_scanned(self):
        fake = FakePhones([phone(1), phone(2)])
        rep = self.go(fake, python_files=["test_a.py"])
        self.assertEqual([c for c in fake.calls if c[0] == "python"], [])
        self.assertNotIn("python", [s["kind"] for s in rep["shards"]])

        def seeded_tar(tree, commit, run_id, files=None):
            import io
            import tarfile
            p = Path(self.tmp.name) / "farm.tar"
            with tarfile.open(p, "w") as t:
                for name, body in (("laptop/swarm/test_a.py", b"import unittest\n"),
                                   ("laptop/swarm/mind-seed/seed_v1.tsv", b"fact\tmade-up\n")):
                    info = tarfile.TarInfo(name)
                    info.size = len(body)
                    t.addfile(info, io.BytesIO(body))
            return p
        fake = FakePhones([phone(1), phone(2)])
        rep = self.go(fake, python_files=["test_a.py"], python=True, tar_maker=seeded_tar)
        self.assertFalse(rep["green"])
        self.assertIn("seed", rep["refused"][0])
        self.assertEqual([c for c in fake.calls if c[0] in ("python", "install")], [])
        self.assertFalse((Path(self.tmp.name) / "farm.tar").exists())           # the tarball is removed

    def test_3_a_runner_crash_still_cleans_up_and_writes_a_red_report(self):
        def boom(tree, files, timeout):
            raise ValueError("invalid literal for int() with base 10: 'Ran 3 tests'")
        fake = FakePhones([phone(1), phone(2)], drop={"P2"})
        rep = self.go(fake, python_files=["test_a.py", "test_b.py"], python=True, laptop_rerun=boom,
                      tar_maker=lambda *a: self.apk)
        self.assertFalse(rep["green"])
        self.assertIn("ValueError", rep["error"])
        self.assertEqual(sorted(c[1] for c in fake.calls if c[0] == "uninstall"), ["P1", "P2"])
        self.assertEqual(tf.held(self.farm / "hold.json"), set())
        self.assertTrue((self.farm / "reports" / ("f" * 40 + ".json")).exists())
        self.assertIn("runner error", tf.gate("f" * 40, farm=self.farm)[1])
        self.assertEqual(tf.parse_python(json.dumps({"file": "a.py", "ok": True, "ran": "Ran 3 tests in 0.1s"})
                                         + "\n" + json.dumps({"done": True, "files": 1, "failed": 0})), (True, 3, []))                                        # text "ran" is read, not a crash

    def test_4_partial_python_output_never_opens_the_gate(self):
        g, n, failed = tf.parse_python(py_lines(["a.py"]), ["a.py", "b.py"])
        self.assertFalse(g)
        self.assertEqual(failed, ["not finished: b.py"])

    def test_5_a_cut_off_shard_reruns_only_its_unfinished_tests_on_the_same_phone(self):
        class P(FakePhones):
            first = True

            def run_android(s, ph, tests, token, timeout):
                s.calls.append(("android", ph["id"], tuple(tests)))
                if ph["id"] == "P2" and P.first:           # cut off half way: no closing code
                    P.first = False
                    return raw(tests[:1], skip=s.skip).replace("INSTRUMENTATION_CODE: -1", "")
                return raw(tests, skip=s.skip)
        fake = P([phone(1), phone(2)])
        rep = self.go(fake)
        p2 = [c for c in fake.calls if c[0] == "android" and c[1] == "P2"]
        self.assertEqual(len(p2), 2)
        self.assertEqual(set(p2[1][2]), set(p2[0][2]) - {p2[0][2][0]})        # only the unfinished ones
        self.assertTrue(rep["green"])
        row = [s for s in rep["shards"] if s["device"] == "P2"][0]
        self.assertEqual(row["rerun"], list(p2[1][2]))

        class Q(P):
            def alive(s, ph):
                return "dropped" if ph["id"] == "P2" else None

            def run_android(s, ph, tests, token, timeout):
                s.calls.append(("android", ph["id"], tuple(tests)))
                if ph["id"] == "P2":
                    return raw(tests[:1], skip=s.skip).replace("INSTRUMENTATION_CODE: -1", "")
                return "" if s.calls.count(("android", ph["id"], tuple(tests))) > 1 else raw(tests, skip=s.skip)
        rep = self.go(Q([phone(2)]))                       # nowhere to rerun: red, the rest named "not run"
        self.assertFalse(rep["green"])
        self.assertTrue(rep["not_run"])
        self.assertFalse([s for s in rep["shards"] if s["green"] and s["not_finished"]])
        self.assertIn("not_run", tf.gate("f" * 40, farm=self.farm)[1])

    def test_6_a_run_without_the_closing_code_is_not_finished(self):
        out = raw(["a.B#x"]).replace("INSTRUMENTATION_CODE: -1", "INSTRUMENTATION_CODE: 0")
        self.assertFalse(tf.parse_raw(out)[0])
        self.assertIn("instrumentation did not finish", tf.parse_raw(out)[2])


class SecondReviewTest(unittest.TestCase):
    """The second code review (09:57Z): one test per real finding."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        self.farm, self.tree = d / "farm", d / "tree"
        (self.tree / "laptop" / "swarm").mkdir(parents=True)
        self.apk, self.tapk = d / "app.apk", d / "test.apk"
        mkapk(self.apk, {"assets/farm/cases.jsonl": '{"id": "t1"}\n'})
        mkapk(self.tapk, {"classes.dex": "made-up tests"})

    def go(self, fake, **kw):
        return tf.run("e" * 40, self.tree, fake, str(self.apk), str(self.tapk), shard_timeout=60, pause=0,
                      farm=self.farm, **kw)

    def test_2_only_the_final_write_opens_the_gate_and_missing_replay_rows_are_red(self):
        rep = self.go(FakePhones([phone(1)]), write=False)
        self.assertTrue(rep["green"])
        self.assertFalse((self.farm / "reports" / ("e" * 40 + ".json")).exists())   # nothing on disk mid-run
        tf.write_report(rep, self.farm)                                             # a non-final file
        self.assertEqual(tf.gate("e" * 40, farm=self.farm)[1], "report not final (run still going, or cut off)")
        cases = Path(self.tmp.name) / "reg"
        cases.mkdir()
        (cases / "r.jsonl").write_text("".join(json.dumps({"id": f"r{i}", "say": "x"}) + "\n" for i in range(4)))

        class R:
            def __init__(s, rows):
                s.rows = rows
        old = tf.replay
        try:
            tf.replay = lambda cs, api, run_id=None: {"cases": 4, "passed": 2, "failed": [], "hard": [],
                                                      "not_run": ["r3"], "missing": ["r2", "r3"],
                                                      "answered": ["r0", "r1"], "complete": False}
            out = tf.with_regression(dict(rep), None, cases)
            self.assertFalse(out["green"])
            tf.replay = lambda cs, api, run_id=None: {"cases": 4, "passed": 4, "failed": [], "hard": [],
                                                      "not_run": [], "missing": [], "answered": ["r0", "r1", "r2", "r3"],
                                                      "complete": True}
            self.assertTrue(tf.with_regression(dict(rep), None, cases)["green"])
        finally:
            tf.replay = old
        tf.finish(rep, self.farm)
        self.assertEqual(tf.gate("e" * 40, farm=self.farm), (True, "green"))

    def test_3_python_closing_line_tests_field_and_pinned_list(self):
        out = "\n".join([json.dumps({"file": "a.py", "ok": True, "tests": 4}),
                         json.dumps({"done": True, "files": 1, "failed": 0})])
        self.assertEqual(tf.parse_python(out, ["a.py"]), (True, 4, []))
        g, _, failed = tf.parse_python(py_lines(["a.py"], done=False), ["a.py"])
        self.assertFalse(g)
        self.assertEqual(failed, ["not finished: no closing line"])
        with self.assertRaises(tf.Refused):
            tf.python_list(self.tree, Path(self.tmp.name) / "none.json")
        (self.tree / "laptop" / "swarm" / "test_a.py").write_text("import unittest\n")
        pins = Path(self.tmp.name) / "pins.json"
        pins.write_text(json.dumps({"files": {"laptop/swarm/test_a.py": tf.sha256(self.tree / "laptop/swarm/test_a.py")}}))
        self.assertEqual(tf.python_list(self.tree, pins), ["laptop/swarm/test_a.py"])
        (self.tree / "laptop" / "swarm" / "test_a.py").write_text("changed\n")
        with self.assertRaises(tf.Refused):
            tf.python_list(self.tree, pins)

    def test_4_a_crash_is_recorded_and_its_mates_still_run(self):
        class P(FakePhones):
            def run_android(s, ph, tests, token, timeout):
                s.calls.append(("android", ph["id"], tuple(tests)))
                bad = s.TESTS[0]
                if bad in tests and len(tests) > 1:   # this one test kills the process whenever it shares a run
                    t = bad
                    c, m = t.split("#")
                    return (f"INSTRUMENTATION_STATUS: class={c}\nINSTRUMENTATION_STATUS: test={m}\n"
                            "INSTRUMENTATION_STATUS_CODE: 1\nProcess crashed.\n")
                return raw(tests, skip=s.skip)
        fake = P([phone(1)])
        rep = self.go(fake)
        row = rep["shards"][0]
        self.assertEqual(len(row["crashed"]), 1)
        self.assertEqual(rep["crashed"], row["crashed"])
        runs = [c[2] for c in fake.calls if c[0] == "android"]
        self.assertEqual(runs[1], tuple(row["crashed"]))           # the crasher alone
        self.assertEqual(len(runs[2]), len(runs[0]) - 1)           # then all its mates

    def test_5_install_failure_sweep_and_moved_shard(self):
        class Bad(FakePhones):
            def install(s, ph, apk, test_apk):
                s.calls.append(("install", ph["id"]))
                return ph["id"] != "P2"
        fake = Bad([phone(1), phone(2)])
        rep = self.go(fake)
        self.assertEqual(rep["left_out"], [{"phone": "P2", "why": "install failed"}])
        self.assertTrue(all(r["device"] == "P1" for r in rep["shards"]))
        self.assertEqual(rep["listed"], rep["run"] + rep["skipped"])                 # every test still ran, on P1

        class Sw(FakePhones):
            def sweep(s, ph):
                s.calls.append(("sweep", ph["id"]))
        fake = Sw([phone(1)])
        self.go(fake)
        kinds = [c[0] for c in fake.calls]
        self.assertLess(kinds.index("sweep"), kinds.index("install"))

        class Mv(FakePhones):
            def alive(s, ph):
                return "dropped" if ph["id"] == "P2" else None

            def run_android(s, ph, tests, token, timeout):
                s.calls.append(("android", ph["id"], tuple(tests)))
                if ph["id"] == "P2":
                    return ""
                return raw(tests, skip=s.skip)
        self.farm = Path(self.tmp.name) / "farm2"          # fresh timings: the seeded failure lands on P2's share
        fake = Mv([phone(1), phone(2)])
        fake.TESTS = [t for t in FakePhones.TESTS if "seeded" not in t]
        rep = self.go(fake)
        moved = [r for r in rep["shards"] if r["first_device"] == "P2"][0]
        self.assertEqual(moved["device"], "P1")
        src = Path(tf.__file__).read_text(encoding="utf-8")
        self.assertIn("if o.laptop_alone and lst:", src)

    def test_6_gating_run_takes_the_three_fastest_healthy_phones(self):
        self.farm.mkdir(parents=True, exist_ok=True)
        (self.farm / "latest.json").write_text(json.dumps({"shards": [
            {"kind": "android", "device": f"P{i}", "tests": 7, "seconds": s}
            for i, s in ((1, 12.6), (2, 12.3), (4, 14.0), (5, 6.0), (6, 5.9), (7, 7.8))]}))
        phones = [phone(i) for i in (1, 2, 4, 5, 6, 7)] + [phone(8, batt=10)]
        self.assertEqual(tf.fastest(phones, 3, self.farm), ["P6", "P5", "P7"])


class GateVerdictTest(unittest.TestCase):
    """Crashed tests and the install gate (install_ok), and the gating phone pick (one of each kind)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.farm = Path(self.tmp.name) / "farm"
        self.farm.mkdir()

    def rep(self, commit, crashed=(), second=None, green=True, started=1.0):
        return {"commit": commit, "green": green, "crashed": list(crashed), "second_phone": second or {},
                "started": started, "shards": [{"kind": "android", "device": "P1", "green": True, "tests": 3}],
                "apk_sha256": {"app": "x", "test": "y"}}

    def test_crash_counts_only_with_a_second_phone_or_a_previous_green_run(self):
        r = self.rep("a" * 40, ["A#t"], {"A#t": True})
        self.assertTrue(tf.install_ok(r, self.farm))
        r = self.rep("a" * 40, ["A#t"], {"A#t": None})                    # no second phone, no earlier run
        self.assertFalse(tf.install_ok(r, self.farm))
        tf.finish(self.rep("b" * 40, started=0.5), self.farm)            # a previous final green run
        self.assertTrue(tf.install_ok(self.rep("c" * 40, ["A#t"], {"A#t": None}), self.farm))

    def test_the_same_test_crashing_twice_in_a_row_blocks_the_install(self):
        tf.finish(self.rep("b" * 40, ["A#t"], {"A#t": True}, started=0.5), self.farm)
        r = self.rep("c" * 40, ["A#t"], {"A#t": True})
        tf.finish(r, self.farm)
        self.assertFalse(r["install_ok"])
        ok, why = tf.gate("c" * 40, farm=self.farm)
        self.assertFalse(ok)
        self.assertIn("A#t", why)

    def test_a_crash_then_pass_is_rerun_on_a_second_phone(self):
        class P(FakePhones):
            n = 0

            def run_android(s, ph, tests, token, timeout):
                s.calls.append(("android", ph["id"], tuple(tests)))
                t = s.TESTS[0]
                if t in tests and len(tests) > 1 and not P.n:   # dies once, the first time it shares a run
                    P.n = 1
                    s.first = ph["id"]
                    c, m = t.split("#")
                    return (f"INSTRUMENTATION_STATUS: class={c}\nINSTRUMENTATION_STATUS: test={m}\n"
                            "INSTRUMENTATION_STATUS_CODE: 1\nProcess crashed.\n")
                return raw(tests, skip=s.skip)
        fake = P([phone(1), phone(2)])
        fake.TESTS = [t for t in FakePhones.TESTS if "seeded" not in t]
        d = Path(self.tmp.name)
        mkapk(d / "a.apk", {"x": "y"})
        mkapk(d / "t.apk", {"x": "y"})
        (d / "tree").mkdir()
        rep = tf.run("f" * 40, d / "tree", fake, str(d / "a.apk"), str(d / "t.apk"), shard_timeout=60, pause=0,
                     farm=self.farm)
        t = fake.TESTS[0]
        self.assertEqual(rep["crashed"], [t])
        other = "P2" if fake.first == "P1" else "P1"
        self.assertIn(("android", other, (t,)), fake.calls)
        self.assertTrue(rep["second_phone"][t])
        self.assertTrue(rep["install_ok"])
        self.assertTrue(rep["final"])

    def test_one_phone_of_each_kind_with_rotation_and_left_out(self):
        models = {"P1": "ONEPLUS A5010", "P2": "ONEPLUS A5010", "P3": "ONEPLUS A5010", "P4": "ONEPLUS A5000",
                  "P5": "moto g 5G - 2024", "P6": "moto g 5G - 2024", "P7": "Pixel 4", "P8": "Pixel 4a"}
        phones = [phone(i) for i in range(1, 8)] + [phone(8, batt_level=5)]
        picked, left = tf.one_of_each_kind(phones, models, self.farm)
        self.assertEqual(len(picked), 4)
        self.assertIn("P4", picked)
        self.assertIn("P7", picked)
        self.assertTrue(left and left[0].startswith("pixel4a"))
        (self.farm / "latest.json").write_text(json.dumps({"shards": [{"device": p} for p in picked]}))
        again, _ = tf.one_of_each_kind(phones, models, self.farm)
        self.assertNotEqual(sorted(set(again) - {"P4", "P7"}), sorted(set(picked) - {"P4", "P7"}))  # rotated


class ArmPickTest(unittest.TestCase):
    """Plain app build on CPUs without dot product (P1-P4), fast on the rest; SIGILL on fast falls back once."""

    def test_pick_by_cpu_and_sigill_fallback(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            for n in ("a.apk", "f.apk", "t.apk"):
                mkapk(d / n, {"x": n})
            (d / "tree").mkdir()

            class P(FakePhones):
                installed = {}
                died = set()

                def fast(s, ph):
                    return ph["id"] in ("P5", "P6")

                def install(s, ph, apk, test_apk):
                    s.installed[ph["id"]] = Path(apk).name
                    return super().install(ph, apk, test_apk)

                def sigill(s, ph):
                    return ph["id"] == "P6"

                def run_android(s, ph, tests, token, timeout):
                    s.calls.append(("android", ph["id"], tuple(tests)))
                    if ph["id"] == "P6" and s.installed["P6"] == "f.apk":
                        c, m = tests[0].split("#")
                        return (f"INSTRUMENTATION_STATUS: class={c}\nINSTRUMENTATION_STATUS: test={m}\n"
                                "INSTRUMENTATION_STATUS_CODE: 1\nProcess crashed.\n")
                    return raw(tests, skip=s.skip)
            fake = P([phone(1), phone(5), phone(6)])
            fake.TESTS = [t for t in FakePhones.TESTS if "seeded" not in t]
            rep = tf.run("f" * 40, d / "tree", fake, str(d / "a.apk"), str(d / "t.apk"), shard_timeout=60, pause=0,
                         farm=d / "farm", apk_fast=str(d / "f.apk"))
            arms = {r["device"]: r["arm"] for r in rep["shards"]}
            self.assertEqual(arms, {"P1": "plain", "P5": "fast", "P6": "plain"})
            self.assertEqual(fake.installed, {"P1": "a.apk", "P5": "f.apk", "P6": "a.apk"})
            self.assertTrue(next(r for r in rep["shards"] if r["device"] == "P6")["fallback"])
            self.assertIn("app_fast", rep["apk_sha256"])
            self.assertTrue(rep["green"])

    def test_main_refuses_unverified_apks(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            mkapk(d / "a.apk", {"x": "y"})
            mkapk(d / "t.apk", {"x": "z"})
            rc = tf.main(["run", "--commit", "a" * 40, "--tree", str(d), "--apk", str(d / "a.apk"),
                          "--test-apk", str(d / "t.apk"), "--sha", f"app={tf.sha256(d / 'a.apk')},test=00"])
            self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()


class ReverseMappingTest(unittest.TestCase):
    """F14: a USB blip drops `adb reverse tcp:8779`; the cut cases run again once it is back, else count as not run."""

    def phones(self, maps_back: bool, out_rows):
        tf_ = tf
        calls = {"runs": 0}

        class P:
            mapped = True

            def adb(self, s, *a, check=True, **kw):
                if a[:2] == ("reverse", "--list"):
                    return "UsbFfs tcp:8779 tcp:8779\n" if P.mapped else ""
                if a and a[0] == "reverse" and a[1] != "--remove":
                    P.mapped = maps_back or calls["runs"] == 0
                return ""

            def su(self, s, cmd, check=True, **kw):
                if "tx.sh" in cmd:
                    calls["runs"] += 1
                    P.mapped = calls["runs"] > 1  # the first run loses the mapping
                if cmd.startswith("cat "):
                    return "".join(json.dumps(r) + "\n" for r in out_rows(calls["runs"]))
                return ""

        ph = tf_.Phones.__new__(tf_.Phones)
        ph.p = P()
        return ph, calls

    def test_cut_cases_rerun_after_the_mapping_is_back(self):
        def rows(n):
            return [{"id": "a", "pass": True}] if n == 1 else [{"id": "b", "pass": True}]
        ph, calls = self.phones(True, rows)
        with mock.patch.object(tf, "sandbox_token", return_value="t"):
            out = ph.replay({"serial": "x"}, [{"id": "a"}, {"id": "b"}], "r")
        self.assertEqual(calls["runs"], 2)
        self.assertEqual({r["id"]: r.get("pass") for r in out}, {"a": True, "b": True})

    def test_cut_cases_are_not_run_when_the_mapping_stays_gone(self):
        ph, calls = self.phones(False, lambda n: [{"id": "a", "pass": True}])
        with mock.patch.object(tf, "sandbox_token", return_value="t"):
            out = {r["id"]: r for r in ph.replay({"serial": "x"}, [{"id": "a"}, {"id": "b"}], "r")}
        self.assertEqual(calls["runs"], 1)
        self.assertEqual(out["b"]["error"], "not_run")
        self.assertTrue(out["b"]["mapping_lost"])
        self.assertTrue(out["a"]["pass"])
