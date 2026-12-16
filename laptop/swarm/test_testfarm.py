"""Test farm runner: sharding, phone choice, reruns, the report and the install gate (fake phones, made-up data)."""
import json
import tempfile
import time
import unittest
from pathlib import Path

import testfarm as tf

OK_INSTR = "INSTRUMENTATION_STATUS: ...\n\nTime: 1.2\n\nOK (4 tests)\n\nINSTRUMENTATION_CODE: -1\n"
BAD_INSTR = ("There was 1 failure:\n1) seededFailure(app.geeg.farm.FarmSmokeTest)\njava.lang.AssertionError\n\n"
             "FAILURES!!!\nTests run: 4,  Failures: 1\n")


def py_lines(files, bad=()):
    return "\n".join(json.dumps({"file": f, "ok": f not in bad, "ran": 3, "seconds": 0.1,
                                 "why": "AssertionError" if f in bad else ""}) for f in files)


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

    def run_android(self, ph, apk, test_apk, index, n, token, timeout):
        self.calls.append(("android", ph["id"], index, n))
        return "" if ph["id"] in self.drop else self.instr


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
        self.apk.write_bytes(b"made-up app")
        self.tapk.write_bytes(b"made-up tests")
        self.files = [f"test_{c}.py" for c in "abcdefghij"]
        self.laptop_runs = []

    def tearDown(self):
        self.tmp.cleanup()

    def laptop(self, tree, files, timeout):
        self.laptop_runs.append(tuple(files))
        return py_lines(files)

    def go(self, fake, **kw):
        return tf.run("c0ffee" * 6 + "abcd", self.tree, fake, str(self.apk), str(self.tapk), shard_timeout=60,
                      laptop_rerun=self.laptop, python_files=self.files, farm=self.farm, **kw)

    def test_split_even_and_complete(self):
        parts = tf.split(self.files, 4)
        self.assertEqual(sorted(sum(parts, [])), sorted(self.files))
        self.assertLessEqual(max(map(len, parts)) - min(map(len, parts)), 1)
        self.assertEqual(tf.split(["a"], 8), [["a"]])

    def test_n30_busy_hot_low_and_dropped_phones_are_not_taken(self):
        self.assertEqual(tf.eligible(phone(1, serial="de55e241")), "live N30")
        self.assertEqual(tf.eligible(phone(2, busy=True)), "busy")
        self.assertEqual(tf.eligible(phone(3, cpu_c=75)), "hot")
        self.assertEqual(tf.eligible(phone(4, batt_level=20)), "low_battery")
        self.assertEqual(tf.eligible(phone(5, state="offline")), "dropped")
        self.assertIsNone(tf.eligible(phone(6)))

    def test_green_run_shards_side_by_side_and_writes_the_report(self):
        fake = FakePhones([phone(i) for i in range(1, 9)] + [phone(9, serial="de55e241")])
        rep = self.go(fake)
        self.assertTrue(rep["green"])
        kinds = [s["kind"] for s in rep["shards"]]
        self.assertEqual(kinds.count("android"), 8)
        self.assertNotIn("P9", [c[1] for c in fake.calls])               # never the N30
        ran = sorted(f for c in fake.calls if c[0] == "python" for f in c[2])
        self.assertEqual(ran, sorted(self.files))                         # every file once
        self.assertTrue(all(c[3] == 8 for c in fake.calls if c[0] == "android"))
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
        self.assertIn("app.geeg.farm.FarmSmokeTest#seededFailure", rep["shards"][0]["failed"])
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


if __name__ == "__main__":
    unittest.main()
