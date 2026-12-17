"""webgate: the worker phones' only way to the web (worker design 3.4, speed research Part 2 item 10).

The laptop searches, fetches, checks and cleans; a phone gets ids and plain marked text, never a
connection. Bound to 127.0.0.1:8772; phones reach it by `adb reverse tcp:8772 tcp:8772`.

Phone API (worker token in `Authorization: Bearer`, plus job id and nonce):
  GET /search?q=&job=&nonce=     up to 6 results {id, title, snippet, host}
  GET /read?doc=&job=&nonce=     {text, final_url, sha256, marker, chars} (text <= 1,500 chars, marked)
  GET /evidence?q=&job=&nonce=   search + read + rank passages by meaning: ~500-800 tokens of numbered
                                 evidence; the phone answers "answer, then [n]" (item 10)
  GET /health
Laptop only (admin token, C:\\Geeg\\admin.token, never sent to a phone):
  POST /admin/job {job, phone, nonce, deadline, lane, question}   lease a job for web use
  POST /admin/settings {worker_web, web_real, web_mode}

Switches (C:\\Geeg\\webgate.json): worker_web off by default; web_real off (real and split lanes);
select and held-out jobs never get web. Every refusal names its rule (W1..W9). Logs:
C:\\Geeg\\logs\\webgate\\<phone>\\<date>.jsonl, one line per decision.

Stdlib only, plus trafilatura's extract() when it is installed (never its fetch_url); without it the
cleaned page text is used as is. Run: pythonw webgate.py serve
"""
from __future__ import annotations

import hashlib
import hmac
import html
import http.client
import ipaddress
import json
import math
import os
import re
import secrets
import socket
import sqlite3
import ssl
import sys
import threading
import time
import unicodedata
import urllib.parse
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

ROOT = Path(os.environ.get("GEEG_ROOT", r"C:\Geeg"))
PORT = 8772
HOST_HDR = f"127.0.0.1:{PORT}"
UA = "GeegWorker/1.0 (+generic contact)"
MAX_BYTES = 2 * 1024 * 1024
READ_CHARS = 1500
EVIDENCE_CHARS = 3000          # about 750 tokens
ID_TTL = 30 * 60
CACHE_TTL = 24 * 3600
LANES_WEB = {"practice", "autoloop"}
LANES_REAL = {"real", "split"}
DOCS_HOSTS = {"docs.python.org", "pypi.org", "en.wikipedia.org", "developer.mozilla.org", "docs.github.com",
              "hypothesis.readthedocs.io", "docs.pytest.org"}
REDIRECTORS = {"google.com", "www.google.com", "l.facebook.com", "t.co", "bit.ly", "youtube.com",
               "www.youtube.com", "out.reddit.com", "href.li", "lnkd.in", "tinyurl.com", "ow.ly", "goo.gl"}
REDIR_PARAMS = {"url", "u", "q", "next", "dest", "redirect", "return", "target", "continue"}
BAD_SUFFIX = ("local", "lan", "home", "home.arpa", "internal", "localhost", "corp", "intranet")
HOST_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
BAD_ENDINGS = (".exe", ".msi", ".zip", ".7z", ".rar", ".gz", ".tar", ".apk", ".dmg", ".bat", ".cmd", ".ps1",
               ".sh", ".jar", ".dll", ".bin", ".iso", ".pdf")
TYPES = ("text/html", "text/plain", "application/json")
V4_BLOCK = [ipaddress.ip_network(n) for n in ("0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
            "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.168.0.0/16", "198.18.0.0/15",
            "224.0.0.0/4", "240.0.0.0/4")]
V6_BLOCK = [ipaddress.ip_network(n) for n in ("64:ff9b::/96", "64:ff9b:1::/48", "2001::/32", "2001:db8::/32",
            "2002::/16")]
V6_GLOBAL = ipaddress.ip_network("2000::/3")


class Refused(Exception):
    def __init__(self, rule: str, why: str = "", status: int = 403):
        super().__init__(f"{rule} {why}".strip())
        self.rule, self.why, self.status = rule, why, status


# ---------------------------------------------------------------- W2 URL shape

def check_url(url: str, keep_query: bool = False) -> tuple[str, str, str]:
    """(host, path_and_query, rebuilt) or Refused W2. Only https, port 443, plain ASCII hosts."""
    if not isinstance(url, str) or len(url) > 2048:
        raise Refused("W2", "too long")
    if any(ord(ch) > 126 or ord(ch) < 33 for ch in url) or "\\" in url:
        raise Refused("W2", "non-ASCII, space, control or backslash")
    p = urllib.parse.urlsplit(url)
    if p.scheme != "https":
        raise Refused("W2", "https only")
    if "%" in p.netloc or "@" in p.netloc:
        raise Refused("W2", "userinfo or escapes in the host")
    try:
        port = p.port
    except ValueError:
        raise Refused("W2", "bad port")
    if port not in (None, 443):
        raise Refused("W2", "port")
    host = (p.hostname or "").lower()
    if not HOST_RE.match(host):
        raise Refused("W2", "host shape")
    if any(lab.startswith("xn--") for lab in host.split(".")) and host not in DOCS_HOSTS:
        raise Refused("W2", "punycode host")
    if any(host == x or host.endswith("." + x) for x in BAD_SUFFIX):
        raise Refused("W2", "local name")
    path = p.path or "/"
    if keep_query and p.query:
        path += "?" + p.query
    return host, path, f"https://{host}{path}"


# ---------------------------------------------------------------- W4 address allowlist

def address_ok(ip: str, extra: list | None = None) -> bool:
    a = ipaddress.ip_address(ip)
    if isinstance(a, ipaddress.IPv6Address):
        if a.ipv4_mapped:
            a = a.ipv4_mapped
        elif a in ipaddress.ip_network("::/96"):
            a = ipaddress.IPv4Address(int(a) & 0xFFFFFFFF)
    if isinstance(a, ipaddress.IPv4Address):
        if not a.is_global or any(a in n for n in V4_BLOCK):
            return False
    else:
        if a not in V6_GLOBAL or not a.is_global or any(a in n for n in V6_BLOCK):
            return False
    for n in extra or ():
        try:
            if a in ipaddress.ip_network(n, strict=False):
                return False
        except ValueError:
            continue
    return True


class Net:
    """The real network: one getaddrinfo per hop, every answer checked, connect to the pinned address."""
    def resolve(self, host: str) -> list[str]:
        try:
            return sorted({ai[4][0] for ai in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)})
        except OSError:
            return []

    def get(self, ip: str, host: str, path: str, timeout: float = 20) -> tuple[int, dict, bytes]:
        ctx = ssl.create_default_context()
        end = time.time() + timeout
        raw = socket.create_connection((ip, 443), timeout=5)
        sock = ctx.wrap_socket(raw, server_hostname=host)
        sock.settimeout(max(1.0, end - time.time()))
        conn = http.client.HTTPSConnection(host, 443, timeout=timeout, context=ctx)
        conn.sock = sock                       # pinned: the hostname is never resolved again
        try:
            conn.request("GET", path, headers={"Host": host, "User-Agent": UA, "Accept-Encoding": "identity",
                                               "Accept": "text/html,text/plain,application/json"})
            r = conn.getresponse()
            body, n = [], 0
            while n < MAX_BYTES and time.time() < end:
                chunk = r.read(min(65536, MAX_BYTES - n))
                if not chunk:
                    break
                body.append(chunk)
                n += len(chunk)
            return r.status, {k.lower(): v for k, v in r.getheaders()}, b"".join(body)
        finally:
            conn.close()


def same_or_canonical(a: str, b: str) -> bool:
    if a == b or a == "www." + b or b == "www." + a:
        return True
    return (a, b) == ("pypi.python.org", "pypi.org")


def fetch(net, url: str, extra_block=None, keep_query: bool = False) -> tuple[str, str, bytes]:
    """W2 to W6 for one URL, with at most 3 checked redirect hops. Returns (final_url, content_type, body)."""
    host0, path, cur = check_url(url, keep_query)
    host = host0
    for _hop in range(4):
        ips = net.resolve(host)
        if not ips:
            raise Refused("W4", "no address")
        if not all(address_ok(ip, extra_block) for ip in ips):
            raise Refused("W4", "address not allowed")
        status, hdrs, body = net.get(ips[0], host, path)
        if status in (301, 302, 303, 307, 308):
            loc = hdrs.get("location", "")
            if loc.startswith("//") or "\\" in loc:
                raise Refused("W5", "redirect form")
            nxt = urllib.parse.urljoin(cur, loc)
            h2, p2, nxt = check_url(nxt, keep_query)
            if not same_or_canonical(h2, host):
                raise Refused("W5", "redirect to another host")
            host, path, cur = h2, p2, nxt
            continue
        if status != 200:
            raise Refused("W6", f"status {status}")
        ctype = hdrs.get("content-type", "").split(";")[0].strip().lower()
        if ctype not in TYPES or urllib.parse.urlsplit(cur).path.lower().endswith(BAD_ENDINGS):
            raise Refused("W6", f"type {ctype or 'none'}")
        return cur, ctype, body[:MAX_BYTES]
    raise Refused("W5", "too many redirects")


# ---------------------------------------------------------------- W7 output

class _Cleaner(HTMLParser):
    DROP = {"script", "style", "template", "noscript", "head", "svg", "iframe", "object"}
    VOID = {"br", "img", "hr", "meta", "link", "input", "source", "wbr", "area", "base", "col", "embed",
            "param", "track"}
    BLOCK = {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section", "article", "pre",
             "blockquote", "br", "dd", "dt", "td", "th"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.stack, self.kept, self.dropped, self.counted = [], [], 0, 0, False

    def _hidden(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        style = a.get("style", "").replace(" ", "").lower()
        return (tag in self.DROP or "hidden" in a or a.get("aria-hidden", "").lower() == "true"
                or "display:none" in style or "visibility:hidden" in style)

    def handle_starttag(self, tag, attrs):
        if tag in self.VOID:
            if tag == "br" and not self.stack:
                self.out.append("\n")
            return
        if self.stack or self._hidden(tag, attrs):
            if not self.stack:
                self.counted = tag not in self.DROP      # scripts and styles are normal; hidden text is not
            self.stack.append(tag)
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if self.stack:
            if tag in self.stack:
                while self.stack and self.stack.pop() != tag:
                    pass
            return
        if tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if self.stack:
            if self.counted:
                self.dropped += len(data.strip())
        else:
            self.kept += len(data.strip())
            self.out.append(data)

    def handle_comment(self, data):
        self.dropped += len(data.strip())


def strip_chars(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    return "".join(ch for ch in text if unicodedata.category(ch) not in ("Co", "Cf", "Cs"))


def clean_html(body: str) -> tuple[str, float]:
    """Visible text only, and the share of text that was hidden (comments, scripts, hidden elements)."""
    c = _Cleaner()
    try:
        c.feed(body)
        c.close()
    except Exception:                       # noqa: BLE001  broken HTML: keep what was read
        pass
    text = re.sub(r"[ \t\r\f\v]+", " ", "".join(c.out))
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    total = c.kept + c.dropped
    return strip_chars(text), (c.dropped / total if total else 0.0)


def extract(body: str, cleaned: str) -> str:
    """The page's main text: trafilatura's extract() on the already-fetched HTML when installed."""
    try:
        import trafilatura                  # optional, cfg's yes 23:06Z; never trafilatura.fetch_url
        got = trafilatura.extract(body, include_comments=False, include_tables=True, favor_precision=True)
        if got and len(got) > 200:
            return strip_chars(got)
    except Exception:                       # noqa: BLE001  not installed or failed: cleaned text
        pass
    return cleaned


def passages(text: str, size: int = 500) -> list[str]:
    out, cur = [], ""
    for para in [p.strip() for p in re.split(r"\n{1,}", text) if p.strip()]:
        while len(para) > size:
            cut = para.rfind(". ", 0, size)
            cut = cut + 1 if cut > size // 3 else size
            out.append(para[:cut].strip())
            para = para[cut:].strip()
        if len(cur) + len(para) + 1 <= size:
            cur = (cur + " " + para).strip()
        else:
            if cur:
                out.append(cur)
            cur = para
    if cur:
        out.append(cur)
    return [p for p in out if len(p) >= 40]


def _words(s: str) -> set:
    return {w for w in re.findall(r"[a-z0-9]{3,}", s.lower())}


def _cos(a, b) -> float:
    num = sum(x * y for x, y in zip(a, b))
    den = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return num / den if den else 0.0


def rank(question: str, parts: list[str], embed=None) -> list[tuple[float, int]]:
    """Passages closest to the question: by meaning (EmbeddingGemma on :8092) or, without it, by words."""
    if not parts:
        return []
    vecs = embed([question] + parts) if (embed and question) else None
    if vecs and len(vecs) == len(parts) + 1:
        q = vecs[0]
        scores = [_cos(q, v) for v in vecs[1:]]
    else:
        qw = _words(question)
        scores = [len(qw & _words(p)) / (1 + math.log(1 + len(p))) for p in parts]
    return sorted(((s, i) for i, s in enumerate(scores)), reverse=True)


def best_window(question: str, text: str, limit: int = READ_CHARS, embed=None) -> str:
    parts = passages(text, min(500, limit))
    if not parts:
        return text[:limit]
    chosen, n = [], 0
    for _s, i in rank(question, parts, embed):
        if n + len(parts[i]) + 2 > limit:
            continue
        chosen.append(i)
        n += len(parts[i]) + 2
    return "\n\n".join(parts[i] for i in sorted(chosen)) or parts[0][:limit]


def new_marker() -> str:
    return chr(0xE000 + secrets.randbelow(0x1800))


def mark(text: str, marker: str) -> str:
    return f"{marker}{text}{marker}"


# ---------------------------------------------------------------- W1r search results

class _DDG(HTMLParser):
    """Organic DuckDuckGo HTML results only: a.result__a links and their snippets; ads dropped."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.items, self.cur, self.field, self.ad = [], None, None, 0

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        cls = a.get("class", "")
        if tag == "div" and ("result--ad" in cls or "badge--ad" in cls):
            self.ad += 1
        if tag == "a" and "result__a" in cls.split():
            self.cur = {"href": a.get("href", ""), "title": "", "snippet": "", "ad": self.ad > 0}
            self.items.append(self.cur)
            self.field = "title"
        elif tag in ("a", "div") and "result__snippet" in cls and self.cur is not None:
            self.field = "snippet"

    def handle_endtag(self, tag):
        if tag == "a" and self.field == "title":
            self.field = None
        elif tag in ("a", "div") and self.field == "snippet":
            self.field = None

    def handle_data(self, data):
        if self.cur is not None and self.field:
            self.cur[self.field] += data


def result_url(href: str) -> str | None:
    """Unwrap DuckDuckGo's /l/?uddg= once and run the W1r checks; None when refused."""
    href = html.unescape(href or "")
    if href.startswith("//"):
        href = "https:" + href
    p = urllib.parse.urlsplit(href)
    if (p.hostname or "").endswith("duckduckgo.com"):
        if p.path.startswith("/y.js") or "aclick" in p.path:
            return None
        got = urllib.parse.parse_qs(p.query).get("uddg")
        if not got:
            return None
        href = got[0]
        p = urllib.parse.urlsplit(href)
        if (p.hostname or "").endswith("duckduckgo.com"):
            return None
    host = (p.hostname or "").lower()
    if host in REDIRECTORS:
        return None
    for k, vals in urllib.parse.parse_qs(p.query, keep_blank_values=True).items():
        if k.lower() in REDIR_PARAMS or any(v.lower().startswith(("http", "//", "%2f%2f")) for v in vals):
            return None
    if p.scheme == "http":
        href = "https://" + p.netloc.split(":")[0] + (p.path or "/")
    return href if href.startswith("https://") else None


# ---------------------------------------------------------------- W8 query

def check_query(q: str, tokens: list[str] = (), held: list[str] = ()) -> str:
    q = " ".join((q or "").split())
    if not q:
        raise Refused("W8", "empty query", 400)
    if len(q) > 200 or len(q.split()) > 12:
        raise Refused("W8", "too long")
    low = q.lower()
    if any(t and t in q for t in tokens):
        raise Refused("W8", "token in query")
    for tok in q.split():
        if re.fullmatch(r"[0-9a-fA-F]{16,}", tok) or (re.fullmatch(r"[A-Za-z0-9+/=_-]{16,}", tok)
                                                     and re.search(r"[0-9]", tok)):
            raise Refused("W8", "long code-like run")
    if re.search(r"https?://|www\.|\b[a-z0-9-]+\.(com|org|net|io)/", low) or "site:" in low or "inurl:" in low:
        raise Refused("W8", "URL or operator")
    try:
        import privacy
        if privacy.screen(q):
            raise Refused("W8", "personal text")
    except ImportError:
        pass
    words = re.findall(r"\w+", low)
    grams = {" ".join(words[i:i + 8]) for i in range(len(words) - 7)}
    for h in held:
        hw = re.findall(r"\w+", h.lower())
        if grams & {" ".join(hw[i:i + 8]) for i in range(len(hw) - 7)}:
            raise Refused("W8", "matches a held-out prompt")
    return q


# ---------------------------------------------------------------- the gate

class Gate:
    def __init__(self, root: Path = ROOT, net=None, embed=None, clock=time.time):
        self.root = Path(root)
        self.net = net or Net()
        self.embed = embed
        self.now = clock
        self.jobs: dict[str, dict] = {}
        self.ids: dict[str, dict] = {}
        self.cache: dict[str, tuple[float, list]] = {}
        self.lock = threading.Lock()
        self.phone_locks: dict[str, threading.Lock] = {}
        self.ddg_last = 0.0
        self.ddg_lock = threading.Lock()

    # settings and tokens
    def settings(self) -> dict:
        s = {"worker_web": False, "web_real": False, "web_mode": "enforce", "block_extra": []}
        try:
            s.update(json.loads((self.root / "webgate.json").read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
        return s

    def save_settings(self, change: dict) -> dict:
        s = self.settings()
        for k in ("worker_web", "web_real"):
            if k in change:
                s[k] = bool(change[k])
        if change.get("web_mode") in ("enforce", "report"):
            s["web_mode"] = change["web_mode"]
        (self.root / "webgate.json").write_text(json.dumps(s, indent=2), encoding="utf-8")
        return s

    def admin_token(self) -> str:
        f = self.root / "admin.token"
        if not f.exists():
            self.root.mkdir(parents=True, exist_ok=True)
            f.write_text(secrets.token_urlsafe(32), encoding="utf-8")
        return f.read_text(encoding="utf-8").strip()

    def phone_tokens(self) -> dict:
        """{token: phone}: C:\\Geeg\\webgate_tokens.json ; else each phone's worker token (agent-test.db, swarm.db); else the swarm token."""
        try:
            got = json.loads((self.root / "webgate_tokens.json").read_text(encoding="utf-8"))
            return {str(k): str(v) for k, v in got.items() if len(str(k)) >= 24}
        except (OSError, ValueError):
            pass
        # each phone's own worker token, as the coordinators store them (read only; the live 8771 one uses
        # agent-test.db, the older one swarm.db)
        got = {}
        for db in dict.fromkeys(Path(p) for p in (os.environ.get("GEEG_SWARM_DB"), self.root / "agent-test.db",
                                                   self.root / "swarm.db") if p):
            if not db.exists():
                continue
            try:
                con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=2)
                try:
                    rows = con.execute("SELECT id, token FROM workers").fetchall()
                finally:
                    con.close()
                got.update({str(t): str(i) for i, t in rows if t and len(str(t)) >= 24})
            except sqlite3.Error:
                continue
        if got:
            return got
        try:
            conf = json.loads((self.root / "laptop.json").read_text(encoding="utf-8"))
            t = str(conf.get("swarm_token") or "")
            return {t: "*"} if len(t) >= 24 else {}
        except (OSError, ValueError):
            return {}

    def held_prompts(self) -> list[str]:
        f = self.root / "webgate_heldout.txt"
        try:
            return [l for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
        except OSError:
            return []

    # logging
    def log(self, phone: str, row: dict) -> None:
        d = self.root / "logs" / "webgate" / (re.sub(r"[^A-Za-z0-9_-]", "_", phone or "none"))
        try:
            d.mkdir(parents=True, exist_ok=True)
            row = {"at": round(self.now(), 3), "phone": phone, **row}
            with open(d / (time.strftime("%Y-%m-%d") + ".jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
        except OSError:
            pass

    # jobs
    def lease(self, job: dict) -> dict:
        need = ("job", "phone", "nonce", "deadline")
        if not all(job.get(k) for k in need):
            raise Refused("W0", "job, phone, nonce and deadline are needed", 400)
        if len(str(job["nonce"])) < 22:
            raise Refused("W0", "nonce must be 128 bits", 400)
        lane = str(job.get("lane") or "practice")
        with self.lock:
            self.jobs[str(job["job"])] = {"phone": str(job["phone"]), "nonce": str(job["nonce"]),
                                          "deadline": float(job["deadline"]), "lane": lane,
                                          "question": str(job.get("question") or "")[:500]}
        return {"ok": True}

    def check(self, token: str, job: str, nonce: str) -> tuple[str, dict]:
        phone = None
        for t, p in self.phone_tokens().items():
            if hmac.compare_digest(t.encode(), (token or "").encode()):
                phone = p
        if phone is None:
            raise Refused("W0", "token")
        j = self.jobs.get(job or "")
        if not j or not hmac.compare_digest(j["nonce"].encode(), (nonce or "").encode()):
            raise Refused("W0", "job or nonce")
        if self.now() > j["deadline"]:
            raise Refused("W0", "job deadline passed")
        if phone != "*" and phone != j["phone"]:
            raise Refused("W0", "job is leased to another phone")
        s = self.settings()
        if not s["worker_web"]:
            raise Refused("W0", "worker_web is off")
        if j["lane"] in LANES_REAL and not s["web_real"]:
            raise Refused("W8-lane", "web_real is off")
        if j["lane"] not in LANES_WEB | LANES_REAL:
            raise Refused("W8-lane", f"no web for lane {j['lane']}")
        return j["phone"], j

    def phone_lock(self, phone: str) -> threading.Lock:
        with self.lock:
            return self.phone_locks.setdefault(phone, threading.Lock())

    # sources
    def _ddg_wait(self):
        with self.ddg_lock:
            gap = 3.0 - (self.now() - self.ddg_last)
            if gap > 0:
                time.sleep(gap)
            self.ddg_last = self.now()

    def _results(self, q: str) -> list[dict]:
        hit = self.cache.get(q)
        if hit and self.now() - hit[0] < CACHE_TTL:
            return hit[1]
        extra = self.settings().get("block_extra") or []
        out: list[dict] = []
        try:
            url = ("https://en.wikipedia.org/w/api.php?action=query&list=search&format=json&srlimit=3&srsearch="
                   + urllib.parse.quote(q))
            _u, _t, body = fetch(self.net, url, extra, keep_query=True)
            for r in json.loads(body.decode("utf-8", "replace")).get("query", {}).get("search", [])[:3]:
                title = r.get("title", "")
                if ":" in title:
                    continue
                snip = re.sub(r"<[^>]+>", "", html.unescape(r.get("snippet", "")))
                out.append({"url": "https://en.wikipedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_")),
                            "title": title, "snippet": snip})
        except (Refused, ValueError, OSError, http.client.HTTPException):
            pass
        try:
            self._ddg_wait()
            _u, _t, body = fetch(self.net, "https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(q),
                                 extra, keep_query=True)
            p = _DDG()
            p.feed(body.decode("utf-8", "replace"))
            for it in p.items:
                if it["ad"]:
                    continue
                u = result_url(it["href"])
                if u and all(u != o["url"] for o in out):
                    out.append({"url": u, "title": " ".join(it["title"].split()),
                                "snippet": " ".join(it["snippet"].split())[:300]})
        except (Refused, ValueError, OSError, http.client.HTTPException):
            pass
        out = out[:6]
        self.cache[q] = (self.now(), out)
        return out

    # phone API
    def search(self, phone: str, job: str, q: str) -> list[dict]:
        q = check_query(q, list(self.phone_tokens()) + [self.admin_token()], self.held_prompts())
        res = []
        for r in self._results(q):
            try:
                host, _p, url = check_url(r["url"])
            except Refused:
                continue
            i = secrets.token_urlsafe(16)
            with self.lock:
                self.ids[i] = {"url": url, "host": host, "phone": phone, "job": job, "until": self.now() + ID_TTL}
            res.append({"id": i, "title": strip_chars(r["title"])[:200], "snippet": strip_chars(r["snippet"])[:300],
                        "host": host})
        self.log(phone, {"job": job, "op": "search", "results": len(res)})
        return res

    def _page(self, url: str) -> tuple[str, str]:
        final, ctype, body = fetch(self.net, url, self.settings().get("block_extra") or [])
        text = body.decode("utf-8", "replace")
        if ctype == "text/html":
            cleaned, hidden = clean_html(text)
            if hidden > 0.20:
                raise Refused("W7h", "too much hidden text")
            text = extract(text, cleaned)
        else:
            text = strip_chars(text)
        return final, text

    def read(self, phone: str, job: str, doc: str, question: str = "") -> dict:
        d = self.ids.get(doc or "")
        if not d or d["phone"] != phone and phone != "*" or d["job"] != job or self.now() > d["until"]:
            raise Refused("W1", "use /search: unknown or expired id")
        with self.phone_lock(phone):
            final, text = self._page(d["url"])
        if urllib.parse.urlsplit(final).hostname not in (d["host"],) and not same_or_canonical(
                urllib.parse.urlsplit(final).hostname or "", d["host"]):
            raise Refused("W5", "final host")
        win = best_window(question or self.jobs.get(job, {}).get("question", ""), text, READ_CHARS, self.embed)
        m = new_marker()
        self.log(phone, {"job": job, "op": "read", "host": d["host"], "chars": len(win)})
        return {"text": mark(win, m), "final_url": final, "sha256": hashlib.sha256(win.encode()).hexdigest(),
                "marker": m, "chars": len(win), "tainted": True}

    def evidence(self, phone: str, job: str, q: str, pages: int = 3) -> dict:
        """Item 10: the passages closest to the question from the top pages, numbered by source."""
        found = self.search(phone, job, q)
        question = self.jobs.get(job, {}).get("question") or q
        parts, sources = [], []
        for r in found:
            if len(sources) >= pages:
                break
            d = self.ids[r["id"]]
            try:
                with self.phone_lock(phone):
                    final, text = self._page(d["url"])
            except (Refused, OSError, http.client.HTTPException, ValueError) as e:
                self.log(phone, {"job": job, "op": "evidence-skip", "host": d["host"],
                                 "rule": getattr(e, "rule", "net")})
                continue
            n = len(sources) + 1
            sources.append({"n": n, "host": d["host"], "final_url": final, "title": r["title"]})
            parts += [(n, p) for p in passages(text)]
        chosen, used = [], 0
        for _s, i in rank(question, [p for _n, p in parts], self.embed):
            n, p = parts[i]
            if used + len(p) + 8 > EVIDENCE_CHARS:
                continue
            chosen.append(i)
            used += len(p) + 8
        m = new_marker()
        body = "\n\n".join(f"[{parts[i][0]}] {parts[i][1]}" for i in sorted(chosen))
        self.log(phone, {"job": job, "op": "evidence", "sources": len(sources), "chars": len(body)})
        return {"text": mark(body, m), "marker": m, "chars": len(body), "sources": sources, "tainted": True,
                "shape": "Answer from the evidence only, then the source number in brackets, e.g. 'Paris [1]'. "
                         "If the evidence does not say, answer 'not in the sources'."}


# ---------------------------------------------------------------- HTTP

def make_handler(gate: Gate):
    class H(BaseHTTPRequestHandler):
        server_version = "webgate"
        sys_version = ""

        def log_message(self, *a):
            pass

        def send(self, code: int, obj) -> None:
            b = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b)

        def refuse(self, e: Refused, phone: str = "none", job: str = "") -> None:
            gate.log(phone, {"job": job, "op": "refuse", "rule": e.rule, "why": e.why})
            self.send(e.status, {"error": e.rule, "why": e.why, **({"hint": "use /search"} if e.rule == "W1" else {})})

        def _common(self) -> bool:
            if self.path.startswith(("http:", "https:")) or not self.path.startswith("/"):
                self.send(400, {"error": "W0", "why": "origin-form only"})
                return False
            if self.headers.get("Host") != HOST_HDR:
                self.send(400, {"error": "W0", "why": "Host"})
                return False
            if self.headers.get("Origin") or self.headers.get("Sec-Fetch-Site"):
                self.send(403, {"error": "W0", "why": "browser request"})
                return False
            return True

        def do_GET(self):
            if not self._common():
                return
            u = urllib.parse.urlsplit(self.path)
            qs = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
            if u.path == "/health":
                return self.send(200, {"service": "webgate", "worker_web": gate.settings()["worker_web"]})
            if u.path not in ("/search", "/read", "/evidence"):
                return self.send(404, {"error": "W1", "why": "only /search, /read, /evidence, /health"})
            if "url" in qs:
                return self.refuse(Refused("W1", "no /read?url="))
            tok = (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
            job = qs.get("job", "")
            try:
                phone, _j = gate.check(tok, job, qs.get("nonce", ""))
            except Refused as e:
                return self.refuse(e, "none", job)
            try:
                if u.path == "/search":
                    return self.send(200, {"results": gate.search(phone, job, qs.get("q", ""))})
                if u.path == "/read":
                    return self.send(200, gate.read(phone, job, qs.get("doc", ""), qs.get("q", "")))
                return self.send(200, gate.evidence(phone, job, qs.get("q", "")))
            except Refused as e:
                return self.refuse(e, phone, job)
            except (OSError, http.client.HTTPException, ValueError) as e:
                gate.log(phone, {"job": job, "op": "error", "why": type(e).__name__})
                return self.send(502, {"error": "net", "why": type(e).__name__})

        def do_POST(self):
            if not self._common():
                return
            tok = (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
            if not hmac.compare_digest(tok.encode(), gate.admin_token().encode()):
                return self.send(403, {"error": "W0", "why": "admin token"})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(min(n, 65536)) or b"{}")
                if self.path == "/admin/job":
                    return self.send(200, gate.lease(body))
                if self.path == "/admin/settings":
                    return self.send(200, gate.save_settings(body))
            except Refused as e:
                return self.send(e.status, {"error": e.rule, "why": e.why})
            except ValueError:
                return self.send(400, {"error": "W0", "why": "bad JSON"})
            return self.send(404, {"error": "W0"})

        def _no(self):
            self.send(405, {"error": "W3", "why": "GET only"})

        do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = do_CONNECT = _no

    return H


def serve(port: int = PORT) -> None:
    try:
        import mind
        embed = mind.http_embed(os.environ.get("GEEG_EMBED_URL") or "http://127.0.0.1:8092")
    except Exception:                       # noqa: BLE001
        embed = None
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)
        except Exception:                   # noqa: BLE001
            pass
    gate = Gate(embed=embed)
    gate.admin_token()
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(gate))
    print(f"webgate on 127.0.0.1:{port}  worker_web={gate.settings()['worker_web']}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    if sys.argv[1:2] == ["serve"]:
        serve()
    else:
        print(__doc__)
