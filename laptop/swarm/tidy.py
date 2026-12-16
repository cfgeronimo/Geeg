"""Memory tidy on the laptop (cfg, Dec 16 13:33Z: "update, maintain, tidy up the memory base" before batch 2).

    python tidy.py            # dry run: says what it would change, by id and count, never the text
    python tidy.py --apply    # backs up mind.db and persona.json first, then changes them
    python tidy.py --n30 <copy of geeg_memory.db>   # the N30's v5 tidy as a dry run on a backup copy: counts only

What it does:
  - memory items in mind.db saved twice in the same category (lessons too; case and punctuation aside), the same
    rule as the N30's memory v5 tidy (MemoryTidy.repeats): a pinned copy or cfg's own copy is kept, then the oldest;
    the others are marked superseded, never deleted (shown on the Memory page, left out of answers and searches).
    Items synced from the N30 are left alone: the phone owns them, its own tidy marks them and the sync brings it.
  - persona.json: repeated lessons and user names dropped, and lessons that are also LESSON items in mind.db dropped
    from the persona (the memory bank is where lessons live on the laptop).
  - the playbook copy's sha256, to compare with the N30's.
Standard library only. Prints ids and counts only: lesson and memory texts can be personal.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def norm(text: str) -> str:
    """The N30's MemoryTidy.norm: lower case, every run of non-letters and non-digits one space."""
    return re.sub(r"[^\w]+|_+", " ", (text or "").lower()).strip()


def memory_dupes(db: sqlite3.Connection) -> list[dict]:
    """[{keep, drop: [ids], category}] for live items with the same words in the same category (phone items left out)."""
    synced = {r[0] for r in db.execute("SELECT mid FROM synced WHERE mid IS NOT NULL")} \
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='synced'").fetchone() else set()
    cols = {r[1] for r in db.execute("PRAGMA table_info(memory)")}
    sup = " AND superseded IS NULL" if "superseded" in cols else ""
    groups: dict[tuple, list] = {}
    for mid, cat, text, source, pinned, created in db.execute(
            f"SELECT id, category, text, source, pinned, COALESCE(created, updated, 0) FROM memory WHERE forgotten=0{sup}"):
        if mid in synced:
            continue
        groups.setdefault((cat, norm(text)), []).append((mid, source, pinned, created or 0))
    out = []
    for (cat, _), rows in groups.items():
        if len(rows) < 2:
            continue
        # pinned first, then cfg's own over a learned one, then the oldest (the N30 keeps the oldest too)
        rows.sort(key=lambda r: (-int(r[2] or 0), 0 if (r[1] or "cfg") == "cfg" else 1, r[3], r[0]))
        out.append({"category": cat, "keep": rows[0][0], "drop": [r[0] for r in rows[1:]]})
    return sorted(out, key=lambda g: (g["category"], g["keep"]))


def persona_tidy(persona: dict, lesson_texts: set) -> tuple[dict, dict]:
    """-> (tidied persona, counts). Order is kept; the first copy of a line stays."""
    p, n = dict(persona), {"lessons_repeated": 0, "lessons_in_memory": 0, "names_repeated": 0}
    seen, kept = set(), []
    for x in p.get("lessons") or []:
        k = norm(x)
        if k in seen:
            n["lessons_repeated"] += 1
        elif k in lesson_texts:
            n["lessons_in_memory"] += 1
        else:
            seen.add(k)
            kept.append(x)
    p["lessons"] = kept
    names, seen = [], set()
    for x in p.get("user_names") or []:
        if norm(x) in seen:
            n["names_repeated"] += 1
        else:
            seen.add(norm(x))
            names.append(x)
    if "user_names" in p:
        p["user_names"] = names
    return p, n


def sha(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def store_root() -> Path:
    import vault      # the same place the app keeps it
    return vault.default_root()


def mind_path(root: Path) -> Path:
    return root / "mind.db"      # laptop_app: Mind(vault.root)


def run(root: Path, apply: bool, now: float | None = None, log=print) -> dict:
    now = now or time.time()
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    report = {"memory": [], "persona": None, "playbook_sha256": sha(HERE / "mind-seed" / "playbook.md"), "applied": apply}
    mp = mind_path(root)
    lesson_texts: set = set()
    if mp.exists():
        db = sqlite3.connect(str(mp), isolation_level=None)
        try:
            report["memory"] = memory_dupes(db)
            lesson_texts = {norm(r[0]) for r in db.execute("SELECT text FROM memory WHERE forgotten=0 AND category='LESSON'")}
            drop = [i for g in report["memory"] for i in g["drop"]]
            if apply and drop:
                bak = mp.with_name(f"mind.db.bak-tidy-{stamp}")
                with sqlite3.connect(str(bak)) as b:
                    db.backup(b)
                if "superseded" not in {r[1] for r in db.execute("PRAGMA table_info(memory)")}:
                    db.execute("ALTER TABLE memory ADD COLUMN superseded REAL")
                db.execute(f"UPDATE memory SET superseded=? WHERE id IN ({','.join('?' * len(drop))})", (now, *drop))
                report["mind_backup"] = str(bak)
        finally:
            db.close()
    else:
        report["memory_error"] = f"no mind.db at {mp}"
    pp = root / "persona.json"
    if pp.exists():
        cur = json.loads(pp.read_text(encoding="utf-8"))
        new, counts = persona_tidy(cur, lesson_texts)
        report["persona"] = counts
        if apply and new != cur:
            bak = pp.with_name(f"persona.json.bak-tidy-{stamp}")
            bak.write_text(pp.read_text(encoding="utf-8"), encoding="utf-8")
            tmp = pp.with_suffix(".tmp")
            tmp.write_text(json.dumps(new, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, pp)
            report["persona_backup"] = str(bak)
    for g in report["memory"]:
        log(f"{g['category']}: keep #{g['keep']}, {'superseded' if apply else 'would supersede'} " + ", ".join(f"#{i}" for i in g["drop"]))
    log(f"memory: {sum(len(g['drop']) for g in report['memory'])} repeated items in {len(report['memory'])} groups")
    log(f"persona: {report['persona']}")
    log(f"playbook sha256: {report['playbook_sha256']}")
    return report


def n30_counts(path: Path) -> dict:
    """The N30's v5 tidy as a dry run on a backup copy, opened read-only: how many items, how many exact repeats it
    would mark superseded (per category), and how many are already superseded. Counts only."""
    db = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)
    try:
        cols = {r[1] for r in db.execute("PRAGMA table_info(memory)")}
        sup = "superseded" in cols
        rows = db.execute("SELECT id, category, text, source, at" + (", superseded" if sup else "") + " FROM memory").fetchall()
    finally:
        db.close()
    groups: dict[tuple, list] = {}
    for r in rows:
        groups.setdefault((r[1], norm(r[2])), []).append(r)
    per: dict[str, int] = {}
    for (cat, _), same in groups.items():
        if len(same) > 1:
            per[cat] = per.get(cat, 0) + len(same) - 1      # every copy but the one kept
    return {"items": len(rows), "repeats": sum(per.values()), "by_category": dict(sorted(per.items())),
            "already_superseded": sum(1 for r in rows if sup and r[5]), "schema_has_superseded": sup}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--root", help="Geeg storage (default D:\\Geeg or GEEG_STORE)")
    ap.add_argument("--n30", help="a copy of the N30's geeg_memory.db (from a backup): dry run of its v5 tidy, counts only")
    a = ap.parse_args(argv)
    if a.n30:
        print(json.dumps(n30_counts(Path(a.n30))))
        return 0
    run(Path(a.root) if a.root else store_root(), a.apply)
    return 0


if __name__ == "__main__":
    sys.exit(main())
