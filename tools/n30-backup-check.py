"""Checks an N30 backup made by n30-backup.ps1 and prints a short report.

Usage: py -I n30-backup-check.py <backup folder>
Extracts the private-data tar to a temp folder (for a changed-files backup, every tar of its chain,
oldest first, deleting what each DELETED.txt lists: the data as a restore would leave it), runs PRAGMA integrity_check on every database,
counts rows per table and chat lines, and reads which Settings switches are on.
"""
import sqlite3
import sys
import tarfile
import tempfile
from pathlib import Path

folder = Path(sys.argv[1])
out = []
ok = True
with tempfile.TemporaryDirectory() as tmp:
    chain = [folder]
    while (chain[0] / "BASE.txt").exists():
        base = folder.parent / (chain[0] / "BASE.txt").read_text(encoding="utf-8-sig").strip()
        if not (base / "app-data.tar").exists() or base in chain:
            print(f"base backup missing: {base}\nCHECK FAILED")
            sys.exit(1)
        chain.insert(0, base)
    root = Path(tmp)
    names = []
    for part in chain:
        with tarfile.open(part / "app-data.tar") as tar:
            names = tar.getnames()
            tar.extractall(tmp, filter="data")
        deleted = part / "DELETED.txt"
        if deleted.exists():
            for line in deleted.read_text(encoding="utf-8-sig").splitlines():
                if line.strip() and ".." not in line:
                    (root / line.strip()).unlink(missing_ok=True)
    out.append(f"tar entries: {len(names)}" + (f" (chain of {len(chain)}: {', '.join(p.name for p in chain)})" if len(chain) > 1 else ""))
    for db in sorted(root.rglob("*.db")):
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        check = con.execute("PRAGMA integrity_check").fetchone()[0]
        ok &= check == "ok"
        tables = [r[0] for r in con.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%' and name != 'android_metadata'")]
        counts = ", ".join(f"{t}={con.execute(f'select count(*) from \"{t}\"').fetchone()[0]}" for t in tables)
        out.append(f"{db.name}: integrity {check}; rows: {counts}")
        con.close()
    for jsonl in root.rglob("conversation.jsonl"):
        lines = [l for l in jsonl.read_text(encoding="utf-8").splitlines() if l.strip()]
        chats = len({l.split('"c":')[1].split(",")[0] for l in lines if '"c":' in l})
        out.append(f"chat messages: {len(lines)} in {chats} chats")
    for name in ("routines.tsv", "tool_log.tsv"):
        for f in root.rglob(name):
            out.append(f"{name}: {sum(1 for _ in f.open(encoding='utf-8'))} lines")
    projects = list(root.rglob("files/projects"))
    if projects:
        out.append(f"files/projects: {sum(1 for p in projects[0].rglob('*') if p.is_file())} files")
    # DataStore preferences: key names followed by a boolean value (field 2, varint).
    for pb in root.rglob("*.preferences_pb"):
        data = pb.read_bytes()
        on = []
        i = 0
        while True:
            i = data.find(b"\n", i)
            if i < 0 or i + 2 >= len(data):
                break
            n = data[i + 1]
            key = data[i + 2:i + 2 + n]
            tail = data[i + 2 + n:i + 2 + n + 4]
            if key.isascii() and key.replace(b"_", b"").isalnum() and tail[:3] == b"\x12\x02\x08":
                on.append(f"{key.decode()}={'on' if tail[3] else 'off'}")
            i += 1
        if on:
            out.append(f"{pb.name}: " + ", ".join(on))
out.append("CHECK " + ("OK" if ok else "FAILED"))
print("\n".join(out))
sys.exit(0 if ok else 1)
