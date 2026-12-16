"""Step 6 of docs/SWARM_WORKER_DESIGN.md (section 8): lesson pool migration v1 -> lesson.v2 (3.7, 4.7).

Test bar: no lesson lost or duplicated (count and id check); every migrated lesson is trial; the archive holds every
original. Also: 200 characters or less moves as is, longer is archived and retired; held-out and personal lessons
never reach the v2 pool or the teacher's rewrite list; idempotent; --dry writes nothing; v1 files are only read.
Temp folders only, no network, no model.
"""
import contextlib
import hashlib
import io
import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "worker-agent"))

import lessonpool as lp  # noqa: E402
import worker_schemas  # noqa: E402
import workmem  # noqa: E402
from split import heldout  # noqa: E402

HELD_PROMPT = "Compute the sum of the squares of the digits of 987654321 and then divide by three"
SELECT_ID = "sel-007"
DENY = ("Zorblax",)


def lesson(text, ttype="coding", evidence="task 1", **kw):
    return dict({"kind": "lesson", "ttype": ttype, "topic": "lists", "text": text, "evidence": evidence}, **kw)


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


class MigrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="geeg-lessonpool-"))
        self.pool = self.tmp / "swarm.db"
        self.p3 = self.tmp / "P3-work_memory.db"
        self.p5 = self.tmp / "P5-work_memory.db"
        self.guard = heldout.Guard(held={"held-1"}, select={SELECT_ID}, texts=[HELD_PROMPT])
        self.short = "Write one assert with an empty input and one with a single item."
        self.exact = "x" * 199 + "."                                    # exactly 200: moves as is
        self.long = ("Check the edge cases first. " * 10).strip()      # 279: archived, retired
        wm = workmem.WorkMemory(self.pool)
        wm.add([lesson(self.short), lesson(self.exact, ttype="reasoning"), lesson(self.long),
                lesson("Quote the line " + HELD_PROMPT[:40] + " before answering.", evidence="task 2"),
                lesson("Name the loop variable after what it counts.", evidence="task 7"),    # held-out task
                lesson("State the units of every number you give.", evidence="task 8"),      # select task (ids)
                lesson("Ask Zorblax before using recursion.", evidence="task 3"),             # deny-list name
                lesson("Proven rule: sort before you binary search.", evidence="task 4", state="proven"),
                lesson("Retired rule: print debug output.", evidence="task 5"),
                lesson("Prefer str.join over += in loops.", ttype="code_part", evidence="task 6", scope="family:qwen"),
                {"kind": "fix", "ttype": "coding", "topic": "t", "text": "NameError -> import os", "evidence": "x"}],
               origin="teacher:claude")
        wm.db.execute("UPDATE work_memory_state SET state='retired' WHERE hid=?",
                      (workmem.item_id("lesson", "Retired rule: print debug output.", "task 5"),))
        wm.credit([workmem.item_id("lesson", self.short, "task 1")], True, "qwen")
        wm.db.commit()
        wm.close()
        db = sqlite3.connect(self.pool)
        db.execute("CREATE TABLE agent_tasks (id INTEGER PRIMARY KEY, type TEXT, prompt TEXT, extra TEXT, "
                   "split TEXT DEFAULT 'train')")
        db.executemany("INSERT INTO agent_tasks (id, type, prompt, extra, split) VALUES (?,?,?,?,?)", [
            (1, "coding", "p", "{}", "train"), (7, "coding", "p", json.dumps({"case": "held-1"}), "heldout"),
            (8, "reasoning", "p", json.dumps({"case": SELECT_ID, "split": "train"}), "train")])
        db.commit()
        db.close()
        for p, items in ((self.p3, [lesson(self.short), lesson("Phone P3 only: test with negative numbers too.")]),
                         (self.p5, [lesson(self.short.upper(), evidence="task 99"),           # same text, other id
                                    lesson("Phone P5 only: return early on empty input.", ttype="research")])):
            w = workmem.WorkMemory(p)
            w.add(items, origin="teacher:claude")
            w.close()
        self.sources = [("pool", self.pool), ("phone:P3", self.p3), ("phone:P5", self.p5)]

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_migration(self, dry=False, sources=None):
        db = sqlite3.connect(self.pool)
        try:
            return lp.migrate(db, sources or self.sources, guard=self.guard, names=DENY, dry=dry)
        finally:
            db.close()

    def originals(self):
        return {(lab, r["hid"]): r for lab, p in self.sources for r in lp.read_v1(p)}

    def q(self, sql, args=()):
        db = sqlite3.connect(self.pool)
        try:
            return db.execute(sql, args).fetchall()
        finally:
            db.close()

    # ---- the test bar ----
    def test_no_lesson_lost_or_duplicated(self):
        orig = self.originals()
        self.assertEqual(len(orig), 14)                                   # 10 pool + 2 P3 + 2 P5 (the fix is no lesson)
        rep = self.run_migration()
        self.assertEqual(rep["problems"], [])
        self.assertEqual(rep["seen"], len(orig))
        archived = {(s, h) for s, h in self.q("SELECT src, hid FROM lesson_v1_archive")}
        self.assertEqual(archived, set(orig))                             # id check: every original, once
        hids = {h for _, h in orig}
        mapped = dict((h, (o, lid)) for h, o, lid in self.q("SELECT hid, outcome, v2_id FROM lesson_v1_map"))
        self.assertEqual(set(mapped), hids)                               # one outcome per v1 id
        moved = {h for h, (o, _) in mapped.items() if o == "migrated"}
        retired = {h for h, (o, _) in mapped.items() if o == "retired"}
        self.assertEqual(len(moved) + len(retired), len(hids))            # count check
        v2 = lp.lessons(sqlite3.connect(self.pool))
        ids = [d["id"] for d in v2]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(set(ids), {mapped[h][1] for h in moved})         # every v2 lesson reached, none extra
        keys = [(d["kind"], d["family"], lp.norm(d["text"])) for d in v2]
        self.assertEqual(len(keys), len(set(keys)))                       # no lesson twice
        # the pool's and P3's copy (same v1 id) and P5's upper-case copy (other id) are one v2 lesson
        h_short = workmem.item_id("lesson", self.short, "task 1")
        h_upper = workmem.item_id("lesson", self.short.upper(), "task 99")
        self.assertNotEqual(h_short, h_upper)
        self.assertEqual(mapped[h_short][1], mapped[h_upper][1])
        self.assertEqual(len(v2), 7)
        self.assertEqual(rep["moved"], 7)
        self.assertEqual(rep["retired"], {"too_long": 1, "heldout": 3, "personal": 1})
        self.assertEqual(lp.verify(sqlite3.connect(self.pool)), [])

    def test_every_migrated_lesson_is_trial_and_valid(self):
        self.run_migration()
        texts = {r["text"] for r in self.originals().values()}
        v2 = lp.lessons(sqlite3.connect(self.pool))
        self.assertTrue(v2)
        for d in v2:
            self.assertEqual(d["state"], "trial")
            self.assertEqual((d["importance"], d["helped"], d["hurt"]), (2, 0, 0))
            self.assertEqual(d["origin"], "migrated:v1")                 # no lesson originates from a phone
            self.assertEqual(worker_schemas.check(d), [])
            self.assertLessEqual(len(d["text"]), 200)
            self.assertIn(d["text"], texts)                               # moved as is
        self.assertEqual(lp.lessons(sqlite3.connect(self.pool), "proven"), [])
        by_text = {d["text"]: d for d in v2}
        self.assertIn(self.exact, by_text)                                # exactly 200 characters moves
        self.assertEqual(by_text[self.exact]["kind"], "reason")
        self.assertIn("Proven rule: sort before you binary search.", by_text)
        self.assertIn("Retired rule: print debug output.", by_text)       # v1 state not carried: trial
        q = by_text["Prefer str.join over += in loops."]
        self.assertEqual((q["kind"], q["family"]), ("code", "qwen"))
        self.assertEqual(by_text["Phone P5 only: return early on empty input."]["kind"], "research")

    def test_archive_holds_every_original(self):
        self.run_migration()
        orig = self.originals()
        rows = {(s, h): json.loads(r) for s, h, r in self.q("SELECT src, hid, row FROM lesson_v1_archive")}
        self.assertEqual(set(rows), set(orig))
        for k, r in orig.items():
            for f in ("hid", "kind", "ttype", "topic", "text", "evidence", "origin", "state", "scope", "families"):
                self.assertEqual(rows[k][f], json.loads(json.dumps(r[f], default=str)), (k, f))
        long_row = [r for r in rows.values() if r["text"] == self.long]
        self.assertEqual(len(long_row), 1)
        self.assertEqual(rows[("pool", workmem.item_id("lesson", self.short, "task 1"))]["families"],
                         {"qwen": {"uses": 1, "helped": 1, "hurt": 0}})  # v1 counts kept in the archive only

    # ---- retired, held-out, personal ----
    def test_long_held_out_and_personal_lessons_are_archived_retired(self):
        self.run_migration()
        db = sqlite3.connect(self.pool)
        v2_texts = " ".join(d["text"] for d in lp.lessons(db))
        reasons = {json.loads(r)["text"]: why for r, why in db.execute(
            "SELECT a.row, m.reason FROM lesson_v1_archive a JOIN lesson_v1_map m ON a.hid=m.hid "
            "WHERE m.outcome='retired'")}
        self.assertEqual(reasons[self.long], "too_long")
        self.assertEqual(reasons["Name the loop variable after what it counts."], "heldout")
        self.assertEqual(reasons["State the units of every number you give."], "heldout")  # ids file beats body
        self.assertEqual(reasons["Ask Zorblax before using recursion."], "personal")
        self.assertNotIn("Zorblax", v2_texts)
        self.assertFalse(self.guard.leaks(v2_texts))
        for (lid,) in db.execute("SELECT v2_id FROM lesson_v1_map WHERE outcome='retired'"):
            self.assertIsNone(lid)
        rewrite = lp.to_rewrite(db)                                       # only too_long goes to the teacher
        self.assertEqual([r["text"] for r in rewrite], [self.long])

    # ---- idempotent, dry, read-only ----
    def test_idempotent(self):
        self.run_migration()
        before = self.q("SELECT id, doc FROM lessons_v2 ORDER BY id"), \
            self.q("SELECT * FROM lesson_v1_map ORDER BY hid"), self.q("SELECT * FROM lesson_v1_archive ORDER BY 1, 2")
        rep = self.run_migration()
        self.assertEqual((rep["moved"], rep["merged"], rep["retired"]), (0, 0, {}))
        self.assertEqual(rep["already"], rep["seen"])
        after = self.q("SELECT id, doc FROM lessons_v2 ORDER BY id"), \
            self.q("SELECT * FROM lesson_v1_map ORDER BY hid"), self.q("SELECT * FROM lesson_v1_archive ORDER BY 1, 2")
        self.assertEqual(before, after)
        w = workmem.WorkMemory(self.p3)                                   # a new lesson later: only it moves
        w.add([lesson("New on P3: check the last index.")], origin="teacher:claude")
        w.close()
        rep = self.run_migration()
        self.assertEqual((rep["moved"], rep["already"]), (1, rep["seen"] - 1))
        self.assertEqual(rep["problems"], [])

    def test_dry_writes_nothing(self):
        files = {p: sha(p) for p in (self.pool, self.p3, self.p5)}
        rep = self.run_migration(dry=True)
        self.assertTrue(rep["dry"])
        self.assertEqual(rep["moved"], 7)
        self.assertEqual(rep["problems"], [])
        self.assertEqual({p: sha(p) for p in files}, files)
        self.assertEqual(self.q("SELECT name FROM sqlite_master WHERE name LIKE 'lesson%'"), [])

    def test_v1_files_are_only_read(self):
        phones = {p: sha(p) for p in (self.p3, self.p5)}
        pool_rows = self.q("SELECT * FROM work_memory ORDER BY hid")
        pool_state = self.q("SELECT * FROM work_memory_state ORDER BY hid")
        self.run_migration()
        self.assertEqual({p: sha(p) for p in phones}, phones)
        self.assertEqual(self.q("SELECT * FROM work_memory ORDER BY hid"), pool_rows)
        self.assertEqual(self.q("SELECT * FROM work_memory_state ORDER BY hid"), pool_state)

    def test_verify_finds_a_lost_or_doubled_lesson(self):
        self.run_migration()
        db = sqlite3.connect(self.pool)
        lid = db.execute("SELECT id FROM lessons_v2 ORDER BY id LIMIT 1").fetchone()[0]
        db.execute("DELETE FROM lessons_v2 WHERE id=?", (lid,))
        self.assertTrue(any("missing" in p for p in lp.verify(db)))
        db.rollback()
        db2 = sqlite3.connect(self.pool)
        doc = json.loads(db2.execute("SELECT doc FROM lessons_v2 WHERE id=?", (lid,)).fetchone()[0])
        db2.execute("INSERT INTO lessons_v2 VALUES (?,?,?,?,?,?)", ("L-9999", doc["kind"], doc["family"], "trial",
                                                                    "other", json.dumps(dict(doc, id="L-9999"))))
        self.assertTrue(any("no v1 original" in p for p in lp.verify(db2)))
        db2.execute("DELETE FROM lesson_v1_map WHERE v2_id=?", (lid,))
        self.assertTrue(any("no outcome" in p for p in lp.verify(db2)))
        db2.rollback()

    # ---- command line ----
    def cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = lp.main(list(argv), guard=self.guard, names=DENY)
        return code, out.getvalue()

    def test_cli(self):
        code, out = self.cli("migrate", "--dry", "--pool", str(self.pool), "--phone", f"P3={self.p3}",
                             "--phone", f"P5={self.p5}")
        self.assertEqual(code, 0)
        rep = json.loads(out)
        self.assertTrue(rep["dry"])
        self.assertEqual(set(rep["sources"]), {"pool", "phone:P3", "phone:P5"})
        self.assertEqual(self.q("SELECT name FROM sqlite_master WHERE name LIKE 'lesson%'"), [])
        code, out = self.cli("migrate", "--pool", str(self.pool), "--phone", f"P3={self.p3}", "--phone",
                             f"P5={self.p5}")
        self.assertEqual((code, json.loads(out)["moved"]), (0, 7))
        code, out = self.cli("verify", "--pool", str(self.pool))
        self.assertEqual((code, json.loads(out)["problems"]), (0, []))
        code, out = self.cli("status", "--pool", str(self.pool))
        st = json.loads(out)
        self.assertEqual((st["v2"], st["v2_states"], st["to_rewrite"]), (7, {"trial": 7}, 1))
        self.assertEqual(self.cli("migrate", "--pool", str(self.pool), "--phone", "bad name=x")[0], 2)
        self.assertEqual(self.cli("migrate", "--pool", str(self.pool), "--phone",
                                  f"P9={self.tmp / 'missing.db'}")[0], 1)
        self.assertEqual(self.cli("verify", "--pool", str(self.tmp / "none.db"))[0], 1)

    def test_old_layout_file_is_read_without_change(self):
        old = self.tmp / "old.db"
        db = sqlite3.connect(old)
        db.execute("CREATE TABLE work_memory (hid, kind, ttype, topic, text, evidence, origin, uses, wins, created, "
                   "used)")
        db.execute("INSERT INTO work_memory VALUES ('h1','lesson','coding','t','Old layout lesson.','e','x',0,0,0,0)")
        db.commit()
        db.close()
        h = sha(old)
        rows = lp.read_v1(old)
        self.assertEqual([(r["hid"], r["state"]) for r in rows], [("h1", "trial")])
        self.assertEqual(sha(old), h)


if __name__ == "__main__":
    unittest.main()
