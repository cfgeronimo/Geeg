"""Job parts with their context sent by fingerprint (finish plan 7.6; the swarm coordinator's POST /jobs).

A phone reads only 20 to 32 tokens a second, so text it has already read is not sent or read again. Context goes as
blocks; each block is named by the sha256 of its text. The first time a block travels with its text, after that
its fingerprint alone. The phone keeps the blocks and its llama-server keeps the prefix cached, because the order
never changes: playbook, task, work items sorted by fingerprint, and the part's own text last.

Only work text travels this way: the playbook section, the job's task, lessons about the kind of work. Never
cfg's memory, files or chats; the swarm side refuses a personal block with 422.
"""
from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.request

KINDS = ("code", "research", "summary", "extract", "chat")
ORDER = {"playbook": 0, "task": 1, "work_item": 2, "file": 3}


def normalise(text: str) -> str:
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in text.split("\n")).rstrip()


def fingerprint(text: str) -> str:
    return hashlib.sha256(normalise(text).encode("utf-8")).hexdigest()


def block(kind: str, text: str) -> dict:
    assert kind in ORDER
    t = normalise(text)
    return {"h": hashlib.sha256(t.encode("utf-8")).hexdigest(), "kind": kind, "text": t}


def ordered(blocks: list[dict]) -> list[dict]:
    """playbook, task, then work items (and files) sorted by fingerprint; one block per fingerprint."""
    seen, out = set(), []
    for b in sorted(blocks, key=lambda b: (ORDER.get(b["kind"], 9), b["h"] if b["kind"] in ("work_item", "file") else "")):
        if b["h"] not in seen and b["text"]:
            seen.add(b["h"])
            out.append(b)
    return out


def http_post(url: str, token: str, body: dict, timeout: float) -> tuple[int, dict]:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + token})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}


class Sender:
    def __init__(self, url: str, token: str, post=http_post):
        self.url, self.token, self.post = url.rstrip("/"), token, post
        self.sent: dict[str, set] = {}       # worker (or "" for "any") -> fingerprints believed held there
        self.bytes_sent = self.bytes_referenced = 0

    def send(self, kind: str, text: str, blocks: list[dict], worker: str | None = None, max_tokens: int = 600,
             wait: bool = True, timeout: float = 600, lane: str = "real") -> dict:
        """-> the coordinator's reply plus "status". A block the phone turns out not to hold is sent again, once."""
        assert kind in KINDS
        blocks = ordered(blocks)
        held = self.sent.setdefault(worker or "", set())
        missing: set = set()
        for attempt in (0, 1):
            ctx = [{"h": b["h"]} if b["h"] in held and b["h"] not in missing else b for b in blocks]
            body = {"kind": kind, "text": text, "context": ctx, "max_tokens": max_tokens, "lane": lane, "wait": wait, "timeout": timeout,
                    **({"worker": worker} if worker else {})}
            status, out = self.post(self.url + "/jobs", self.token, body, timeout + 30)
            if status == 409 and attempt == 0 and isinstance(out.get("missing"), list):
                missing = set(out["missing"])
                held -= missing
                continue
            break
        if status == 200:
            held.update(b["h"] for b in blocks)
            self.bytes_sent += int(out.get("bytes_sent") or 0)
            self.bytes_referenced += int(out.get("bytes_referenced") or 0)
        return dict(out, status=status)

    def outcome(self, job_id, passed: bool) -> bool:
        """Tells the coordinator whether a part's result was accepted, once per job: it credits the work-memory
        notes that part carried with a win or a miss."""
        try:
            status, _ = self.post(f"{self.url}/jobs/{job_id}/outcome", self.token, {"passed": bool(passed)}, 15)
        except (OSError, ValueError):
            return False
        return status == 200

    def resent_share(self) -> float | None:
        """Of all context bytes the parts used, the share that had to travel (the bar: under 20% on a job's later parts)."""
        total = self.bytes_sent + self.bytes_referenced
        return round(self.bytes_sent / total, 3) if total else None
