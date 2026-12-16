"""A training set from cfg's own old chats, for tuning a local model later (cfg, Dec 16: "Start on tuning with this data").

Reads the Claude and ChatGPT exports in D:\\Geeg\\imports and writes, on the laptop only:
  D:\\Geeg\\tuning\\<date>\\train.jsonl, val.jsonl   one chat example per line: {"messages": [{"role", "content"}, ...]}
  D:\\Geeg\\tuning\\<date>\\report.json              how many were kept and why the rest were dropped
Nothing is uploaded and no model is trained here. Secrets (keys, passwords, card and phone numbers, emails) are
blanked before a line is written. The split is by conversation, so the check set never shares a chat with the
training set.

  python tunedata.py [--imports D:\\Geeg\\imports] [--out D:\\Geeg\\tuning]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from pathlib import Path

import recall

MIN_USER, MAX_USER = 8, 6000          # characters
MIN_ANSWER, MAX_ANSWER = 20, 8000
VAL_SHARE = 0.05
SECRETS = [
    (re.compile(r"\b(sk|pk|rk|ghp|gho|ghs|xox[abp]|AKIA|AIza)[-_A-Za-z0-9]{16,}\b"), "[key]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}\b"), "[token]"),
    (re.compile(r"(?i)\b(password|passwd|pwd|secret|api[_ -]?key|token)\b(\s*[:=]\s*|\s+is\s+)\S{4,}"), r"\1\2[hidden]"),
    (re.compile(r"\b(?:\d[ -]?){13,19}\b"), "[number]"),
    (re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"), "[email]"),
    (re.compile(r"(?<!\d)(?:\+?\d{1,2}[ .-]?)?\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}(?!\d)"), "[phone]"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S), "[private key]"),
]
REFUSAL = re.compile(r"^\s*(i can(?:'|no)t (?:help|assist)|i'?m (?:sorry|unable)|as an ai\b|i (?:do not|don't) have (?:access|the ability))", re.I)


def scrub(text: str) -> tuple[str, int]:
    n = 0
    for pat, rep in SECRETS:
        text, k = pat.subn(rep, text)
        n += k
    return text, n


def examples(docs: list[dict]) -> tuple[list[dict], dict]:
    """Exchanges -> chat examples, with the reasons the others were left out."""
    out, why, seen = [], {"no_answer": 0, "too_short": 0, "too_long": 0, "refusal": 0, "duplicate": 0}, set()
    hidden = 0
    for d in docs:
        turns = d.get("turns") or []
        user = "\n\n".join(t for who, t in turns if who == "cfg").strip()
        answer = "\n\n".join(t for who, t in turns if who == "assistant").strip()
        if not user or not answer:
            why["no_answer"] += 1
            continue
        if len(user) < MIN_USER or len(answer) < MIN_ANSWER:
            why["too_short"] += 1
            continue
        if len(user) > MAX_USER or len(answer) > MAX_ANSWER:
            why["too_long"] += 1
            continue
        if REFUSAL.search(answer):
            why["refusal"] += 1
            continue
        key = hashlib.sha1((user + "\x00" + answer).encode("utf-8", "replace")).hexdigest()
        if key in seen:
            why["duplicate"] += 1
            continue
        seen.add(key)
        (user, a), (answer, b) = scrub(user), scrub(answer)
        hidden += a + b
        conv = d["ref"].rsplit("/", 1)[0]
        out.append({"conv": conv, "messages": [{"role": "user", "content": user}, {"role": "assistant", "content": answer}]})
    return out, dict(why, secrets_hidden=hidden)


def split(exs: list[dict], share: float = VAL_SHARE) -> tuple[list[dict], list[dict]]:
    """By conversation, decided by a hash of its id, so a rerun gives the same split."""
    train, val = [], []
    for e in exs:
        bucket = int(hashlib.sha1(e["conv"].encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
        (val if bucket < share else train).append(e)
    return train, val


def build(imports: str | Path, out_root: str | Path, stamp: str | None = None) -> dict:
    imports = Path(imports)
    docs, files = [], 0
    for name, _, read in recall.export_files(imports):
        got = recall.read_export(name, read())
        files += 1 if got else 0
        docs += got
    exs, why = examples(docs)
    train, val = split(exs)
    folder = Path(out_root) / (stamp or time.strftime("%Y%m%d-%H%M%S"))
    folder.mkdir(parents=True, exist_ok=True)
    for name, rows in (("train.jsonl", train), ("val.jsonl", val)):
        with open(folder / name, "w", encoding="utf-8") as f:
            for e in rows:
                f.write(json.dumps({"messages": e["messages"]}, ensure_ascii=False) + "\n")
    chars = sum(len(m["content"]) for e in exs for m in e["messages"])
    report = {"files": files, "exchanges": len(docs), "kept": len(exs), "train": len(train), "val": len(val),
              "conversations": len({e["conv"] for e in exs}), "tokens_about": chars // 4, "left_out": why, "folder": str(folder)}
    (folder / "report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--imports", default=r"D:\Geeg\imports")
    ap.add_argument("--out", default=r"D:\Geeg\tuning")
    a = ap.parse_args(argv)
    r = build(a.imports, a.out)
    print(json.dumps(r))          # numbers only: never the chats themselves
    return 0 if r["kept"] else 1


if __name__ == "__main__":
    sys.exit(main())
