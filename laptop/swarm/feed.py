"""Each swarm phone as a thread in the laptop app (cfg, 10:07Z): live lines from test runs, and steering between cases.

    f = Feed("eval", "20261216-01")
    f.line("P1", "start", of=36, model="...")
    f.line("P1", "case", case="chat-d01", text="hi")
    f.line("P1", "answer", case="chat-d01", text=got, ok=True, ms=1500, n=1, of=36)
    f.ask("P1")  -> {} | {"stop": True} | {"skip": "<case>"}
    f.done("P1")  (always, also on a stopped or failed run)

POST http://127.0.0.1:8770/devices/<id>/feed {"lines": [...]}, GET .../feed/ask?run=; the laptop app token from
C:\\Geeg\\laptop.json (never printed). Every text passes privacy.gate first; a trip posts nothing. Posting is batched
on a background thread with a 2 s timeout and never fails or slows a run.
"""
from __future__ import annotations

import json
import os
import queue
import sys
import threading
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
BASE = os.environ.get("GEEG_FEED_URL", "http://127.0.0.1:8770")
CONF = Path(os.environ.get("GEEG_ROOT", r"C:\Geeg")) / "laptop.json"
KEYS = ("source", "run", "kind", "case", "text", "n", "of", "ok", "ms", "model")


def token() -> str:
    try:
        return str(json.loads(CONF.read_text(encoding="utf-8")).get("swarm_token") or "")
    except (OSError, ValueError):
        return ""


def _http(method: str, url: str, body: dict | None, tok: str, timeout: float = 2.0):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, method=method,
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {tok}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


class Feed:
    def __init__(self, source: str, run: str, http=_http, tok: str | None = None, base: str = BASE):
        self.source, self.run, self.http, self.base = source, run, http, base
        self.tok = token() if tok is None else tok
        self.q: queue.Queue = queue.Queue()
        self.t = threading.Thread(target=self._send, daemon=True)
        self.t.start()

    def line(self, device: str, kind: str, **kw) -> None:
        """Queue one line; text through the privacy gate (a trip posts nothing)."""
        import privacy
        d = {"source": self.source, "run": self.run, "kind": kind}
        d.update({k: v for k, v in kw.items() if k in KEYS and v is not None})
        if "text" in d:
            d["text"] = str(d["text"])[:4000]
            if privacy.screen(d["text"]):
                return
        self.q.put((device, d))

    def done(self, device: str, **kw) -> None:
        self.line(device, "done", **kw)

    def _send(self) -> None:
        while True:
            item = self.q.get()
            if item is None:
                return
            batch = {item[0]: [item[1]]}
            while True:  # whatever else is waiting goes in the same post
                try:
                    nxt = self.q.get_nowait()
                except queue.Empty:
                    break
                if nxt is None:
                    self.q.put(None)
                    break
                batch.setdefault(nxt[0], []).append(nxt[1])
            for dev, lines in batch.items():
                try:
                    self.http("POST", f"{self.base}/devices/{dev}/feed", {"lines": lines}, self.tok)
                except Exception:  # noqa: BLE001  a feed problem never touches the run
                    pass

    def ask(self, device: str, run: str | None = None) -> dict:
        """Between cases: {} to carry on, {"stop": True}, or {"skip": "<case>"}. Errors mean carry on."""
        try:
            out = self.http("GET", f"{self.base}/devices/{device}/feed/ask?"
                            + urllib.parse.urlencode({"run": run or self.run}), None, self.tok)
            return out if isinstance(out, dict) else {}
        except Exception:  # noqa: BLE001
            return {}

    def close(self, wait: float = 3.0) -> None:
        self.q.put(None)
        self.t.join(wait)


class NoFeed:
    """Stands in where no feed is wanted (tests, dry runs)."""

    def line(self, *a, **k): pass
    def done(self, *a, **k): pass
    def ask(self, *a, **k): return {}
    def close(self, *a, **k): pass


def steer(feed, device: str, case_id: str, run: str | None = None, skips: set | None = None) -> str | None:
    """Ask between cases. -> "stop", "skip" (this case), or None to carry on. Skips said for later cases are
    kept in `skips` (the runner's own set) until their case comes up."""
    try:
        a = feed.ask(device, run) if run else feed.ask(device)
    except Exception:  # noqa: BLE001
        a = {}
    if a.get("stop"):
        return "stop"
    sk = a.get("skip")
    for x in (sk if isinstance(sk, list) else [sk] if sk else []):
        if skips is not None:
            skips.add(x)
        elif x == case_id:
            return "skip"
    if skips is not None and case_id in skips:
        skips.discard(case_id)
        return "skip"
    return None
