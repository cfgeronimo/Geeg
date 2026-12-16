r"""The lesson pool v2 and the one-time move of v1 lessons into it (docs/SWARM_WORKER_DESIGN.md 3.7, 4.7; step 6).

Today's lessons are work-memory items of kind "lesson" (worker-agent/workmem.py): the shared pool is the
work_memory table in the coordinator's database (swarm.db), and each phone keeps its own copy in
~/geeg/work_memory.db. This module moves every one of them to `lesson.v2` records with no model involved:

  - a lesson of 200 characters or less moves as is (same text) into `lessons_v2`, state `trial`, importance 2,
    helped 0, hurt 0, origin `migrated:v1`; v1 states and counts are not carried over (they stay in the archive);
  - a longer one is not moved: it is archived and marked `retired` (reason `too_long`), for the teacher to rewrite
    later (step 18);
  - a lesson whose text or topic holds a 30-character run of a held-out or select prompt, or that came from a
    held-out or select task (its evidence "task N" and the hub's own agent_tasks record, the ids files winning), is
    archived and marked `retired` (reason `heldout`); one the privacy screen refuses (an email, a phone number, an
    address, a deny-list name, a personal tag or source) is archived and marked `retired` (reason `personal`).
    Those two reasons are never handed to the teacher for a rewrite.
  - Same lesson twice (the same v1 id from the pool and a phone, or the same text for the same kind and family) is
    one v2 lesson; the archive keeps each copy with the id it went to.

Every original (source, v1 id) is archived in `lesson_v1_archive` with its full v1 row (text, topic, evidence,
origin, state, scope, source, per-family counts) and its outcome; `lesson_v1_map` gives each v1 id exactly one
outcome. Nothing is deleted from any v1 table, and phone files are only read. Running it again moves only lessons
not yet archived (idempotent). `--dry` runs the same code inside a transaction and rolls it back.

    py lessonpool.py migrate [--dry] [--pool swarm.db] [--phone P3=C:\copies\P3-work_memory.db ...] [--no-pool]
    py lessonpool.py verify [--pool swarm.db]      count and id check: [] problems means nothing lost or doubled
    py lessonpool.py status [--pool swarm.db]

Phone files are copies of ~/geeg/work_memory.db taken in a deploy window; this module never talks to a phone.
Nothing reads `lessons_v2` yet (the packet and teacher v2 steps do), so there is no switch. Standard library only.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "worker-agent"))

import worker_schemas  # noqa: E402

MAX_TEXT = worker_schemas.MAX_LESSON      # 200
ORIGIN = "migrated:v1"
START_IMPORTANCE = 2                      # 3.7: new lessons start trial, importance 2
BANK = HERE.parents[1] / "evalloop" / "bank"
REASONS = ("too_long", "heldout", "personal", "invalid")
TEACHER_MAY_REWRITE = ("too_long",)       # held-out and personal ones never go to the teacher

# v1 task types (agent_hub.TEMPLATES) -> lesson.v2 kind
KIND_OF = {"coding": "code", "code_part": "code", "shell": "code", "multistep": "code",
           "research": "research", "research_part": "research", "summary_part": "research",
           "extract_part": "research", "reasoning": "reason", "chat_part": "reason", "check": "check"}
DEFAULT_KIND = "code"

SCHEMA = """
CREATE TABLE IF NOT EXISTS lessons_v2 (id TEXT PRIMARY KEY, kind TEXT, family TEXT, state TEXT, norm TEXT,
  doc TEXT NOT NULL, UNIQUE (kind, family, norm));
CREATE TABLE IF NOT EXISTS lessons_v2_meta (k TEXT PRIMARY KEY, v);
CREATE TABLE IF NOT EXISTS lesson_v1_map (hid TEXT PRIMARY KEY, outcome TEXT NOT NULL, v2_id TEXT, reason TEXT);
CREATE TABLE IF NOT EXISTS lesson_v1_archive (src TEXT NOT NULL, hid TEXT NOT NULL, row TEXT NOT NULL,
  outcome TEXT NOT NULL, v2_id TEXT, reason TEXT, at TEXT, PRIMARY KEY (src, hid));
"""


def norm(text: str) -> str:
    """Case, spacing and punctuation don't make a different lesson (workmem.item_id's rule, whole text)."""
    return re.sub(r"[^a-z0-9]+", " ", str(text).lower()).strip()


def _day(ts) -> str:
    try:
        t = float(ts or 0)
    except (TypeError, ValueError):
        t = 0
    d = _dt.datetime.fromtimestamp(t, _dt.timezone.utc).date() if t > 0 else _dt.date.today()
    return d.isoformat()


# ---------------------------------------------------------------- reading v1 (read-only)

def read_v1(path) -> list[dict]:
    """Every kind='lesson' item in a v1 work-memory file, with its base state, scope, source and family counts.
    Opened read-only: the file is never changed (workmem.WorkMemory would, for an old layout)."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(str(p))
    db = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
    try:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
        if "work_memory" not in tables:
            return []
        cols = [r[1] for r in db.execute("PRAGMA table_info(work_memory)")]
        rows = [dict(zip(cols, r)) for r in db.execute(
            "SELECT " + ", ".join(cols) + " FROM work_memory WHERE kind='lesson' ORDER BY rowid")]
        state = {}
        if "work_memory_state" in tables:
            state = {h: {"state": s, "scope": sc, "source": so} for h, s, sc, so in db.execute(
                "SELECT hid, state, scope, source FROM work_memory_state")}
        fams: dict = {}
        if "work_memory_family" in tables:
            for h, f, u, hp, hu in db.execute("SELECT hid, family, uses, helped, hurt FROM work_memory_family"):
                fams.setdefault(h, {})[f] = {"uses": u, "helped": hp, "hurt": hu}
        out = []
        for r in rows:
            r = {k: v for k, v in r.items() if k != "rowid"}
            r.update(state.get(r.get("hid"), {"state": "trial", "scope": "all", "source": ""}))
            r["families"] = fams.get(r.get("hid"), {})
            out.append(r)
        return out
    finally:
        db.close()


def task_record(db: sqlite3.Connection, evidence: str) -> dict | None:
    """The hub's own agent_tasks row named by a v1 evidence string "task N" (None when there is none)."""
    m = re.fullmatch(r"\s*task\s+(\d+)\s*", str(evidence or ""))
    if not m:
        return None
    try:
        cols = [r[1] for r in db.execute("PRAGMA table_info(agent_tasks)")]
        if not cols:
            return None
        r = db.execute("SELECT * FROM agent_tasks WHERE id=?", (int(m.group(1)),)).fetchone()
    except sqlite3.Error:
        return None
    return dict(zip(cols, r)) if r else None


def task_protected(guard, t: dict | None) -> bool:
    """Held-out or select by the hub's stored split or by the task's extra against the ids files (teacher's rule)."""
    if not t:
        return False
    if str(t.get("split") or "").lower() in ("heldout", "select"):
        return True
    try:
        ex = json.loads(t.get("extra") or "{}") if isinstance(t.get("extra"), str) else (t.get("extra") or {})
    except ValueError:
        ex = {}
    return bool(guard) and guard.protected(ex if isinstance(ex, dict) else {})


# ---------------------------------------------------------------- the move

def _family(row: dict) -> str:
    m = re.fullmatch(r"family:([a-z0-9]+)", str(row.get("scope") or ""))
    return m.group(1) if m else "all"


def _kind(row: dict) -> str:
    return KIND_OF.get(str(row.get("ttype") or ""), DEFAULT_KIND)


def _reason(row: dict, guard, names, task) -> str | None:
    """Why a v1 lesson is archived as retired instead of moved (None: it moves)."""
    text, topic = str(row.get("text") or ""), str(row.get("topic") or "")
    if guard is not None and (guard.leaks(text) or guard.leaks(topic)):
        return "heldout"
    if task_protected(guard, task):
        return "heldout"
    import privacy
    probe = {"text": text, "topic": topic, "evidence": str(row.get("evidence") or ""),
             "source": str(row.get("source") or "")}
    if privacy.screen(probe, names) is not None:
        return "personal"
    if len(text) > MAX_TEXT:
        return "too_long"
    return None


def _next_id(db) -> str:
    r = db.execute("SELECT v FROM lessons_v2_meta WHERE k='next'").fetchone()
    n = int(r[0]) if r else 1
    while db.execute("SELECT 1 FROM lessons_v2 WHERE id=?", (f"L-{n:04d}",)).fetchone():
        n += 1
    db.execute("INSERT OR REPLACE INTO lessons_v2_meta VALUES ('next', ?)", (n + 1,))
    return f"L-{n:04d}"


def lesson_doc(row: dict, lid: str) -> dict:
    return {"schema": "lesson.v2", "id": lid, "kind": _kind(row), "family": _family(row),
            "text": str(row["text"]), "origin": ORIGIN, "evidence_tainted": False,
            "importance": START_IMPORTANCE, "helped": 0, "hurt": 0, "state": "trial", "version": 2,
            "created": _day(row.get("created")), "edited": None, "heldout_gain": None}


def ensure(db: sqlite3.Connection) -> None:
    for stmt in SCHEMA.split(";"):     # one at a time: executescript would commit an open (dry) transaction
        if stmt.strip():
            db.execute(stmt)


def migrate(pool_db: sqlite3.Connection, sources, guard=None, names=None, dry: bool = False, today=None) -> dict:
    """Move v1 lessons from `sources` [(label, path), ...] into pool_db's lessons_v2 and archive every original.
    guard: split.heldout.Guard (None: no held-out check; the CLI always passes one). names: deny-list names (None:
    privacy.deny_names()). dry: same work, rolled back. -> report with counts and the problems verify() finds."""
    if names is None:
        import privacy
        names = privacy.deny_names()
    at = (today or _dt.date.today()).isoformat()
    rep = {"dry": dry, "sources": {}, "moved": 0, "retired": {}, "merged": 0, "already": 0, "seen": 0}
    pool_db.isolation_level = None
    pool_db.execute("BEGIN IMMEDIATE")
    try:
        ensure(pool_db)
        for label, path in sources:
            rows = read_v1(path)
            rep["sources"][label] = len(rows)
            for row in rows:
                rep["seen"] += 1
                hid = str(row.get("hid") or "")
                if pool_db.execute("SELECT 1 FROM lesson_v1_archive WHERE src=? AND hid=?", (label, hid)).fetchone():
                    rep["already"] += 1
                    continue
                m = pool_db.execute("SELECT outcome, v2_id, reason FROM lesson_v1_map WHERE hid=?", (hid,)).fetchone()
                if m:                                   # the same v1 lesson from another source: one v2 lesson
                    outcome, lid, reason = m
                    rep["merged"] += 1
                else:
                    reason = _reason(row, guard, names, task_record(pool_db, row.get("evidence")))
                    lid = None
                    if reason is None:
                        doc = lesson_doc(row, "L-0000")
                        same = pool_db.execute("SELECT id FROM lessons_v2 WHERE kind=? AND family=? AND norm=?",
                                               (doc["kind"], doc["family"], norm(doc["text"]))).fetchone()
                        if same:                        # the same text under another v1 id
                            lid = same[0]
                            rep["merged"] += 1
                        else:
                            doc["id"] = lid = _next_id(pool_db)
                            errs = worker_schemas.check(doc)
                            if errs:
                                reason, lid = "invalid", None
                            else:
                                pool_db.execute("INSERT INTO lessons_v2 VALUES (?,?,?,?,?,?)",
                                                (lid, doc["kind"], doc["family"], "trial", norm(doc["text"]),
                                                 json.dumps(doc, ensure_ascii=False)))
                                rep["moved"] += 1
                    outcome = "migrated" if reason is None else "retired"
                    if reason:
                        rep["retired"][reason] = rep["retired"].get(reason, 0) + 1
                    pool_db.execute("INSERT INTO lesson_v1_map VALUES (?,?,?,?)", (hid, outcome, lid, reason))
                pool_db.execute("INSERT INTO lesson_v1_archive VALUES (?,?,?,?,?,?,?)",
                                (label, hid, json.dumps(row, ensure_ascii=False, sort_keys=True, default=str),
                                 outcome, lid, reason, at))
        rep["problems"] = verify(pool_db)
        rep["pool"] = counts(pool_db)
        pool_db.execute("ROLLBACK" if dry or rep["problems"] else "COMMIT")
        if rep["problems"] and not dry:
            rep["rolled_back"] = True
    except BaseException:
        pool_db.execute("ROLLBACK")
        raise
    return rep


# ---------------------------------------------------------------- checks

def verify(db: sqlite3.Connection) -> list[str]:
    """The count and id check: every archived original has exactly one outcome for its v1 id; a migrated one points
    at an existing v2 lesson; a retired one has a known reason and no v2 lesson; every migrated v2 lesson is reached
    from the archive and is valid lesson.v2; no two v2 lessons hold the same text for the same kind and family."""
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
    if "lesson_v1_archive" not in tables:
        return []
    probs = []
    for (hid,) in db.execute("SELECT DISTINCT hid FROM lesson_v1_archive WHERE hid NOT IN "
                             "(SELECT hid FROM lesson_v1_map)"):
        probs.append(f"v1 {hid}: archived but has no outcome")
    for (hid,) in db.execute("SELECT hid FROM lesson_v1_map WHERE hid NOT IN (SELECT hid FROM lesson_v1_archive)"):
        probs.append(f"v1 {hid}: an outcome but no archived original")
    for src, hid, out, lid, why in db.execute(
            "SELECT a.src, a.hid, a.outcome, a.v2_id, a.reason FROM lesson_v1_archive a JOIN lesson_v1_map m "
            "ON a.hid=m.hid WHERE a.outcome<>m.outcome OR IFNULL(a.v2_id,'')<>IFNULL(m.v2_id,'')"):
        probs.append(f"v1 {hid} ({src}): archive and map disagree")
    for hid, out, lid, why in db.execute("SELECT hid, outcome, v2_id, reason FROM lesson_v1_map"):
        if out == "migrated":
            if not lid or not db.execute("SELECT 1 FROM lessons_v2 WHERE id=?", (lid,)).fetchone():
                probs.append(f"v1 {hid}: migrated to {lid}, which is missing")
        elif out == "retired":
            if why not in REASONS or lid:
                probs.append(f"v1 {hid}: retired without a known reason or with a v2 id")
        else:
            probs.append(f"v1 {hid}: unknown outcome {out!r}")
    for lid, doc in db.execute("SELECT id, doc FROM lessons_v2"):
        d = json.loads(doc)
        if d.get("origin") != ORIGIN:
            continue
        if d.get("id") != lid:
            probs.append(f"{lid}: its record names {d.get('id')}")
        if not db.execute("SELECT 1 FROM lesson_v1_map WHERE v2_id=?", (lid,)).fetchone():
            probs.append(f"{lid}: migrated but no v1 original points at it")
        probs += [f"{lid}: {e}" for e in worker_schemas.check(d)]
    for k, f, n, c in db.execute("SELECT kind, family, norm, COUNT(*) FROM lessons_v2 GROUP BY kind, family, norm "
                                 "HAVING COUNT(*) > 1"):
        probs.append(f"{c} v2 lessons with the same text ({k}, {f})")
    return probs


def counts(db: sqlite3.Connection) -> dict:
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
    if "lesson_v1_archive" not in tables:
        return {"v1_ids": 0, "archived": 0, "v2": 0, "v2_states": {}, "retired": {}}
    one = lambda q: db.execute(q).fetchone()[0]  # noqa: E731
    return {"v1_ids": one("SELECT COUNT(*) FROM lesson_v1_map"),
            "archived": one("SELECT COUNT(*) FROM lesson_v1_archive"),
            "v2": one("SELECT COUNT(*) FROM lessons_v2"),
            "v2_states": dict(db.execute("SELECT state, COUNT(*) FROM lessons_v2 GROUP BY state").fetchall()),
            "retired": dict(db.execute("SELECT reason, COUNT(*) FROM lesson_v1_map WHERE outcome='retired' "
                                       "GROUP BY reason").fetchall())}


def lessons(db: sqlite3.Connection, state: str | None = None) -> list[dict]:
    """The v2 records (read-only view for later steps and tests)."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='lessons_v2'").fetchone():
        return []
    q, a = "SELECT doc FROM lessons_v2", ()
    if state:
        q, a = q + " WHERE state=?", (state,)
    return [json.loads(d) for (d,) in db.execute(q + " ORDER BY id", a)]


def to_rewrite(db: sqlite3.Connection) -> list[dict]:
    """Archived originals retired only for length: the teacher's rewrite list (step 18). Held-out and personal ones
    are never listed."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='lesson_v1_map'").fetchone():
        return []
    marks = ",".join("?" * len(TEACHER_MAY_REWRITE))
    rows = db.execute(f"SELECT m.hid, MIN(a.row) FROM lesson_v1_map m JOIN lesson_v1_archive a ON a.hid=m.hid "
                      f"WHERE m.outcome='retired' AND m.reason IN ({marks}) GROUP BY m.hid ORDER BY m.hid",
                      TEACHER_MAY_REWRITE).fetchall()
    return [dict(json.loads(r), hid=h) for h, r in rows]


# ---------------------------------------------------------------- command line

def _pool_path(arg) -> Path:
    return Path(arg or os.environ.get("GEEG_SWARM_DB") or Path(os.environ.get("GEEG_ROOT", r"C:\Geeg")) / "swarm.db")


def main(argv=None, guard=None, names=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="lessonpool.py", description="lesson pool v1 -> lesson.v2 (design step 6)")
    ap.add_argument("cmd", choices=("migrate", "verify", "status"))
    ap.add_argument("--pool", help="the coordinator's database (default GEEG_SWARM_DB or C:\\Geeg\\swarm.db)")
    ap.add_argument("--phone", action="append", default=[], metavar="NAME=PATH",
                    help="a copy of a phone's work_memory.db (repeat per phone)")
    ap.add_argument("--no-pool", action="store_true", help="do not read the shared pool's v1 lessons this run")
    ap.add_argument("--dry", action="store_true", help="report what would happen; write nothing")
    a = ap.parse_args(argv)
    pool = _pool_path(a.pool)
    if a.cmd != "migrate" and not pool.exists():
        print(json.dumps({"error": f"no database at {pool}"}))
        return 1
    if a.cmd == "migrate":
        sources = [] if a.no_pool else [("pool", pool)]
        for spec in a.phone:
            name, _, path = spec.partition("=")
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,20}", name) or not path:
                print(json.dumps({"error": f"--phone wants NAME=PATH, got {spec!r}"}))
                return 2
            sources.append((f"phone:{name}", Path(path)))
        if a.dry and not pool.exists():
            print(json.dumps({"error": f"no database at {pool}"}))
            return 1
        if guard is None:
            from split import heldout
            guard = heldout.Guard(BANK)
        db = sqlite3.connect(str(pool))
        try:
            rep = migrate(db, sources, guard=guard, names=names, dry=a.dry)
        except FileNotFoundError as e:
            print(json.dumps({"error": f"no file at {e}"}))
            return 1
        finally:
            db.close()
        print(json.dumps(rep, indent=2))
        return 1 if rep["problems"] else 0
    db = sqlite3.connect(f"file:{pool.as_posix()}?mode=ro", uri=True)
    try:
        if a.cmd == "verify":
            probs = verify(db)
            print(json.dumps({"problems": probs, **counts(db)}, indent=2))
            return 1 if probs else 0
        print(json.dumps({**counts(db), "to_rewrite": len(to_rewrite(db))}, indent=2))
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
