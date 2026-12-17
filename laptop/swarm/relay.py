"""Free cloud models as extra workers (cfg, 2026-12-16).

Any hosted model with an OpenAI-compatible API (Groq, OpenRouter's free models, Cerebras, Gemini's
compatible endpoint, ...) can be attached with a free key. Each one becomes a worker named C1, C2, ...
so everything the app already does with workers works for it: the chat's model list, the Workers page
(status, log, hold, direct chat), the side-by-side test and the learner.

How: for each provider the app runs a tiny relay on 127.0.0.1 that looks like llama-server (/health,
/props, /v1/chat/completions) and forwards to the provider with the key. Keys stay in keys.json on the
laptop. Each provider has a daily request cap, counted here, so a free allowance is never overrun.

A new provider starts ON HOLD: it answers only when cfg picks it. "Use automatically" releases it to the
router. These models are not uncensored, and what is sent to them leaves the laptop.
"""
from __future__ import annotations

import json
import secrets
import threading
import time
import tokenlog
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE_PORT = 18201
MAX = 8
DROP = ("chat_template_kwargs", "cache_prompt", "kind", "job", "avoid", "biggest", "min_b", "test_run", "source")
PRESETS = [   # starting points; cfg can edit the model. Limits as listed in docs/LAPTOP_APP.md (check the provider's page)
    # Groq free: 10 requests/min, 100/day, 8K tokens/min per model, so a small window keeps one prompt under the minute limit
    {"label": "Groq", "url": "https://api.groq.com/openai/v1", "model": "openai/gpt-oss-120b", "daily": 95, "ctx": 6000},
    {"label": "OpenRouter (free models)", "url": "https://openrouter.ai/api/v1",
     "model": "nvidia/nemotron-3-ultra-550b-a55b:free", "daily": 45, "ctx": 32768},
    # Google reads and trains on free-tier prompts
    {"label": "Google Gemini", "url": "https://generativelanguage.googleapis.com/v1beta/openai",
     "model": "gemini-3.5-flash-lite", "daily": 450, "ctx": 32768},
]


def day() -> str:
    return time.strftime("%Y-%m-%d")


class Relays:
    def __init__(self, keyfile: str | Path, store=None, hold=None, opener=urllib.request.urlopen, serve: bool = True,
                 base_port: int = BASE_PORT):
        self.base_port = base_port
        self.keyfile, self.store, self.hold, self.opener, self.serve = Path(keyfile), store, hold, opener, serve
        self.lock = threading.Lock()
        self.servers: dict[str, ThreadingHTTPServer] = {}
        self.tokens: dict[str, str] = {}
        self.usage_file = self.keyfile.with_name("relay-usage.json")
        self.blocked: dict[str, float] = {}     # provider said "limit reached": no calls until this time
        self.remaining: dict[str, int] = {}     # the provider's own count of requests left today, when it sends one

    # ----- storage -----
    def _keys(self) -> dict:
        try:
            return json.loads(self.keyfile.read_text())
        except (OSError, ValueError):
            return {}

    def _all(self) -> list[dict]:
        return list(self._keys().get("providers") or [])

    def _write(self, provs: list[dict]):
        k = self._keys()
        k["providers"] = provs
        self.keyfile.parent.mkdir(parents=True, exist_ok=True)
        self.keyfile.write_text(json.dumps(k))

    def get(self, pid: str) -> dict | None:
        return next((p for p in self._all() if p["id"] == pid), None)

    def used(self, pid: str) -> int:
        try:
            u = json.loads(self.usage_file.read_text())
        except (OSError, ValueError):
            u = {}
        return int((u.get(day()) or {}).get(pid, 0))

    def _count(self, pid: str):
        with self.lock:
            try:
                u = json.loads(self.usage_file.read_text())
            except (OSError, ValueError):
                u = {}
            d = {day(): u.get(day()) or {}}          # keep today only
            d[day()][pid] = int(d[day()].get(pid, 0)) + 1
            self.usage_file.write_text(json.dumps(d))

    def list(self) -> list[dict]:
        return [{"id": p["id"], "label": p["label"], "url": p["url"], "model": p["model"], "daily": p["daily"],
                 "ctx": p.get("ctx", 32768), "key_set": bool(p.get("key")),
                 "key_end": p["key"][-4:] if len(p.get("key", "")) > 12 else "", "used_today": self.used(p["id"]),
                 "left_today": self.left(p), "paused_s": max(0, round(self.blocked.get(p["id"], 0) - time.time()))}
                for p in self._all()]

    def left(self, p: dict) -> int:
        n = p["daily"] - self.used(p["id"])
        if p["id"] in self.remaining:
            n = min(n, self.remaining[p["id"]])
        return max(0, n)

    def usable(self, pid: str) -> bool:
        p = self.get(pid)
        return bool(p and p.get("key") and self.left(p) > 0 and time.time() >= self.blocked.get(pid, 0))

    def _note_headers(self, pid: str, headers, limited: bool = False):
        """Trust the provider's own numbers over ours: requests left today, and how long to wait after a 429."""
        try:
            left = headers.get("x-ratelimit-remaining-requests")
            if left is not None:
                self.remaining[pid] = int(float(left))
        except (ValueError, TypeError, AttributeError):
            pass
        if limited:
            try:
                wait = float(headers.get("retry-after") or 0)
            except (ValueError, TypeError, AttributeError):
                wait = 0
            self.blocked[pid] = time.time() + (wait if wait > 0 else 900)

    def migrate(self):
        """Presets that were wrong when cfg first attached one (Groq's free limit is 100 a day, not 1,000)."""
        provs, changed = self._all(), False
        for p in provs:
            if "api.groq.com" in p.get("url", "") and p.get("daily", 0) > 95:
                p.update(daily=95, ctx=6000)
                changed = True
        if changed:
            self._write(provs)

    # ----- add / change / remove -----
    def save(self, b: dict) -> dict:
        provs = self._all()
        cur = next((p for p in provs if p["id"] == b.get("id")), None)
        url = str(b.get("url") or (cur or {}).get("url") or "").strip().rstrip("/")
        model = str(b.get("model") or (cur or {}).get("model") or "").strip()
        if not url.startswith("https://"):
            raise ValueError("the address must start with https://")
        if not model:
            raise ValueError("a model name is needed")
        new = cur is None
        if new:
            if len(provs) >= MAX:
                raise ValueError(f"at most {MAX} cloud models")
            used = {p["id"] for p in provs}
            cur = {"id": next(f"C{i}" for i in range(1, MAX + 1) if f"C{i}" not in used), "key": ""}
            provs.append(cur)
        cur.update(url=url, model=model, label=str(b.get("label") or cur.get("label") or "Cloud model")[:40],
                   daily=max(1, min(100000, int(b.get("daily") or cur.get("daily") or 50))),
                   ctx=max(2048, min(1000000, int(b.get("ctx") or cur.get("ctx") or next(
                       (x.get("ctx") for x in PRESETS if x["url"] == url), None) or 32768))))
        if isinstance(b.get("key"), str) and b["key"].strip():
            cur["key"] = b["key"].strip()
        self._write(provs)
        self._attach(cur)
        if new and self.hold:
            self.hold(cur["id"], True)        # only when cfg picks it, until "Use automatically"
        return next(p for p in self.list() if p["id"] == cur["id"])

    def remove(self, pid: str) -> bool:
        provs = self._all()
        if not any(p["id"] == pid for p in provs):
            return False
        self._write([p for p in provs if p["id"] != pid])
        srv = self.servers.pop(pid, None)
        if srv:
            threading.Thread(target=srv.shutdown, daemon=True).start()
        if self.store:
            with self.store.lock:
                self.store.db.execute("DELETE FROM workers WHERE id=?", (pid,))
        if self.hold:
            self.hold(pid, False)
        return True

    def start(self):
        self.migrate()
        for p in self._all():
            self._attach(p)

    def _attach(self, p: dict):
        pid = p["id"]
        port = self.base_port + int(pid[1:]) - 1
        tok = self.tokens.setdefault(pid, secrets.token_urlsafe(24))
        if self.serve and pid not in self.servers:
            try:
                srv = ThreadingHTTPServer(("127.0.0.1", port), self._handler(pid))
            except OSError as e:
                print(f"cloud model {pid}: port {port} is taken: {e}", flush=True)
                return
            self.servers[pid] = srv
            threading.Thread(target=srv.serve_forever, daemon=True).start()
        if self.store:
            self.store.upsert_worker({"id": pid, "serial": None, "ip": "127.0.0.1", "port": port, "token": tok,
                                      "ram_gb": 0, "model": f"{p['label']}: {p['model']}".replace("/", " ")})

    # ----- forwarding -----
    def forward(self, pid: str, body: dict, timeout: float = 300):
        """Returns (status, headers, body-bytes-or-response). A streaming reply comes back as the open response."""
        p = self.get(pid)
        if not p or not p.get("key"):
            return 503, {}, json.dumps({"error": {"message": "this cloud model has no key yet"}}).encode()
        if time.time() < self.blocked.get(pid, 0):
            mins = max(1, round((self.blocked[pid] - time.time()) / 60))
            return 429, {}, json.dumps({"error": {"message": f"{p['label']} says its limit is reached; trying again in {mins} min"}}).encode()
        if self.left(p) <= 0:
            return 429, {}, json.dumps({"error": {"message": f"today's cap of {p['daily']} requests for {p['label']} is used up"}}).encode()
        out = {k: v for k, v in body.items() if k not in DROP}
        out["model"] = p["model"]
        # hosted models often reason before they answer and that counts against max_tokens:
        # leave room, or short requests come back empty
        if out.get("max_tokens"):
            out["max_tokens"] = int(out["max_tokens"]) + int(p.get("headroom", 1000))
        req = urllib.request.Request(p["url"] + "/chat/completions", data=json.dumps(out).encode(), method="POST",
                                     headers={"Authorization": f"Bearer {p['key']}", "Content-Type": "application/json",
                                              "User-Agent": "geeg-laptop"})
        self._count(pid)
        t0 = time.time()
        try:
            r = self.opener(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            self._note_headers(pid, e.headers, limited=e.code == 429)
            try:
                err = json.loads(e.read()).get("error")
                msg = err.get("message") if isinstance(err, dict) else str(err)
            except (OSError, ValueError, AttributeError):
                msg = ""
            return e.code, {}, json.dumps({"error": {"message": f"{p['label']}: {msg or 'error ' + str(e.code)}"[:300]}}).encode()
        except (OSError, ValueError) as e:
            return 502, {}, json.dumps({"error": {"message": f"{p['label']} could not be reached: {str(e)[:160]}"}}).encode()
        self._note_headers(pid, getattr(r, "headers", None))
        if out.get("stream"):
            return 200, {"Content-Type": "text/event-stream"}, r
        with r:
            data = json.loads(r.read())
        secs = max(time.time() - t0, 0.001)
        toks = (data.get("usage") or {}).get("completion_tokens")
        tokenlog.from_usage(pid, data.get("usage"), data.get("model"), secs)
        data.setdefault("timings", {"predicted_per_second": round(toks / secs, 1) if toks else None, "prompt_per_second": None})
        return 200, {"Content-Type": "application/json"}, json.dumps(data).encode()

    def test(self, pid: str) -> dict:
        code, _, data = self.forward(pid, {"messages": [{"role": "user", "content": "Reply with the single word: ready"}],
                                           "max_tokens": 20}, timeout=60)
        try:
            d = json.loads(data)
        except (ValueError, TypeError):
            d = {}
        if code != 200:
            return {"ok": False, "error": (d.get("error") or {}).get("message") or f"error {code}"}
        return {"ok": True, "text": (d["choices"][0]["message"].get("content") or "").strip()[:200]}

    def _handler(self, pid: str):
        relays = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *a):
                pass

            def _send(self, code, obj):
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _ok(self) -> bool:
                if self.headers.get("Authorization") == f"Bearer {relays.tokens.get(pid)}":
                    return True
                self._send(401, {"error": {"message": "unauthorized"}})
                return False

            def do_GET(self):
                path = self.path.split("?")[0]
                p = relays.get(pid)
                if path == "/health":      # used up or paused shows as "off", so the router leaves it alone
                    ok = relays.usable(pid)
                    why = "ok" if ok else "no key" if not (p and p.get("key")) else "limit reached for now"
                    return self._send(200 if ok else 503, {"status": why})
                if not self._ok():
                    return
                if path == "/props":
                    return self._send(200, {"default_generation_settings": {"n_ctx": (p or {}).get("ctx", 32768)}})
                if path == "/v1/models":
                    return self._send(200, {"data": [{"id": (p or {}).get("model", "")}]})
                self._send(404, {"error": {"message": "not found"}})

            def do_POST(self):
                if not self._ok():
                    return
                if self.path.split("?")[0] != "/v1/chat/completions":
                    return self._send(404, {"error": {"message": "not found"}})
                try:
                    body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
                except ValueError:
                    return self._send(400, {"error": {"message": "bad json"}})
                code, headers, data = relays.forward(pid, body)
                if isinstance(data, bytes):
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    return self.wfile.write(data)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                try:
                    with data:
                        for line in data:
                            self.wfile.write(line)
                            self.wfile.flush()
                except OSError:
                    pass
        return H
