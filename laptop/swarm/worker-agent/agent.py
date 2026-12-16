"""Geeg worker agent. Runs in Termux on each worker phone (started by Termux:Boot).

Pulls tasks from the laptop coordinator (over USB, adb reverse -> 127.0.0.1:8770), works them with the
phone's own llama-server (127.0.0.1:8092) and a few tools, logs every task to ~/geeg/log.db and sends
the log back. Standard library only; uses ddgs / trafilatura when they are installed.

Tools: web_search, read_page, run_python / shell in ~/work/<task>, git (through shell), and `root`
(su -c, logged with the command) for device-level tests.
Task types and their templates (the coordinator picks the template and learns which works best):
  research: search-read-cite | snippets-cite     coding: write-test-fix | write-run     shell: direct
"""
from __future__ import annotations

import html
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HOME = Path.home()
_CF = HOME / "geeg" / "agent.json"
CONF = json.loads(_CF.read_text()) if _CF.exists() else {}  # empty only in tests
COOLING_FLAG = Path("/data/geeg/cooling")
WM_PATH = HOME / "geeg" / "work_memory.db"  # this phone's work memory (workmem.py); the laptop keeps all phones'


NOTE_BUDGET = 1400  # characters of work memory a prompt may carry (small phones run a 2k-token context)


_N_CTX = []


def note_budget() -> int:
    """About 10% of this phone's context window for notes (4 characters a token): ~820 characters on a 2k phone,
    ~1,640 on a 4k one. Falls back to NOTE_BUDGET when the model server can't say."""
    if not _N_CTX:
        try:
            m = served_model() if ROUTER else None
            req = urllib.request.Request(CONF["llm"] + "/props" + (f"?model={urllib.parse.quote(m)}" if m else ""), headers={"Authorization": f"Bearer {CONF['token']}"})
            with urllib.request.urlopen(req, timeout=5) as r:
                p = json.loads(r.read())
            _N_CTX.append(int(p.get("default_generation_settings", {}).get("n_ctx") or p.get("n_ctx") or 0))
        except Exception:
            return NOTE_BUDGET
    return int(_N_CTX[0] * 0.10 * 4) if _N_CTX[0] else NOTE_BUDGET


def memory_for(task: dict, kinds, query: str, limit: int = 3) -> list[dict]:
    """What the swarm learned that fits this job: this phone's copy of the shared pool plus the packet's picks.
    Nothing when the job says memory_off (used to measure the phones without lessons)."""
    import workmem
    x = task.get("extra") or {}
    if x.get("memory_off"):
        return []
    items = list(x.get("memory") or [])
    states = ("trial", "proven") if task.get("lane") == "practice" else ("proven",)  # 7.9: trial only in practice
    wm = workmem.WorkMemory(WM_PATH)
    try:
        items += wm.search(query, kinds, limit, ttype=task.get("type"), states=states)
    finally:
        wm.close()
    seen, out, size = set(), [], 0
    budget = note_budget()
    for it in workmem.scrub(items):
        if it["hid"] in seen or it["kind"] not in kinds or size + len(it["text"]) > budget:
            continue
        seen.add(it["hid"])
        out.append(it)
        size += len(it["text"])
        if len(out) >= limit:
            break
    task.setdefault("_used", []).extend(i["hid"] for i in out)  # reported back so the pool can count wins
    return out


def remember(items: list[dict], ttype: str = "") -> list[dict]:
    """Save to this phone's copy now (still there if the laptop is off); the result carries it to the pool."""
    import workmem
    items = workmem.scrub([dict(i, ttype=ttype) for i in items])
    wm = workmem.WorkMemory(WM_PATH)
    try:
        wm.add(items, origin=CONF.get("id", ""))
    finally:
        wm.close()
    return items


def sync_pool(url: str, me: dict) -> int:
    """Catch up with the laptop's shared lesson pool from the last version this phone saw."""
    import workmem
    wm = workmem.WorkMemory(WM_PATH)
    n = 0
    try:
        for _ in range(50):
            ch = post(url + "/agent/memory", {**me, "since": int(wm.meta("pool_ver"))}, CONF["token"], timeout=60)
            n += wm.apply(ch, prefer_ttypes=("coding", "research", "multistep"))
            if not ch.get("more"):
                break
    finally:
        wm.close()
    return n


def definitions_only(code: str) -> str:
    """The script without its top-level asserts and bare calls (prints, test runs); imports, defs, classes and
    constants stay. Falls back to the whole script if it doesn't parse."""
    import ast
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return code
    tree.body = [n for n in tree.body if not isinstance(n, (ast.Assert, ast.Expr))]
    return ast.unparse(tree)


def seen_before(key: str) -> bool:
    """True the second time this phone sees the same failure."""
    import hashlib
    import workmem
    k = "fail:" + hashlib.sha1(key.encode()).hexdigest()[:12]
    wm = workmem.WorkMemory(WM_PATH)
    try:
        n = int(wm.meta(k)) + 1
        wm.set_meta(k, n)
        wm.db.commit()
    finally:
        wm.close()
    return n >= 2


def bare_code(code: str) -> str:
    """The code without its asserts and test prints: what is worth keeping as a pattern."""
    keep = [l for l in code.splitlines() if not l.lstrip().startswith(("assert ", "print(\"ALL TESTS", "print('ALL TESTS"))]
    return "\n".join(keep).strip()


WORK = HOME / "work"
DB = HOME / "geeg" / "log.db"
UA = "Mozilla/5.0 (Linux; Android 10) geeg-worker"


# ---------- model choice (router mode) ----------
_SERVED: list = []      # [(time, name or None)]: what the phone's router has loaded, refreshed each minute
WANT_MODEL: list = []   # the current job's model (task extra "want_model"; set only when the laptop turns it on)
ROUTER: list = []       # [True] once the server answered "model name is missing": it is a router


def served_model() -> str | None:
    """In router mode (serve.conf ROUTER=1) every request names a model: the loaded one. In the one-model mode the
    server lists models without a status and needs no name: None."""
    if _SERVED and time.time() - _SERVED[0][0] < 60:
        return _SERVED[0][1]
    name = None
    try:
        req = urllib.request.Request(CONF["llm"] + "/models", headers={"Authorization": f"Bearer {CONF['token']}"})
        with urllib.request.urlopen(req, timeout=5) as r:
            data = json.loads(r.read()).get("data") or []
        loaded = [m["id"] for m in data if isinstance(m.get("status"), dict) and m["status"].get("value") == "loaded"]
        name = loaded[0] if loaded else None
    except Exception:  # noqa: BLE001
        name = None
    _SERVED[:] = [(time.time(), name)]
    return name


def with_model(body: dict) -> dict:
    if "model" in body:
        return body
    m = (WANT_MODEL[0] if WANT_MODEL else None) or (served_model() if ROUTER else None)
    return dict(body, model=m) if m else body


def router_said(e) -> bool:
    """A 400 "model name is missing": the phone runs in router mode; note it so the next try names the model."""
    try:
        if isinstance(e, urllib.error.HTTPError) and e.code == 400 and b"model name is missing" in (e.read() or b""):
            ROUTER[:] = [True]
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


# ---------- plumbing ----------
def post(url: str, body: dict, token: str | None = None, timeout: float = 30) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def llm_post(body: dict, timeout: float = 900, wait_s: float = 600) -> dict:
    """Ask the phone's model server; if it is down for a while (memory guard, cooling), wait for it to come back
    instead of failing the job."""
    end = time.time() + wait_s
    body = with_model(body)
    while True:
        try:
            return post(CONF["llm"] + "/v1/chat/completions", body, CONF["token"], timeout=timeout)
        except urllib.error.URLError as e:
            # down (memory guard, cooling) or 503 while the model loads: wait; any other HTTP error is real
            if not ROUTER and router_said(e):
                body = with_model(body)
                continue
            if isinstance(e, urllib.error.HTTPError) and e.code == 400 and shrink(body):
                continue  # too long for this phone's context (2k on the small ones): cut the middle and retry
            if (isinstance(e, urllib.error.HTTPError) and e.code != 503) or time.time() > end:
                raise
            time.sleep(20)


def shrink(body: dict) -> bool:
    """Shorten the longest message by cutting its middle (keeps the instructions at the start and the question at
    the end). Gives up when nothing long is left, so a real bad request still fails."""
    msgs = body.get("messages") or []
    big = max(msgs, key=lambda m: len(m.get("content") or "") if isinstance(m.get("content"), str) else 0, default=None)
    t = big.get("content") if big else None
    if not isinstance(t, str) or len(t) < 1200:
        return False
    keep = int(len(t) * 0.6) // 2
    big["content"] = t[:keep] + "\n[...]\n" + t[-keep:]
    if body.get("max_tokens", 0) > 700:
        body["max_tokens"] = 700
    return True


class Preempted(Exception):
    pass


class Steer(Exception):
    """cfg changed the job while the model was writing: notes to add, or stop."""

    def __init__(self, stop: bool = False, notes: list | None = None, why: str = "", partial: str = ""):
        super().__init__(why or ("stop" if stop else "note"))
        self.stop, self.notes, self.partial = stop, notes or [], partial


def still(task: dict) -> dict:
    """Asked before every model call and tool step, and every few seconds while the model writes:
    {"go": keep going?, "note": [changes from cfg not seen yet]}. Like Claude's steering: a note waits for the next
    step (or restarts the answer being written), a stop ends the job at once."""
    try:
        r = post(CONF["coordinator"] + "/agent/still", {"id": CONF["id"], "task": task["task"]},
                 CONF["token"], timeout=10)
        return {"go": bool(r.get("go", True)), "note": [str(n) for n in (r.get("note") or []) if str(n).strip()]}
    except Exception:
        return {"go": True, "note": []}  # laptop unreachable: carry on


def note_turn(notes: list, writing: bool) -> dict:
    said = " ".join(n.strip() for n in notes)
    if writing:
        return {"role": "user", "content": f"Stop. A change from cfg while you were writing: {said} "
                                           "Where it differs from the task above, the change wins. "
                                           "Write the complete answer again, following the change."}
    return {"role": "user", "content": f"A change from cfg: {said}. Take it into account from here on."}


def llm_stream(body: dict, poll, every: float = 3.0, timeout: float = 900, wait_s: float = 600) -> dict:
    """The model call, streamed so cfg can steer it: every `every` s poll() -> None, "stop" or [notes]; on a stop or
    a note the stream is closed (llama-server frees the slot when the client goes away) and Steer is raised.
    Returns the same shape as a plain call: choices[0].message.content and timings."""
    body = with_model(dict(body, stream=True, sse_ping_interval=1))
    end = time.time() + wait_s
    while True:
        req = urllib.request.Request(CONF["llm"] + "/v1/chat/completions", data=json.dumps(body).encode(),
                                     method="POST", headers={"Content-Type": "application/json",
                                                             "Authorization": f"Bearer {CONF['token']}"})
        try:
            r = urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.URLError as e:
            if not ROUTER and router_said(e):
                body = with_model(body)
                continue
            if isinstance(e, urllib.error.HTTPError) and e.code == 400 and shrink(body):
                continue
            if (isinstance(e, urllib.error.HTTPError) and e.code != 503) or time.time() > end:
                raise
            time.sleep(20)
            continue
        text, timings, last = [], {}, time.time()
        try:
            for raw in r:
                line = raw.decode(errors="replace").strip()
                if line.startswith("data:") and not line.endswith("[DONE]"):
                    try:
                        d = json.loads(line[5:])
                    except ValueError:
                        d = {}
                    delta = ((d.get("choices") or [{}])[0] or {}).get("delta") or {}
                    text.append(delta.get("content") or "")
                    timings = d.get("timings") or timings
                if time.time() - last >= every:
                    last = time.time()
                    s = poll()
                    if s == "stop":
                        raise Steer(stop=True)
                    if s:
                        raise Steer(notes=s, partial="".join(text))
        finally:
            r.close()
        return {"choices": [{"message": {"content": "".join(text)}}], "timings": timings}


_REAL_LLM_POST = llm_post


def steered(run, body: dict, tries: int = 4, timeout: float = 900) -> dict:
    """One model call that cfg can steer: notes waiting before the call go in as one more user turn; a note while
    the model writes closes the stream and asks for the whole answer again with the change (after the fixed prefix,
    so the prompt cache holds); a stop raises Preempted. Each call's cache_n and prompt_n go in run.calls."""
    msgs = list(body.get("messages") or [])
    for i in range(tries):
        notes = run.check()
        if notes:
            msgs.append(note_turn(notes, writing=False))
        b = dict(body, messages=msgs)
        try:
            r = llm_stream(b, run.poll, timeout=timeout) if llm_post is _REAL_LLM_POST and CONF.get("coordinator") \
                else llm_post(b, timeout=timeout)
        except Steer as s:
            if s.stop:
                raise Preempted("stopped by cfg")
            if s.partial.strip():  # what it had written so far, so the change reads as a reply to it
                msgs.append({"role": "assistant", "content": s.partial[-1500:]})
            msgs.append(note_turn(s.notes, writing=True))
            run.notes += s.notes
            continue
        t = r.get("timings") or {}
        run.calls.append({"cache_n": int(t.get("cache_n", 0)), "prompt_n": int(t.get("prompt_n", 0)),
                          "predicted_n": int(t.get("predicted_n", 0)),
                          "s": round(float(t.get("predicted_ms", 0) or 0) / 1000 + float(t.get("prompt_ms", 0) or 0) / 1000, 2),
                          "notes": len(run.notes)})
        return r
    return llm_post(dict(body, messages=msgs), timeout=timeout)


class Run:
    """One task: collects tools used, tokens and timings for the log."""

    def __init__(self):
        self.tools, self.prompt_tokens, self.gen_tokens, self.gen_time = [], 0, 0, 0.0
        self.calls, self.notes, self.pending = [], [], []

    task: dict = {}

    def poll(self):
        """None, "stop" or [notes]: what cfg said since the last look (no laptop, no task: carry on)."""
        if not self.task.get("task") or not CONF.get("coordinator"):
            return None
        s = still(self.task)
        if not s["go"]:
            return "stop"
        return s["note"] or None

    def check(self) -> list:
        """Before a step: stop at once, or the notes waiting for this step."""
        s = self.poll()
        if s == "stop":
            raise Preempted("a real job needs this phone" if self.task.get("lane") == "practice" else "stopped by cfg")
        notes, self.pending = self.pending + (s or []), []
        self.notes += s or []
        return notes

    def tool(self, name: str, detail: str = ""):
        self.pending += self.check()  # a stop ends the job before the tool runs; notes wait for the next model call
        self.tools.append({"tool": name, "detail": detail[:300], "at": round(time.time(), 1)})

    def llm(self, messages: list[dict], max_tokens: int = 700, temperature: float = 0.3) -> str:
        r = steered(self, {"messages": messages, "max_tokens": max_tokens, "temperature": temperature,
                           "chat_template_kwargs": {"enable_thinking": False}})
        t = r.get("timings", {})
        self.prompt_tokens += int(t.get("prompt_n", 0))
        self.gen_tokens += int(t.get("predicted_n", 0))
        self.gen_time += float(t.get("predicted_ms", 0)) / 1000
        return r["choices"][0]["message"]["content"] or ""


def fetch(url: str, timeout: float = 20) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(2_000_000).decode(r.headers.get_content_charset() or "utf-8", errors="replace")


def strip_html(s: str) -> str:
    s = re.sub(r"(?is)<(script|style|noscript|svg|nav|footer|header).*?</\1>", " ", s)
    s = re.sub(r"(?s)<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


# ---------- tools ----------
def web_search(run: Run, q: str, n: int = 5) -> list[dict]:
    run.tool("web_search", q)
    try:
        from ddgs import DDGS  # type: ignore
        return [{"title": r.get("title", ""), "url": r.get("href", ""), "snippet": r.get("body", "")}
                for r in DDGS().text(q, max_results=n)]
    except Exception:
        pass
    page = fetch("https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": q}))
    out = []
    for m in re.finditer(r'(?s)class="result__a" href="([^"]+)"[^>]*>(.*?)</a>.*?class="result__snippet"[^>]*>(.*?)</a>', page):
        url = m.group(1)
        if "uddg=" in url:
            url = urllib.parse.unquote(url.split("uddg=")[1].split("&")[0])
        out.append({"title": strip_html(m.group(2)), "url": url, "snippet": strip_html(m.group(3))})
        if len(out) >= n:
            break
    if not out:  # DuckDuckGo may answer with a bot check: use Wikipedia's public search API instead
        run.tool("web_search_fallback", "wikipedia")
        try:
            hits = []
            for qq in wiki_queries(q):  # a whole sentence finds nothing there: try its key words
                d = json.loads(fetch("https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
                    {"action": "query", "list": "search", "srsearch": qq, "srlimit": n, "format": "json"})))
                hits = d.get("query", {}).get("search", [])
                if hits:
                    break
            for r in hits:
                t = r.get("title", "")
                out.append({"title": t, "url": "https://en.wikipedia.org/wiki/" + urllib.parse.quote(t.replace(" ", "_")),
                            "snippet": strip_html(r.get("snippet", ""))})
        except Exception as e:
            run.tool("web_search_failed", str(e)[:200])
    return out


WIKI_STOP = set("""a an the of to in on for and or by with from at as is are was were be been it its this that
these those what which who whom when where why how many much year years find then write python script compute
computes computing how before after did does do announce announced release released first number tell me give""".split())


def wiki_queries(q: str) -> list[str]:
    """The sentence, then its key words (names, model numbers), then the most specific of those."""
    words = [w for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9\-\.]*", q) if w.lower() not in WIKI_STOP
             and not re.fullmatch(r"(19|20)\d\d", w)]
    key = [w for w in words if any(c.isdigit() for c in w) or w[:1].isupper()]
    out = [q, " ".join(words), " ".join(key), " ".join(sorted(key, key=lambda w: -sum(c.isdigit() for c in w))[:2])]
    return [x for i, x in enumerate(out) if x.strip() and x not in out[:i]]


def best_window(txt: str, q: str, limit: int) -> str:
    """The part of a long page that mentions the query words most, so the answer isn't cut off."""
    if len(txt) <= limit or not q:
        return txt[:limit]
    words = {w for w in re.findall(r"[a-z0-9]{3,}", q.lower())}
    low, best, at = txt.lower(), -1.0, 0
    weight = {w: 1 / (1 + low.count(w)) for w in words}  # rare words (like a model number) count most
    for i in range(0, len(txt) - limit + 1, limit // 4):
        n = sum(weight[w] * min(low.count(w, i, i + limit), 3) for w in words)
        if n > best:
            best, at = n, i
    return txt[at:at + limit]


def read_page(run: Run, url: str, limit: int = 1800, q: str = "") -> str:
    run.tool("read_page", url)
    try:
        import trafilatura  # type: ignore
        txt = trafilatura.extract(trafilatura.fetch_url(url) or "") or ""
        if txt:
            return best_window(txt, q, limit)
    except Exception:
        pass
    return best_window(strip_html(fetch(url)), q, limit)


def shell(run: Run, cmd: str, cwd: Path, timeout: int = 120, root: bool = False) -> tuple[int, str]:
    run.tool("root" if root else "shell", cmd)
    argv = ["su", "-c", cmd] if root else ["bash", "-lc", cmd]
    try:
        p = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr)[-4000:]
    except subprocess.TimeoutExpired:
        return 124, f"timeout after {timeout}s"


def run_python(run: Run, code: str, cwd: Path, timeout: int = 60) -> tuple[int, str]:
    (cwd / "main.py").write_text(code)
    run.tool("run_python", f"{len(code)} chars")
    try:
        p = subprocess.run([sys.executable, "main.py"], cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr)[-4000:]
    except subprocess.TimeoutExpired:
        return 124, f"timeout after {timeout}s"


# ---------- templates ----------
def research(run: Run, task: dict) -> dict:
    q = task["prompt"]
    query = run.llm([{"role": "user", "content": f"Write one short web search query (max 8 words) for: {q}\nOnly the query."}],
                    max_tokens=24).strip().strip('"').splitlines()[0][:120] or q[:120]
    known = [m for m in memory_for(task, ("source",), q + " " + query) if m["evidence"].startswith("http")]
    if known:
        run.tool("work_memory", f"{len(known)} checked sources")
    hits = [{"title": m["topic"], "url": m["evidence"], "snippet": m["text"][:300]} for m in known]
    hits += [h for h in web_search(run, query, 6) if h["url"] not in {k["evidence"] for k in known}]
    sources = []
    if task["template"] == "search-read-cite":
        for h in hits:
            if len(sources) >= 3:
                break
            try:
                txt = read_page(run, h["url"], q=query + " " + q)
                if len(txt) > 200:
                    sources.append({"title": h["title"], "url": h["url"], "text": txt})
            except Exception as e:
                run.tool("read_page_failed", f"{h['url']} {e}"[:200])
    if not sources:  # snippets-cite, or every page failed
        sources = [{"title": h["title"], "url": h["url"], "text": h["snippet"]} for h in hits[:5] if h["snippet"]]
    if not sources:  # never let the model answer from memory and invent citations
        return {"ok": False, "verified": False, "result": f"no search results for: {query}", "sources": [],
                "check": "0 sources"}
    for src in sources:  # drop the page's own footnote marks like [ 53 ] so they aren't mistaken for ours
        src["text"] = re.sub(r"\[\s*(\d+|[a-z]|citation needed|edit)\s*\]", "", src["text"])
    ctx = "\n\n".join(f"[{i}] {s['title']} ({s['url']})\n{s['text']}" for i, s in enumerate(sources, 1))
    ans = run.llm([{"role": "system", "content": "You answer from the given sources only. Cite them inline as [1], [2]. "
                    "Be concise: 5-10 sentences. End with a 'Sources:' list of the numbers and URLs you used."},
                   {"role": "user", "content": f"Task: {q}\n\nSources:\n{ctx}"}], max_tokens=600)
    body = re.split(r"(?im)^\W*sources\W*$|\bSources:", ans)[0]  # the list at the end is not a citation
    cited = {int(n) for n in re.findall(r"\[(\d+)\]", body) if 0 < int(n) <= len(sources)}
    learned = []
    if len(cited) >= 2:  # sources that backed a verified answer
        day = time.strftime("%Y-%m-%d")
        learned = [{"kind": "source", "evidence": sources[n - 1]["url"], "topic": sources[n - 1]["title"][:200],
                    "text": f"Checked {day}: confirmed facts for '{q[:200]}'. Reliability: cited in a verified "
                            f"answer ({'encyclopedia' if 'wikipedia.org' in sources[n - 1]['url'] else 'web page'})."}
                   for n in sorted(cited)]
        learned.append({"kind": "finding", "topic": q[:200], "text": body.strip()[:600],
                        "evidence": " ".join(sources[n - 1]["url"] for n in sorted(cited))[:300]})
        learned = remember(learned, "research")
    return {"ok": bool(ans.strip()), "verified": len(cited) >= 2, "result": ans, "memory": learned,
            "sources": [{"n": i, "title": s["title"], "url": s["url"]} for i, s in enumerate(sources, 1)],
            "check": f"{len(cited)} of {len(sources)} sources cited"}


CODE_RE = re.compile(r"```(?:python|py)?\s*\n(.*?)```", re.S)


def tidy_code(code: str, max_asserts: int = 8) -> str:
    """Small models type curly quotes, run past the token limit and pile up asserts: straighten the quotes, drop a
    cut-off tail (only when the syntax error is in the last lines, at most 12) and keep the first few top-level
    asserts. Code that still doesn't parse is returned whole, so the error reaches the fix step."""
    import ast
    code = code.translate(str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"'}))
    lines = code.splitlines()
    for _ in range(12):
        try:
            ast.parse("\n".join(lines))
            break
        except SyntaxError as e:
            if len(lines) < 3 or (e.lineno or 0) < len(lines) - 2:  # an error mid-file is not a cut-off tail
                return code
            lines.pop()
    else:
        return code
    out, n = [], 0
    for ln in lines:
        if ln.startswith("assert "):
            n += 1
            if n > max_asserts:
                continue
        out.append(ln)
    return "\n".join(out)


def coding(run: Run, task: dict, cwd: Path) -> dict:
    sys_msg = ("You write one complete Python 3 script. It must include tests: plain `assert` statements "
               "that run when the script runs, and print 'ALL TESTS PASSED' at the end. Standard library only. "
               "Keep it short: under 50 lines, at most 6 asserts, no long docstrings. "
               "Assert only small cases you can check by hand (short inputs, short expected values); never type long expected lists. "
               "Reply with one ```python code block and nothing else.")
    notes = memory_for(task, ("fix", "pattern", "failed", "lesson", "note"), task["prompt"])
    if notes:
        run.tool("work_memory", f"{len(notes)} items")
        sys_msg += "\n\nNotes from earlier jobs (checked by tests; use them if they fit):\n" + "\n---\n".join(
            f"[{n['kind']}] {n['text']}" for n in notes)
    if (task.get("extra") or {}).get("hint"):
        sys_msg += "\n\nTip: " + task["extra"]["hint"]
    msgs = [{"role": "system", "content": sys_msg}, {"role": "user", "content": task["prompt"]}]
    tries = 3 if task["template"] == "write-test-fix" else 1
    first_err = ""
    code, rc, out = "", 1, ""
    for i in range(tries):
        try:
            reply = run.llm(msgs, max_tokens=1000, temperature=0.2)
        except urllib.error.HTTPError as e:
            if e.code != 400 or not notes:
                raise
            msgs[0]["content"] = sys_msg.split("\n\nNotes from earlier jobs")[0]  # too long for the context
            notes = []
            task["_used"] = []
            reply = run.llm(msgs, max_tokens=1000, temperature=0.2)
        m = CODE_RE.search(reply)
        code = (m.group(1) if m else re.sub(r"^\s*```(?:python|py)?\s*\n?|```\s*$", "", reply)).strip()
        code = tidy_code(code)
        if "ALL TESTS PASSED" not in code:  # small models forget it; it only prints if every assert above passed
            code += '\nprint("ALL TESTS PASSED")\n'
        rc, out = run_python(run, code, cwd)
        if rc == 0 and "ALL TESTS PASSED" in out:
            break
        first_err = first_err or (out.strip().splitlines() or [""])[-1][:300]
        msgs += [{"role": "assistant", "content": reply},
                 {"role": "user", "content": f"It failed (exit {rc}). Output:\n{out[-1500:]}\nFix it: the code, or the test if its expected value is wrong. Same rules."}]
    passed = rc == 0 and "ALL TESTS PASSED" in out and "assert" in code
    hidden = (task.get("extra") or {}).get("hidden_tests")
    if hidden:  # tests the model never saw: they decide `verified`
        # graded on the definitions only: the model's own top-level self-tests don't run (one wrong self-test
        # must not fail a correct function)
        (cwd / "solution.py").write_text(definitions_only(code))
        (cwd / "test_hidden.py").write_text("from solution import *\n" + hidden + "\nprint('HIDDEN PASSED')\n")
        run.tool("run_hidden_tests", f"{hidden.count('assert')} asserts")
        try:
            p = subprocess.run([sys.executable, "test_hidden.py"], cwd=cwd, capture_output=True, text=True, timeout=60)
            hrc, hout = p.returncode, (p.stdout + p.stderr)[-1500:]
        except subprocess.TimeoutExpired:
            hrc, hout = 124, "timeout"
        out += f"\n--- hidden tests: exit {hrc}\n{hout}"
        passed = hrc == 0 and "HIDDEN PASSED" in hout
    learned = []
    topic = task["prompt"][:150]
    ev = "hidden tests" if hidden else "own tests"
    if passed:  # only what passed its tests is worth remembering
        if first_err:
            learned.append({"kind": "fix", "topic": topic, "evidence": ev,
                            "text": f"Error: {first_err[:150]}\nFixed code that passed:\n{bare_code(code)}"})
        else:
            learned.append({"kind": "pattern", "topic": topic, "evidence": ev,
                            "text": f"Passed:\n{bare_code(code)}"})
    else:  # a failure seen twice on this phone is worth a warning
        err = (out.strip().splitlines() or [""])[-1][:200]
        if err and seen_before(topic + err):
            learned.append({"kind": "failed", "topic": topic, "evidence": ev,
                            "text": f"Did not work (failed twice): {err}\nTried:\n{bare_code(code)[:300]}"})
    learned = remember(learned, "coding")
    return {"ok": rc == 0, "verified": passed, "result": f"exit {rc}\n{out[-2000:]}", "memory": learned,
            "files": [{"name": "main.py", "text": code[:20000]}], "check": "tests ran and passed" if passed else "tests failed"}


# ---------- checking another phone's work ----------
def safe_eval(expr: str) -> float:
    """Arithmetic only: numbers, + - * / // % **, parentheses, unary minus."""
    import ast
    import operator as op
    ops = {ast.Add: op.add, ast.Sub: op.sub, ast.Mult: op.mul, ast.Div: op.truediv, ast.FloorDiv: op.floordiv,
           ast.Mod: op.mod, ast.Pow: op.pow, ast.USub: op.neg, ast.UAdd: op.pos}

    def ev(n):
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in ops:
            if isinstance(n.op, ast.Pow) and abs(ev(n.right)) > 100:
                raise ValueError("exponent too large")
            return ops[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp) and type(n.op) in ops:
            return ops[type(n.op)](ev(n.operand))
        raise ValueError("not arithmetic")
    return float(ev(ast.parse(str(expr), mode="eval").body))


def schema_errors(value, schema: dict, path: str = "$") -> list[str]:
    """A small JSON-schema subset: type, required, properties, items, enum."""
    types = {"object": dict, "array": list, "string": str, "integer": int, "number": (int, float), "boolean": bool,
             "null": type(None)}
    errs = []
    t = schema.get("type")
    if t in types and (not isinstance(value, types[t]) or (t in ("integer", "number") and isinstance(value, bool))):
        return [f"{path}: expected {t}"]
    if "enum" in schema and value not in schema["enum"]:
        errs.append(f"{path}: not one of {schema['enum']}")
    if isinstance(value, dict):
        errs += [f"{path}.{k}: missing" for k in schema.get("required", []) if k not in value]
        for k, sub in (schema.get("properties") or {}).items():
            if k in value:
                errs += schema_errors(value[k], sub, f"{path}.{k}")
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for i, v in enumerate(value[:200]):
            errs += schema_errors(v, schema["items"], f"{path}[{i}]")
    return errs


def norm_text(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[\u2018\u2019\u201c\u201d]", "'", str(s))).strip().lower()


def code_checks(c: dict, cwd: Path) -> list[dict]:
    """Checks that need no model: run the tests, recompute the numbers, find the quotes, validate the JSON."""
    out = []
    if c.get("code") and c.get("tests"):
        (cwd / "solution.py").write_text(definitions_only(str(c["code"])))
        (cwd / "test_check.py").write_text("from solution import *\n" + str(c["tests"]) + "\nprint('CHECK PASSED')\n")
        try:
            p = subprocess.run([sys.executable, "test_check.py"], cwd=cwd, capture_output=True, text=True, timeout=60)
            ok, detail = p.returncode == 0 and "CHECK PASSED" in p.stdout, (p.stdout + p.stderr)[-300:]
        except subprocess.TimeoutExpired:
            ok, detail = False, "timeout"
        out.append({"name": "tests", "pass": ok, "detail": detail.strip()})
    for n in c.get("numbers") or []:
        try:
            got = safe_eval(n["expr"])
            want = float(n["value"])
            ok = abs(got - want) <= max(1e-9, float(n.get("tol", 1e-6)) * max(1.0, abs(want)))
            out.append({"name": f"number {n['expr']}", "pass": ok, "detail": f"recomputed {got:g}, claimed {want:g}"})
        except Exception as e:
            out.append({"name": f"number {n.get('expr')}", "pass": False, "detail": f"cannot recompute: {e}"})
    if c.get("quotes"):
        src = norm_text(c.get("source_text", ""))
        for q in c["quotes"]:
            ok = bool(src) and norm_text(q) in src
            out.append({"name": "quote", "pass": ok, "detail": (str(q)[:80] + (" found" if ok else " not in source"))})
    if c.get("schema") is not None:
        try:
            val = c["json"] if "json" in c else json.loads(c.get("answer", ""))
            errs = schema_errors(val, c["schema"])
        except ValueError as e:
            errs = [f"not JSON: {e}"]
        out.append({"name": "schema", "pass": not errs, "detail": "; ".join(errs)[:300] or "valid"})
    return out


JUDGE_SCHEMA = {"type": "object", "properties": {"pass": {"type": "boolean"}, "reason": {"type": "string"}},
                "required": ["pass", "reason"]}


def parse_verdict(text: str):
    """Strict: {"pass": bool, "reason": str} or None (no verdict). Never guesses a pass."""
    try:
        v = json.loads(text.strip())
    except (ValueError, AttributeError):
        return None
    if not isinstance(v, dict) or not isinstance(v.get("pass"), bool) or not isinstance(v.get("reason"), str):
        return None
    return v


def check(run: Run, task: dict, cwd: Path) -> dict:
    c = (task.get("extra") or {}).get("check") or {}
    checks = code_checks(c, cwd)
    if any(not x["pass"] for x in checks):  # caught by code: no model needed
        verdict = False
    else:
        ev = json.dumps({k: c[k] for k in ("code", "tests", "numbers", "quotes") if k in c})[:2500]
        msgs = [{"role": "system", "content": "You check another model's work. Reply only with JSON "
                 '{"pass": true|false, "reason": "<one short sentence>"}. Pass only if the answer is correct and '
                 "fully does the task."},
                {"role": "user", "content": f"Task:\n{task['prompt'][:1500]}\n\nAnswer:\n{str(c.get('answer', ''))[:2500]}"
                 + (f"\n\nEvidence:\n{ev}" if checks else "")
                 + (f"\n\nSource text:\n{str(c.get('source_text', ''))[:1500]}" if c.get("source_text") else "")}]
        try:
            r = steered(run, {"messages": msgs, "max_tokens": 120, "temperature": 0,
                              "chat_template_kwargs": {"enable_thinking": False},
                              "response_format": {"type": "json_object", "schema": JUDGE_SCHEMA}}, timeout=300)
            text = r["choices"][0]["message"]["content"] or ""
        except Preempted:
            raise
        except Exception as e:
            text = f"error {e!r}"
        v = parse_verdict(text)
        checks.append({"name": "judge", "pass": v["pass"] if v else None,
                       "detail": v["reason"][:200] if v else "no verdict: " + text[:120]})
        verdict = v["pass"] if v else None  # malformed judge output is no verdict, never a pass
    return {"ok": True, "verified": verdict is True, "verdict": verdict, "checks": checks,
            "result": json.dumps({"pass": verdict, "checks": checks})}


CTX_CACHE = HOME / "geeg" / "ctx_cache.db"  # work-item blocks this phone holds (ctxjobs.BlockCache, 64 MB)


def part(run: Run, task: dict) -> dict:
    """A part of a bigger job: context blocks (full or by hash from this phone's cache) + the part's text, the
    prompt built the one fixed way (ctxjobs.build_prompt) so the model server's prompt cache reuses the prefix."""
    import ctxjobs
    x = task.get("extra") or {}
    cache = ctxjobs.BlockCache(CTX_CACHE)
    try:
        texts, missing = ctxjobs.assemble(x.get("context") or [], cache)
        held = cache.hashes()
    finally:
        cache.close()
    if missing:
        return {"ok": False, "verified": False, "result": f"missing {len(missing)} context blocks",
                "ctx_missing": missing, "ctx_held": held}
    msgs = ctxjobs.build_prompt(ctxjobs.SYSTEM[task["type"]], texts, task["prompt"])
    for n in x.get("notes") or []:  # notes said before the phone took the part
        msgs.append(note_turn([n], writing=False))
    r = steered(run, {"messages": msgs, "max_tokens": int(x.get("max_tokens") or 600), "temperature": 0.2,
                      "cache_prompt": True, "chat_template_kwargs": {"enable_thinking": False}})
    t = r.get("timings", {})
    run.prompt_tokens += int(t.get("prompt_n", 0)); run.gen_tokens += int(t.get("predicted_n", 0))
    run.gen_time += float(t.get("predicted_ms", 0)) / 1000
    ans = r["choices"][0]["message"]["content"] or ""
    return {"ok": bool(ans.strip()), "verified": False, "result": ans, "ctx_held": held,
            "cached_tokens": int(t.get("cache_n", 0)), "new_prompt_tokens": int(t.get("prompt_n", 0))}


def reasoning(run: Run, task: dict) -> dict:
    think = task["template"] == "think"
    sys_msg = "Solve the problem. Be careful and check your work. End with one line: 'ANSWER: <answer>'."
    notes = memory_for(task, ("lesson",), task["prompt"], limit=2)
    if notes:
        run.tool("work_memory", f"{len(notes)} items")
        sys_msg += "\n\nLessons from earlier problems:\n" + "\n".join("- " + n["text"] for n in notes)
    if (task.get("extra") or {}).get("hint"):
        sys_msg += "\n\nTip: " + task["extra"]["hint"]
    msgs = [{"role": "system", "content": sys_msg}, {"role": "user", "content": task["prompt"]}]
    r = steered(run, {"messages": msgs, "max_tokens": 2500 if think else 700, "temperature": 0.2,
                      "chat_template_kwargs": {"enable_thinking": think}}, timeout=1500)
    t = r.get("timings", {})
    run.prompt_tokens += int(t.get("prompt_n", 0)); run.gen_tokens += int(t.get("predicted_n", 0))
    run.gen_time += float(t.get("predicted_ms", 0)) / 1000
    ans = r["choices"][0]["message"].get("content") or ""
    m = re.findall(r"ANSWER:\s*(.+)", ans)
    return {"ok": bool(m), "verified": False, "result": ans[-3000:], "answer": m[-1].strip() if m else ""}


def multistep(run: Run, task: dict, cwd: Path) -> dict:
    """search -> read -> write and run a script with what was found -> summary with the source."""
    found = research(run, dict(task, template="search-read-cite"))
    if not found.get("sources"):
        return found
    code_task = dict(task, template="write-test-fix", prompt=(
        f"{task['prompt']}\n\nWhat the web search found:\n{found['result'][:1500]}\n\n"
        "Write the script this task asks for, using these facts. Print the final result on a line 'RESULT: ...'."))
    code = coding(run, code_task, cwd)
    m = re.findall(r"RESULT:\s*(.+)", code["result"])
    summary = (f"{found['result'][:1500]}\n\nScript result: {m[-1] if m else '(none)'}\n"
               + "\n".join(f"[{s['n']}] {s['url']}" for s in found["sources"]))
    return {"ok": code["ok"], "verified": bool(found["verified"] and code["ok"] and m), "result": summary,
            "sources": found["sources"], "files": code.get("files"), "answer": m[-1].strip() if m else ""}


def shell_task(run: Run, task: dict, cwd: Path) -> dict:
    rc, out = shell(run, task["prompt"], cwd, timeout=300, root=task.get("root", False))
    return {"ok": rc == 0, "verified": rc == 0, "result": f"exit {rc}\n{out}"}


# ---------- device facts ----------
def temps() -> tuple[float | None, float | None]:
    cpu = None
    for z in Path("/sys/class/thermal").glob("thermal_zone*/temp"):
        try:
            v = int(z.read_text().strip())
            v = v / 1000 if v > 1000 else v / 10 if v > 150 else v
            if 0 < v < 130:
                cpu = max(cpu or 0, v)
        except (OSError, ValueError):
            pass
    try:
        bat = int(Path("/sys/class/power_supply/battery/temp").read_text()) / 10
    except (OSError, ValueError):
        bat = None
    return cpu, bat


def log_db() -> sqlite3.Connection:
    db = sqlite3.connect(DB)
    db.execute("CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, task INTEGER, type TEXT, model TEXT, "
               "template TEXT, prompt TEXT, tools TEXT, prompt_tokens INTEGER, gen_tokens INTEGER, gen_tps REAL, "
               "seconds REAL, cpu_c REAL, battery_c REAL, ok INTEGER, verified INTEGER, result TEXT, at REAL, sent INTEGER)")
    # older agents kept every job's prompt and result here: drop that text (H4)
    db.execute("UPDATE log SET prompt=NULL, result=NULL, tools=NULL WHERE prompt IS NOT NULL OR result IS NOT NULL")
    db.commit()
    return db


def work(task: dict) -> dict:
    run = Run()
    run.task = task
    WANT_MODEL[:] = [w for w in [(task.get("extra") or {}).get("want_model")] if w]
    task["_used"] = []  # work-memory items this job used (shared with sub-steps)
    cwd = WORK / str(task["task"])
    cwd.mkdir(parents=True, exist_ok=True)
    (cwd / "packet.json").write_text(json.dumps(task))  # what this job was given; removed by finish()
    for fl in (task.get("extra") or {}).get("files") or []:  # task files from the packet
        name = re.sub(r"[^A-Za-z0-9._-]", "_", str(fl.get("name", "")))[:100].lstrip(".") or "file"
        (cwd / name).write_text(str(fl.get("text", "")))
    t0 = time.time()
    try:
        if task["type"] == "research":
            out = research(run, task)
        elif task["type"] == "coding":
            out = coding(run, task, cwd)
        elif task["type"] == "reasoning":
            out = reasoning(run, task)
        elif task["type"] == "multistep":
            out = multistep(run, task, cwd)
        elif task["type"] == "check":
            out = check(run, task, cwd)
        elif task["type"].endswith("_part"):
            out = part(run, task)
        else:
            out = shell_task(run, task, cwd)
    except Preempted as e:
        out = {"ok": False, "verified": False, "preempted": True, "result": f"stopped: {e}"}
        if "cfg" in str(e):
            out["cancelled"] = True
    except Exception as e:  # report, never die
        out = {"ok": False, "verified": False, "result": f"agent error: {e!r}"[:2000]}
    cpu, bat = temps()
    out.update({"task": task["task"], "used": task.get("_used", []), "tools": run.tools, "calls": run.calls,
                "notes_taken": len(run.notes), "prompt_tokens": run.prompt_tokens,
                "gen_tokens": run.gen_tokens, "gen_tps": round(run.gen_tokens / run.gen_time, 2) if run.gen_time else None,
                "seconds": round(time.time() - t0, 1), "cpu_c": cpu, "battery_c": bat})
    db = log_db()  # the log row keeps no job text: no prompt, no result, tool names only (H4)
    db.execute("INSERT INTO log (task, type, model, template, prompt, tools, prompt_tokens, gen_tokens, gen_tps, seconds, "
               "cpu_c, battery_c, ok, verified, result, at, sent) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
               (task["task"], task["type"], task.get("model"), task["template"], None,
                json.dumps([t["tool"] for t in run.tools]),
                out["prompt_tokens"], out["gen_tokens"], out["gen_tps"], out["seconds"], cpu, bat,
                int(bool(out["ok"])), int(bool(out["verified"])), None, time.time()))
    db.commit()
    db.close()
    return out


def llm_up() -> bool:
    try:
        req = urllib.request.Request(CONF["llm"] + "/health", headers={"Authorization": f"Bearer {CONF['token']}"})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read()).get("status") == "ok"
    except Exception:
        return False


def ready() -> bool:
    """Take work only when the model server answers (the memory guard may have stopped it) and the phone
    isn't cooling down."""
    return llm_up() and not COOLING_FLAG.exists()


def finish(task: dict, cwd: Path) -> None:
    """A job's packet and inputs don't outlive it: only the log row and the result are kept."""
    import shutil
    shutil.rmtree(cwd, ignore_errors=True)


def main() -> None:
    url, me = CONF["coordinator"], {"id": CONF["id"]}
    idle = 5
    synced = 0.0
    while not (HOME / "geeg" / "agent.disable").exists():
        if not ready():
            time.sleep(20)
            continue
        if time.time() - synced > 600:  # shared lesson pool: at start, on reconnect, and every 10 min
            try:
                sync_pool(url, me)
                synced = time.time()
            except Exception:
                pass
        try:
            task = post(url + "/agent/next", me, CONF["token"])
        except Exception:
            time.sleep(15)  # laptop off or USB link not up yet
            continue
        if not task:
            time.sleep(idle)
            continue
        out = work(task)
        finish(task, WORK / str(task["task"]))
        for _ in range(20):  # keep the result until the coordinator has it
            try:
                post(url + "/agent/result", {**me, **out}, CONF["token"])
                db = log_db()
                db.execute("UPDATE log SET sent=1 WHERE task=?", (task["task"],))
                db.commit()
                db.close()
                synced = 0.0  # pull the pool again: this job's lessons (and others') are in it now
                break
            except Exception:
                time.sleep(15)


if __name__ == "__main__":
    main()
