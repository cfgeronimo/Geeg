"""tidy.py: repeated lessons and memory items, persona lines; dry run changes nothing."""
import json
import tempfile
import unittest
from pathlib import Path

import tidy
from mind import Mind


class TidyTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.m = Mind(self.root)
        self.a = self.m.add("LESSON", "Answer in one line.")
        self.b = self.m.x("INSERT INTO memory(category, text, source, created, updated) VALUES('LESSON','answer in one line','learned',1,1)").lastrowid
        self.c = self.m.add("FACT", "The test shelves are 40 cm deep")
        self.d = self.m.x("INSERT INTO memory(category, text, source, created, updated) VALUES('FACT','The test shelves are 40 cm deep.','cfg',1,1)").lastrowid
        self.m.add("NOTE", "The test shelves are 40 cm deep")       # another category: not a repeat
        (self.root / "persona.json").write_text(json.dumps({"lessons": ["Be brief", "be brief.", "Answer in one line"],
                                                            "user_names": ["cfg", "los", "CFG"]}), encoding="utf-8")

    def test_dry_run_changes_nothing_and_names_only_ids(self):
        lines = []
        r = tidy.run(self.root, False, log=lines.append)
        self.assertEqual(r["memory"], [{"category": "FACT", "keep": self.d, "drop": [self.c["id"]]},      # the oldest of cfg's copies
                                       {"category": "LESSON", "keep": self.a["id"], "drop": [self.b]}])
        self.assertEqual(r["persona"], {"lessons_repeated": 1, "lessons_in_memory": 1, "names_repeated": 1})
        self.assertFalse(any("shelves" in x or "one line" in x for x in lines))       # no texts printed
        self.assertEqual(self.m.q("SELECT COUNT(*) AS n FROM memory WHERE forgotten=1 OR superseded IS NOT NULL")[0]["n"], 0)

    def test_apply_forgets_repeats_backs_up_and_tidies_the_persona(self):
        r = tidy.run(self.root, True, log=lambda s: None)
        self.assertEqual({x["id"] for x in self.m.q("SELECT id FROM memory WHERE superseded IS NOT NULL")}, {self.b, self.c["id"]})
        self.assertEqual(self.m.q("SELECT COUNT(*) AS n FROM memory WHERE forgotten=1")[0]["n"], 0)          # nothing forgotten
        self.assertTrue(Path(r["mind_backup"]).exists() and Path(r["persona_backup"]).exists())
        p = json.loads((self.root / "persona.json").read_text(encoding="utf-8"))
        self.assertEqual((p["lessons"], p["user_names"]), (["Be brief"], ["cfg", "los"]))
        self.assertEqual(tidy.run(self.root, True, log=lambda s: None)["memory"], [])   # a second run finds nothing

    def test_items_synced_from_the_phone_are_left_alone(self):
        self.m.x("CREATE TABLE IF NOT EXISTS synced(device TEXT, rid TEXT, v INTEGER, mid INTEGER, gone INTEGER, gen INTEGER, origin TEXT)")
        self.m.x("INSERT INTO synced VALUES('n30','1',1,?,0,0,NULL)", (self.c["id"],))
        self.assertEqual([g["category"] for g in tidy.run(self.root, False, log=lambda s: None)["memory"]], ["LESSON"])

    def test_the_n30_backup_dry_run_counts_like_its_v5_tidy(self):
        import sqlite3
        p = self.root / "geeg_memory.db"
        with sqlite3.connect(p) as db:
            db.execute("CREATE TABLE memory(id INTEGER PRIMARY KEY, category TEXT, text TEXT, at INTEGER, uses INTEGER, updated INTEGER, source TEXT)")
            db.executemany("INSERT INTO memory(id, category, text, at, source) VALUES(?,?,?,?,?)", [
                (1, "FACT", "Garage code is 4421", 1, "seed"), (2, "FACT", "garage code is 4421!", 2, "cfg"),
                (3, "NOTE", "Garage code is 4421", 3, "cfg"), (4, "PERSON", "Sam Sample, plumber", 4, "cfg"),
                (5, "PERSON", "Sam Sample — plumber", 5, "laptop")])
        before = p.read_bytes()
        self.assertEqual(tidy.n30_counts(p), {"items": 5, "repeats": 2, "by_category": {"FACT": 1, "PERSON": 1},
                                              "already_superseded": 0, "schema_has_superseded": False})
        self.assertEqual(p.read_bytes(), before)                                  # read only


if __name__ == "__main__":
    unittest.main()
