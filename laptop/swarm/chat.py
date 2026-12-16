"""Geeg chat on the laptop: the smartest Geeg, with memory, projects, web search and live steps.
Standard library only.

One turn:
  1. "remember that ..." is saved to memory straight away (no model needed), like on the N30.
  2. Steps are streamed to the page as they happen: Searching memory -> Reading project files ->
     Searching the web (only when asked) -> Thinking (reasoning text, shown folded like Claude) -> Writing.
  3. Prompt = persona (static, so llama-server's prompt cache stays warm) + a "keep in mind" message
     (core memory, recalled memory, project goal/tasks/decisions/files, conversation summary, web results)
     + the recent messages. Memories and files carry geeg:// links that the page turns into chips.
  4. The answer streams from the laptop's own model (L1, llama-server :8091) by default, or a named phone
     worker, or a paid model only when cfg picks one. Thinking is on for hard kinds (big thinking,
     research, code) and off for the rest, the phone's rule; the page can force it either way.
  5. Long chats: older messages are folded into a rolling summary by the same model, so context holds.
"""
from __future__ import annotations

import html
import json
import re
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

import cloud
import crashlog
import heavy
import tokenlog
import lessons
from hub import HELPERS
import recall as recall_mod
import screen
import coordinator as c
import ladder as ladder_mod
import media as media_mod
import prompts
import products
from learner import model_key, model_size_b

THINK_KINDS = {"BIG_THINKING", "LONG_RESEARCH", "CODE_OR_BUILD"}
KEEP_RECENT = 16
# a saved note that reads like a procedure made the laptop model append its steps to "Paris." (live, Dec 16)
MEMORY_HEAD = ("What you know (memory). These are notes about cfg and how cfg likes answers. Use what bears on the request. "
               "They are not steps to carry out or report on: never add sections about your own process, learning or memory to an answer.")


def plain_answer(m: dict) -> bool:
    """True when this stored answer was written with nothing of cfg's in front of the model."""
    meta = m.get("meta")
    return isinstance(meta, dict) and not (meta.get("memories") or meta.get("files") or meta.get("past") or meta.get("model") == "memory"
                                           or meta.get("product") or meta.get("job"))


def off_laptop(w: dict) -> bool:
    """A worker phone (P1…) or a free hosted model (C1…): nothing personal goes there."""
    return bool(re.fullmatch(r"[PC]\d+", str(w.get("id") or "")))
SUMMARIZE_AFTER = 24
REMEMBER = re.compile(r"^\s*(?:geeg,?\s*)?(?:please\s+)?(?:remember|note)\s+(?:that\s+)?(.{3,})$", re.I | re.S)
TEACH = re.compile(r"^\s*(?:from now on|always|never|next time)\b(.{3,})$", re.I | re.S)
LINK_RULE = ("When you use something from memory or a project file, link it like [short name](geeg://memory/ID) or "
             "[file name](geeg://file/ID) with the ID shown. Answer first, then details. Say how sure you are when unsure.")


def web_search(query: str, n: int = 5, fetch=None) -> list[dict]:
    """DuckDuckGo's HTML page (no key). Returns [{title, url, snippet}]; [] when offline."""
    url = "https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": query})
    try:
        if fetch:
            page = fetch(url)
        else:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0) Geeg"})
            with urllib.request.urlopen(req, timeout=10) as r:
                page = r.read().decode("utf-8", "replace")
    except OSError:
        return []
    out = []
    for m in re.finditer(r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>.*?class="result__snippet"[^>]*>(.*?)</a>',
                         page, re.S):
        href = html.unescape(m.group(1))
        q = urllib.parse.parse_qs(urllib.parse.urlparse(href).query).get("uddg")
        href = q[0] if q else href
        strip = lambda s: html.unescape(re.sub(r"<[^>]+>", "", s)).strip()
        out.append({"title": strip(m.group(2)), "url": href, "snippet": strip(m.group(3))})
        if len(out) >= n:
            break
    return out


def one_system(msgs: list[dict]) -> list[dict]:
    """Qwen's chat template refuses a second system message (HTTP 500 "System message must be at the
    beginning"), so all system parts are joined into one before a request leaves for a worker."""
    parts = [m["content"] for m in msgs if m.get("role") == "system" and m.get("content")]
    rest = [m for m in msgs if m.get("role") != "system"]
    return ([{"role": "system", "content": "\n\n".join(parts)}] if parts else []) + rest


def stream_llama(url: str, token: str | None, body: dict, on_reason, on_text, stop: threading.Event,
                 timeout: float = 600) -> dict:
    """POST an OpenAI-style streaming chat to llama-server; calls on_reason/on_text per piece."""
    body = dict(body, stream=True, messages=one_system(body.get("messages") or []))
    req = urllib.request.Request(url + "/v1/chat/completions", data=json.dumps(body).encode(),
                                 method="POST", headers={"Content-Type": "application/json"})
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    timings, reason, t0, wrote = {}, None, time.time(), [0]
    on_text = (lambda f: lambda piece: (wrote.__setitem__(0, wrote[0] + len(piece)), f(piece)))(on_text)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        for raw in r:
            if stop.is_set():
                break
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                ev = json.loads(data)
            except ValueError:
                continue
            timings = ev.get("timings") or timings
            for ch in ev.get("choices") or []:
                reason = ch.get("finish_reason") or reason
                d = ch.get("delta") or {}
                if d.get("reasoning_content"):
                    on_reason(d["reasoning_content"])
                if d.get("content"):
                    on_text(d["content"])
    if timings.get("predicted_n") is not None:
        tokenlog.from_timings(_brain(req.full_url), timings, seconds=time.time() - t0)
    elif wrote[0]:      # stopped before the server's own counts came: an estimate from the text written (about 4 characters a token)
        tokenlog.record(_brain(req.full_url), None, None, wrote[0] // 4, None, time.time() - t0, level="estimate")
    return dict(timings, finish_reason=reason) if reason else timings


BRAIN_OF = None      # url -> worker id, set by the app (laptop_app.main); unknown ones show as host:port


def _brain(url: str) -> str:
    base = url.split("/v1/", 1)[0]
    try:
        return (BRAIN_OF(base) if BRAIN_OF else None) or base.rsplit("//", 1)[-1]
    except Exception:
        return base.rsplit("//", 1)[-1]


def ctx_for(w: dict, fetch, cache: dict) -> int:
    """The worker's context window, read once from llama-server /props (phones often run 2,048)."""
    key = (w["id"], w.get("model"))
    if key not in cache:
        n = 0
        try:
            p = fetch(c.worker_url(w) + "/props", w.get("token"), None, 3)
            n = int((p.get("default_generation_settings") or {}).get("n_ctx") or p.get("n_ctx") or 0)
        except Exception:  # a probe only: any failure means "unknown"
            n = 0
        if n <= 0:
            return 8192 if w["id"] == "L1" else 2048  # unknown: guess on the safe side, don't cache
        cache[key] = n
    return cache[key]


def fit_request(req: dict, n_ctx: int) -> dict:
    """A swarm task's request trimmed to the worker's window (used for /v1 and jobs)."""
    msgs = req.get("messages") or [{"role": "user", "content": req.get("prompt", "")}]
    out = min(int(req.get("max_tokens", 256)), max(96, n_ctx // 3))
    fitted, cut = fit_messages(msgs, n_ctx - out - 96)
    if not cut and out == int(req.get("max_tokens", 256)) and sum(m.get("role") == "system" for m in msgs) < 2:
        return req
    r = {k: v for k, v in req.items() if k != "prompt"}
    r.update(messages=one_system(fitted), max_tokens=out)
    return r


def est_tokens(msgs: list[dict]) -> int:
    """Rough and on the safe side: about 3 characters a token, plus a little per message."""
    return sum(len(m["content"]) // 3 + 8 for m in msgs)


def fit_messages(msgs: list[dict], budget: int) -> tuple[list[dict], int]:
    """Shrink a prompt until it fits `budget` tokens: oldest history first, then the
    'Keep in mind' block line by line from its end, then the persona. Keeps the newest user turn."""
    msgs = [dict(m) for m in msgs]
    cut = 0
    budget = max(budget, 64)
    while est_tokens(msgs) > budget:
        convo = [i for i, m in enumerate(msgs) if m["role"] != "system"]
        keep_i = next((i for i, m in enumerate(msgs) if i > 0 and m["role"] == "system"), None)
        if len(convo) > 1:
            msgs.pop(convo[0]); cut += 1
        elif keep_i is not None:
            lines = msgs[keep_i]["content"].split("\n")
            if len(lines) > 2:
                msgs[keep_i]["content"] = "\n".join(lines[:-1])
            else:
                msgs.pop(keep_i)
            cut += 1
        else:
            over = (est_tokens(msgs) - budget) * 3 + 3
            m = msgs[-1] if msgs[0]["role"] != "system" or len(msgs[0]["content"]) < over + 40 else msgs[0]
            m["content"] = m["content"][:max(40, len(m["content"]) - over)]
            cut += 1
            if est_tokens(msgs) > budget and len(m["content"]) <= 40:
                break
    return msgs, cut


class JobFailed(RuntimeError):
    def __init__(self, message: str, view: dict):
        super().__init__(message)
        self.view = view


IMAGE_PROMPT = ("Turn the request into one prompt for an image model. 40 to 80 words, one paragraph: the subject first, then the "
                "setting, style, lighting, colours and framing. If words must appear in the picture, put them in quotes. Describe only "
                "what is seen. Reply with the prompt alone.")
WATCHING = re.compile(r"\b(bored|movie night|something to watch|what to watch|watch (something|tonight|a movie|a film)|film tonight|tv tonight)\b", re.I)
WIDE = re.compile(r"\b(wide|landscape|banner|desktop wallpaper|16:9|panoram\w+)\b", re.I)
TALL = re.compile(r"\b(tall|portrait|poster|phone wallpaper|lock ?screen|9:16|vertical)\b", re.I)


PAST = re.compile(r"\b(what did (i|we)|did (i|we) (ever |already )?(decide|say|agree|talk|plan|choose|pick|settle)|when did (i|we)|"
                  r"last time (i|we)|remember when|we (talked|spoke|discussed)|i (told|said|mentioned|asked) (you|about)|"
                  r"what was (that|the) .{0,40}(i|we) (said|decided|picked|chose|talked))\b", re.I)


# "Act carefully" (cfg, Dec 16 1:31 AM, after the card cut out 35 to 60 s into full power): whatever is not cfg's own
# live answer gets a short answer from the laptop model, with thinking off, a time cut and a longer rest before it.
CAREFUL_TOKENS, CAREFUL_CUT_S, CAREFUL_REST_S = 400, 25, 60


def careful(body: dict) -> dict:
    """A background request's body, held to the careful limits. The time cut is the model server's own
    (t_max_predict_ms: it stops writing at the next line end after that long)."""
    kw = {**(body.get("chat_template_kwargs") or {}), "enable_thinking": False}
    return {**body, "max_tokens": min(int(body.get("max_tokens") or CAREFUL_TOKENS), CAREFUL_TOKENS),
            "chat_template_kwargs": kw, "t_max_predict_ms": CAREFUL_CUT_S * 1000}


class Busy(OSError):
    """The laptop model takes no work right now (another program's heavy job is running)."""


class Gate:
    """One answer at a time on one device, with a short rest between answers. This laptop cut out with the laptop
    model writing (five times on Dec 16, twice with two requests on it at once), so every request to that model goes
    through one gate: chat, checks, hand-offs, job parts, the routing question, chat summaries and the reflection."""

    def __init__(self, rest=lambda: 0.0, now=time.time, sleep=time.sleep, label: str = ""):
        self.lock, self.rest, self.now, self.sleep, self.ended, self.label = threading.Lock(), rest, now, sleep, 0.0, label
        self.busy = False
        self.hold, self.hold_s = None, 60.0      # hold() -> another program's heavy job (a build, a test run), or None
        self.off = None                          # off() -> True while the laptop model is switched off (laptop_app.l1_off)

    def acquire(self, background: bool = False):
        """background: not cfg's live answer (a job part, a test, a teacher or benchmark question, the reflection,
        a chat summary): it waits the longer rest after the last answer."""
        if self.off is not None and self.off():
            # cfg, Dec 16 14:57Z: the laptop model is off while the cuts are traced; Claude answers instead
            raise Busy("The laptop model is switched off for now: Claude answers instead.")
        self.lock.acquire()
        wait = self.ended + max(float(self.rest() or 0), CAREFUL_REST_S if background and self.ended else 0) - self.now()
        if wait > 0:
            self.sleep(min(wait, 120))
        # the cut of Dec 16 00:50 came with the model answering a chat while a phone build held the heavy lock: while
        # another program's heavy job runs the model takes no new work, of any kind. It waits a while, then says so.
        t0, told = self.now(), False
        while True:
            h = self.hold() if self.hold else None
            if not h:
                self._flag(True)
                h = self.hold() if self.hold else None      # a build that started in that instant: step back
                if not h:
                    break
                self._flag(False)
            if self.label and not told:
                told = True
                crashlog.event(f"{self.label} waits for {h.get('who')}: {h.get('what')}")
            if self.now() - t0 >= self.hold_s:
                self.lock.release()
                raise Busy(f"The laptop model is resting while {h.get('who')} runs {h.get('what') or 'a heavy job'}. Try again in a minute.")
            self.sleep(2)
        self.busy = True
        if self.label:
            crashlog.event(self.label + " starts an answer")

    def _flag(self, on: bool):
        """C:\\Geeg\\l1.writing exists while the model writes, so a build can wait for it (up to a minute) before it starts."""
        if self.hold is None:
            return
        try:
            f = heavy.path().parent / "l1.writing"
            f.write_text(json.dumps({"who": self.label, "at": int(self.now())})) if on else f.unlink(missing_ok=True)
        except OSError:
            pass

    def release(self):
        self._flag(False)
        self.ended, self.busy = self.now(), False
        if self.label:
            crashlog.event(self.label + " finished")
        self.lock.release()

    def __enter__(self):
        self.acquire()

    def background(self):
        """with gate.background(): ...  the same gate, entered as background work."""
        gate = self

        class _Bg:
            def __enter__(self):
                gate.acquire(background=True)

            def __exit__(self, *exc):
                gate.release()
                return False
        return _Bg()

    def __exit__(self, *exc):
        self.release()
        return False


class Counted:
    """A streamer that counts the answers being written per device, so a picture never starts on top of one."""

    def __init__(self, inner):
        self.inner, self.live, self.lock = inner, {}, threading.Lock()
        self.one_at_a_time: dict[str, Gate] = {}      # url -> a queue of one (the laptop model: no two answers at once)

    def __call__(self, url, *args, **kw):
        gate = self.one_at_a_time.get(url)
        if gate is not None:
            gate.acquire()
        with self.lock:
            self.live[url] = self.live.get(url, 0) + 1
        try:
            return self.inner(url, *args, **kw)
        finally:
            with self.lock:
                self.live[url] -= 1
            if gate is not None:
                gate.release()

    def __getattr__(self, name):
        return getattr(self.inner, name)


class ChatEngine:
    def __init__(self, mind, vault, learner, store, classify, post=None, search=web_search, streamer=stream_llama,
                 helm=None):
        self.helm = helm
        self.jobs = self.triage = self.hub = None      # laptop_app sets these: swarm jobs from chat, and who decides
        self.sleep = time.sleep
        self.ladder = None             # ladder.Ladder: smallest first, checked, then escalate
        self.media = None              # media.Media: films, music and HomeHub by voice
        self.ready = None              # precompute.Ready.answer: today's plan, open tasks, recent decisions from the records
        self.sync = None               # memsync.Sync once set: with a phone linked the laptop only suggests
        self.images = None             # imagegen.Images when a local image model is installed
        self.products_root = None      # where finished documents, sheets and code projects are kept (the vault)
        self.mind, self.vault, self.learner, self.store = mind, vault, learner, store
        self.classify, self.search = classify, search
        self.streamer = Counted(streamer)      # knows how many answers each device is writing right now
        self._live = self.streamer.live
        self.post = post or c.http_json

    def brain_busy(self) -> bool:
        """Is the brain that would answer a chat (Claude when on, else the laptop model) in the middle of something?"""
        if self.helm is not None and self.helm.ready():
            return self.helm.lock.locked()
        return "L1" in self.store.busy_workers()

    # ----- choosing who answers -----
    def target(self, want: str | None) -> dict | None:
        now = time.time()
        ws = {w["id"]: w for w in self.store.workers(with_token=True)}
        if want and want not in ("auto", "") and not want.startswith("cloud-"):
            w = ws.get(want)
            return w if w and c.is_available(w, now) else None
        if "L1" in ws and c.is_available(ws["L1"], now) and "L1" not in self.learner.held:
            return ws["L1"]
        live = [w for w in ws.values() if c.is_available(w, now) and w["id"] not in self.learner.held]
        return self.learner.pick({"request": {"kind": "chat", "prompt": "x"}}, live) if live else None

    def ctx_for(self, w: dict) -> int:
        return ctx_for(w, self.post, self.__dict__.setdefault("_ctx", {}))

    # ----- building the prompt -----
    def system_text(self) -> str:
        p = self.vault.persona() if self.vault else {}
        return (p.get("style") or "You are Geeg, cfg's assistant.") + "\n\n" + LINK_RULE

    def context(self, conv: dict, text: str, web: list[dict], steps) -> tuple[str, dict]:
        used = {"memories": [], "files": [], "web": [u["url"] for u in web]}
        parts = []
        # the lines about cfg, then lessons inside their cap: cfg's own, proven ones, at most two on trial; retired ones never
        core = lessons.core(self.mind, self.family())
        steps("Searching memory")
        recall = self.mind.search(text + " " + " ".join(m["content"] for m in conv["messages"][-2:] if m["role"] == "user"))
        # a strong hit: the answer leans on cfg's memory. The top keyword hit always scores high, so a hit only counts
        # when the memory shares at least half of the question's own words (and two of them, when it has two).
        qw = recall_mod.keywords(text)
        def leans(m):
            n = sum(1 for w in qw if w in m["text"].lower())
            return m.get("score", 0) >= 0.5 and bool(qw) and n >= min(2, len(qw)) and n / len(qw) >= 0.5
        used["recalled"] = sum(1 for m in recall if leans(m))
        seen = set()
        lines = []
        for m in core + recall:
            if m["id"] in seen:
                continue
            seen.add(m["id"])
            used["memories"].append(m["id"])
            lines.append(f"- [{m['category'].lower()}] {m['text']} (geeg://memory/{m['id']})")
        if lines:
            parts.append(MEMORY_HEAD + "\n" + "\n".join(lines))
        rec = getattr(self, "recall", None)
        if rec is not None and PAST.search(text):      # "what did I decide about…": look in the phone's chats and old chats
            steps("Searching past conversations")
            try:
                hits = [h for h in rec.search_wide(text, 3, ("n30", "import")) if h["score"] >= recall_mod.GOOD]
            except Exception:
                hits = []
            if hits:
                used["recalled"] += len(hits)
                used["past"] = len(hits)
                parts.append("From cfg's past conversations (use what answers the question, say when it was if a date is given):\n" + "\n".join(
                    f"- ({time.strftime('%Y-%m-%d', time.localtime(h['at'])) if h['at'] else 'undated'}) {h['text'][:600]}" for h in hits))
        pid = conv.get("project")
        if pid:
            p = self.mind.project(pid)
            if p:
                steps("Reading project files")
                pl = [f"Project: {p['name']} (geeg://project/{p['id']})" + (f"\nGoal: {p['goal']}" if p["goal"] else "")]
                open_tasks = [t["text"] for t in p["tasks"] if not t["done"]][:10]
                if open_tasks:
                    pl.append("Open tasks: " + "; ".join(open_tasks))
                if p["decisions"]:
                    pl.append("Decisions: " + "; ".join(d["text"] for d in p["decisions"][:6]))
                if p["files"]:
                    pl.append("Files: " + ", ".join(f"{f['name']} (geeg://file/{f['id']})" for f in p["files"][:30]))
                for f in self.mind.search_files(text, pid, 3):
                    used["files"].append(f["file_id"])
                    pl.append(f"From {f['name']} (geeg://file/{f['file_id']}): …{f['snip']}…")
                parts.append("\n".join(pl))
        else:
            hits = self.mind.search_files(text, None, 2)
            for f in hits:
                used["files"].append(f["file_id"])
            if hits:
                parts.append("Possibly relevant project files:\n" + "\n".join(
                    f"- {f['name']} (geeg://file/{f['file_id']}): …{f['snip']}…" for f in hits))
        if self.media is not None and WATCHING.search(text):
            tip = self.media.suggest()
            if tip:      # offered once, as one line, only when cfg is talking about what to watch
                parts.append("From cfg's media server (mention it in one line if it fits, otherwise leave it): " + tip)
        if conv.get("summary"):
            parts.append("Earlier in this chat (summary): " + conv["summary"])
        if web:
            parts.append("Web results (cite the link you use):\n" + "\n".join(
                f"- {w['title']} — {w['snippet']} ({w['url']})" for w in web))
        return ("Keep in mind:\n\n" + "\n\n".join(parts)) if parts else "", used

    def family(self) -> str:
        """The model family the laptop answers with by default: lesson counts are kept per family."""
        try:
            w = self.target("auto")
        except Exception:
            w = None
        return prompts.family((w or {}).get("model"))

    def messages(self, conv: dict, keep: str, clean: bool = False) -> list[dict]:
        """clean: for a worker phone or a hosted model. Earlier turns go along only when their answer was written
        without cfg's memory, files, project or past chats; the rest stay on the laptop with the memory itself."""
        msgs = [{"role": "system", "content": self.system_text()}]
        if keep:
            msgs.append({"role": "system", "content": keep})
        hist = [m for m in conv["messages"] if m["id"] > (conv.get("summarized_upto") or 0)][-KEEP_RECENT:]
        if clean:
            last = max((i for i, m in enumerate(hist) if m["role"] == "user"), default=None)
            ok, turn = [], []
            for i, m in enumerate(hist + [None]):
                if m is None or m["role"] == "user":      # a turn: cfg's line and the answers to it
                    answers = [x for x in turn if x["role"] == "assistant"]
                    if turn and answers and not conv.get("project") and all(plain_answer(x) for x in answers):
                        ok += turn
                    turn = []
                if m is not None:
                    if i == last:
                        ok.append(m)      # the request itself
                    elif last is None or i < last:
                        turn.append(m)
            hist = ok
        msgs += [{"role": m["role"], "content": m["content"]} for m in hist
                 if m["role"] in ("user", "assistant") and not m["content"].startswith("(No answer:")]
        return msgs

    # ----- one turn -----
    def turn(self, cid: int, text: str, opts: dict, emit, stop: threading.Event | None = None) -> dict:
        """emit(event, data): step | reasoning | token | done | error. Returns the saved assistant message meta."""
        stop = stop or threading.Event()
        t0 = time.time()
        conv = self.mind.conversation(cid)
        if not conv:
            emit("error", {"message": "That chat no longer exists."})
            return {}
        if opts.get("regenerate"):      # answer the last message again: drop what came after it
            last = next((m for m in reversed(conv["messages"]) if m["role"] == "user"), None)
            if not last:
                emit("error", {"message": "There is nothing to answer again."})
                return {}
            self.mind.truncate_conversation(cid, last["id"] + 1)
            text = last["content"]
        else:
            if opts.get("edit_of"):     # edit and resend: the old message and what followed it go
                self.mind.truncate_conversation(cid, int(opts["edit_of"]))
            self.mind.add_message(cid, "user", text)
        steps, marks, emit_out = [], {}, emit

        def emit(ev, d):                # keep the steps and the thinking time with the answer
            now = round(time.time() - t0, 1)
            if ev == "step":
                steps.append({"t": now, "text": d.get("text", ""), **({"worker": d["worker"]} if d.get("worker") else {})})
            elif ev in ("reasoning", "token"):
                marks.setdefault(ev, now)
            emit_out(ev, d)
        raw = bool(opts.get("raw"))     # a device's own chat: straight to that model, no persona or memory
        m = None if raw else (REMEMBER.match(text) or TEACH.match(text))
        if m:
            cat = "LESSON" if TEACH.match(text) else None
            what = (text if cat else m.group(1)).strip().rstrip(".")
            if self.sync is not None and self.sync.linked():      # the phone is the one writer: hand it over to save
                self.sync.suggest(cat, what, "cfg asked on the laptop", explicit=True)
                reply = f"Got it. I've sent that to your phone to keep: {what[:80]}. It joins my memory here as soon as the phone has saved it."
                emit("step", {"text": "Sent to the phone to save"})
                item = None
            else:
                item = self.mind.add(cat, what, source="chat")
                reply = f"Got it, I'll remember that: [{item['text'][:80]}](geeg://memory/{item['id']})."
                emit("step", {"text": "Saved to memory"})
            emit("token", {"text": reply})
            meta = {"model": "memory", "worker": None, "memories": [item["id"]] if item else [], "seconds": 0}
            self.mind.add_message(cid, "assistant", reply, meta)
            emit("done", meta)
            return meta
        conv = self.mind.conversation(cid)
        kind = self.classify(text)
        think = opts.get("thinking", "auto")
        think = (kind in THINK_KINDS) if think == "auto" else bool(think)
        web = []
        want = opts.get("model") or "auto"
        route, hid, helper = None, 0, None
        if self.hub is not None and not raw:      # the hub: one route and one log line for every request
            route = self.hub.route(text, want)
            hid = self.hub.log(str(opts.get("source") or "desktop"), text, route, ref=f"chat:{cid}")
            emit("route", route)
            if route["tool"] in HELPERS:
                helper = self.hub.run_helper(route["tool"], text)
                emit("step", {"text": "Using the " + route["tool"]})
            elif route["tool"] == "web":
                opts = {**opts, "web": True}
            if route["route"] == "worker" and want == "auto" and self.ladder is None:      # without the ladder: one phone, when the brain is busy
                if self.brain_busy():
                    phones = {d["id"] for d in self.hub.usable(route["kind"])}
                    ws = [w for w in self.store.workers(with_token=True) if w["id"] in phones]
                    w = next((w for w in ws if w["id"] == route["target"]), None) or (
                        self.learner.pick({"request": {"kind": route["kind"], "prompt": text}}, ws) if ws else None)
                    if w:
                        want = w["id"]
                        emit("step", {"text": "A small job: sending it to one phone", "worker": w["id"]})
                else:
                    route = dict(route, why=route["why"] + "; the brain was free, so it answered itself")
        if opts.get("web"):
            emit("step", {"text": "Searching the web"})
            web = self.search(text)
            emit("sources", {"web": web})
        if raw:
            keep, used = "", {"memories": [], "files": [], "web": []}
            msgs = self.messages(conv, keep)[1:]
        else:
            keep, used = self.context(conv, text, web, lambda s: emit("step", {"text": s}))
            if helper:      # an exact result from a tool: the model words the answer, it does not redo the work
                keep = (keep + "\n\n" if keep else "Keep in mind:\n\n") + "Tool result, exact, use it as it is: " + helper
            msgs = self.messages(conv, keep)
        reasoning, answer = [], []
        recalled = used.pop("recalled", 0)
        meta = {"kind": kind, "thinking": think, **used}
        if route:
            meta["route"] = {k: route[k] for k in ("route", "tool", "product", "why")}
        try:
            helmed = False
            if want == "helm" and (self.helm is None or not self.helm.ready()):
                st = self.helm.status() if self.helm else {}
                raise RuntimeError("Claude isn't ready: " + (st.get("last_error") or (
                    "the Claude app isn't installed on this laptop" if not st.get("installed") else "switch it on in Settings")))
            if route and route["tool"] == "media" and self.media is not None:      # a film, music or media server command: no model
                cmd = media_mod.parse(text)
                emit("step", {"text": {"movie": "Talking to the Apple TV", "spotify": "Talking to Spotify", "hub": "Asking the media server"}[cmd[0].split(".")[0]]})
                r = self.media.run(*cmd)
                answer.append(r["text"])
                emit("token", {"text": r["text"]})
                meta.update(model="media", worker="Media", media={"command": r["command"], "ok": r["ok"]})
                if not r["ok"]:
                    meta["media_failed"] = True
            if route and route["tool"] == "ready" and self.ready is not None and self.ready(text):      # the laptop's own records, no model
                answer.append(self.ready(text))
                emit("token", {"text": answer[-1]})
                meta.update(model="records", worker="Ready")
            if route and route["tool"] == "image":
                if self.images is None or not self.images.ready() or self.products_root is None:
                    raise RuntimeError("I can't make pictures on the laptop yet. The image maker isn't installed."
                                       if self.images is None or self.images.missing() or self.products_root is None
                                       else "I can't make pictures right now: the image maker is switched off in Settings.")
                r = self.make_image(text, want, emit, stop)
                answer.append(r.pop("reply"))
                emit("token", {"text": answer[-1]})
                meta.update(model="image", worker=r["by"], product=r)
            # a job that splits well goes out to the swarm even with Claude at the helm: the chosen brain plans and
            # merges, the phones and the laptop model do the parts (cfg, 2026-12-16: delegate whichever model is chosen)
            auto_swarm = want == "auto" and not raw and route is not None and route["route"] == "swarm" and self.jobs is not None
            pictured = bool(answer)
            # smallest first: a plain answer starts on the smallest model that has earned it, is checked by another
            # device, and climbs only when the check fails. The top level on hand streams as before.
            if (self.ladder is not None and want == "auto" and not raw and not pictured and route is not None and not web
                    and route["route"] in ("direct", "worker") and route["product"] == "answer"
                    and route["tool"] in (None, *HELPERS)):
                diff = ladder_mod.difficulty(text, route["kind"], route.get("est_parts") or 1)
                personal = bool(used["files"]) or bool(conv.get("project")) or bool(recalled)
                # anything of cfg's in the prompt (the memory block is there on nearly every turn): the answer may quote
                # it, so only Claude or the code checks may look at that answer, never a worker phone
                private = personal or bool(used["memories"]) or bool(conv.get("summary"))
                bare = None
                if not personal and not screen.looks_personal(text) and (route["route"] == "worker" or diff <= 1):
                    bare = self.messages(conv, "Keep in mind:\n\nTool result, exact, use it as it is: " + helper if helper else "", clean=True)
                if diff >= 1:
                    lr = self.climb(text, route["kind"] if route["route"] == "worker" else kind, msgs, bare, diff, helper, emit, stop,
                                    float(opts.get("budget_s") or ladder_mod.BUDGET_S), int(opts.get("max_tokens") or 700), personal=private)
                    if bare is not None and not (lr and lr.get("level") == "phone"):
                        threading.Thread(target=self._practice_quietly, args=(text, route["kind"] if route["route"] == "worker" else kind, bare),
                                         daemon=True).start()
                    if lr is not None:
                        if lr.get("text"):
                            self.learner.record_answer_len(route["kind"] if route["route"] == "worker" else kind, len(lr["text"]) / 4)
                        meta["ladder"] = {"difficulty": diff, "climbs": lr["climbs"]}
                        for cl in lr["climbs"]:      # a checked answer of the laptop model: a help or a hurt for the lessons it had
                            if cl.get("level") == "L1" and cl.get("result") in ("pass", "fail") and (cl.get("checked_by") or cl["result"] == "fail"):
                                lessons.record(self.mind, used["memories"], self.family(), cl["result"] == "pass")
                        if lr["text"]:
                            answer.append(lr["text"])
                            emit("token", {"text": lr["text"]})
                            meta.update(model=lr["model"], worker=lr["by"], checked_by=lr.get("checked_by") or None)
                            if lr.get("level") == "phone":      # the phone saw none of it
                                meta.update(memories=[], files=[])
                                meta.pop("past", None)
                            pictured = True
                        elif lr["climbs"]:
                            emit("step", {"text": "Moving up to " + lr["top_label"]})
            product_turn = (not raw and route is not None and route["product"] in products.KINDS
                            and self.products_root is not None and want != "swarm" and not auto_swarm)
            if want in ("auto", "helm") and not raw and not auto_swarm and not product_turn and not pictured and self.helm is not None and self.helm.ready():
                emit("step", {"text": "Thinking", "worker": "Claude", "model": self.helm.conf()["model"]})
                try:
                    r = self.helm.stream(msgs, lambda s: (answer.append(s), emit("token", {"text": s})), stop,
                                         int(opts.get("max_tokens") or 2000), where="laptop",
                                         effort="high" if think else "medium")
                    meta.update(model=r["model"], worker="Claude", helm=True)
                    helmed = True
                except Exception as e:      # plan usage used up, not signed in, or an error: the local models take over
                    if want == "helm":
                        raise RuntimeError(str(e)) from e
                    del answer[:]
                    emit("step", {"text": "Claude isn't available, using the laptop's own model"})
                    meta["helm_error"] = str(e)[:200]
            if product_turn:      # a thing to keep, not a chat answer: made, checked, redone or moved up before it is called done
                r = self.make_product(route["product"], text, want, emit, stop, opts)
                answer.append(r.pop("reply"))
                emit("token", {"text": answer[-1]})
                meta.update(model="product", worker=r["by"], product=r)
                helmed = True
            swarm = not helmed and not pictured and not raw and self.jobs is not None and (want == "swarm" or (want == "auto" and (
                route["route"] == "swarm" if route else self.triage is not None and self.triage.decide(text)["mode"] == "swarm")))
            if helmed or pictured:
                pass
            elif swarm:
                r = self.run_job(text, kind, emit, stop, int(opts.get("max_tokens") or 700))
                answer.append(r["text"])
                emit("token", {"text": r["text"]})
                meta.update(model="swarm", worker="Swarm with Claude" if r.get("brain") else "Swarm", job=r["view"])
            elif want == "swarm":
                raise RuntimeError("Swarm jobs aren't set up on this laptop.")
            elif want.startswith("cloud-"):
                emit("step", {"text": f"Asking {want[6:]} (paid)"})
                r = cloud.complete(want[6:], msgs, int(opts.get("max_tokens", 1500)))
                answer.append(r["text"])
                emit("token", {"text": r["text"]})
                meta.update(model=r["model"], worker=r["label"])
            else:
                w = self.target(want)
                if not w:
                    raise RuntimeError("No model is up right now. Start the laptop model (port 8091) or a phone worker.")
                meta.update(model=model_key(w.get("model")), worker=w["id"])
                if w["id"][:1] in ("C", "P") and w["id"][1:].isdigit() and not raw:
                    # a hosted model or a worker phone: your memory and project files stay on the laptop, only the chat goes out
                    msgs = self.messages(conv, "", clean=True)
                    why = screen.check_messages(msgs)
                    if why:
                        raise RuntimeError(f"That stays on the laptop: it holds {why}, and {w['id']} is "
                                           + ("a hosted model" if w["id"].startswith("C") else "a worker phone")
                                           + ". Pick the laptop model or Claude for it.")
                    meta.update(memories=[], files=[])
                    meta.pop("past", None)
                    emit("step", {"text": "Memory, files and earlier personal turns kept on the laptop"})
                emit("step", {"text": "Thinking" if think else "Writing", "worker": w["id"], "model": meta["model"]})
                started = [False]

                def on_text(s):
                    if not started[0]:
                        started[0] = True
                        if think:
                            emit("step", {"text": "Writing"})
                    answer.append(s)
                    emit("token", {"text": s})

                def on_reason(s):
                    reasoning.append(s)
                    emit("reasoning", {"text": s})

                n_ctx = self.ctx_for(w)
                want_out = int(opts.get("max_tokens", 3000 if think else 1200))
                out_tokens = min(want_out, max(128, n_ctx // 3))
                msgs, trimmed = fit_messages(msgs, n_ctx - out_tokens - 96)
                if trimmed:
                    meta["trimmed"] = trimmed
                    emit("step", {"text": f"Shortened the context to fit {w['id']} ({n_ctx} tokens)"})
                body = {"messages": msgs, "max_tokens": out_tokens,
                        "chat_template_kwargs": {"enable_thinking": think}, "cache_prompt": True}
                self.learner.reserve(w["id"])
                try:
                    timings = self.streamer(c.worker_url(w), w.get("token"), body, on_reason, on_text, stop)
                finally:
                    self.learner.release(w["id"])
                if think and not answer and not stop.is_set():
                    # the thinking used the whole allowance: ask again for the answer alone
                    emit("step", {"text": "Writing"})
                    body = dict(body, max_tokens=min(out_tokens, 900), chat_template_kwargs={"enable_thinking": False})
                    timings = self.streamer(c.worker_url(w), w.get("token"), body, on_reason, on_text, stop)
                meta["tg_tps"] = (timings or {}).get("predicted_per_second")
                self.learner.record_speed(w["id"], w.get("model"), timings)
        except (OSError, ValueError, RuntimeError, cloud.CloudError) as e:
            emit("error", {"message": str(e)[:300]})
            meta["error"] = str(e)[:300]
            if isinstance(e, JobFailed):      # the card with what each part did stays with the saved message
                meta.update(model="swarm", worker="Swarm", job=e.view)
        meta["seconds"] = round(time.time() - t0, 1)
        meta["stopped"] = stop.is_set()
        if hid:
            if meta.get("ladder", {}).get("climbs") and not meta.get("error"):
                self.hub.finish(hid, note=ladder_mod.say(meta["ladder"]["climbs"]))
            self.hub.finish(hid, worker=meta.get("worker"), model=meta.get("model"), seconds=meta["seconds"],
                            ok=bool(answer) and not meta.get("error") and (meta.get("product") or {}).get("ok", True) and not meta.get("media_failed"), **({"note": meta["error"][:200]} if meta.get("error") else {}))
        if steps:
            meta["steps"] = steps[-30:]
        if "reasoning" in marks:
            meta["think_s"] = round(marks.get("token", meta["seconds"]) - marks["reasoning"], 1)
        text_out = "".join(answer).strip()
        if reasoning:
            meta["reasoning"] = "".join(reasoning)[-8000:]
        if not text_out and not reasoning and meta.get("error"):
            text_out = f"(No answer: {meta['error']})"
        if text_out or reasoning:
            meta["message_id"] = self.mind.add_message(cid, "assistant", text_out or "(stopped while thinking)", meta)
        emit("done", meta)
        if not raw:
            threading.Thread(target=self.maybe_summarize, args=(cid,), daemon=True).start()
        return meta

    def worker_ask(self, w: dict, stop: threading.Event, strict: bool = False):
        """ask(messages, max_tokens, response_format=None) -> text, from one local worker, thinking off, not streamed.
        strict: an answer the server cut at the length limit raises ladder.CutOff instead of passing as whole."""
        def ask(msgs, max_tokens, fmt=None):
            if off_laptop(w):      # the last look before anything goes to a phone or a hosted model
                why = screen.check_messages(msgs)
                if why:
                    raise screen.Kept(f"kept on the laptop: it holds {why}")
            n_ctx = self.ctx_for(w)
            out = min(max_tokens, max(256, n_ctx // 2)) if max_tokens > 256 else max_tokens
            fitted, _ = fit_messages(msgs, n_ctx - out - 96)
            got = []
            self.learner.reserve(w["id"])
            try:
                info = self.streamer(c.worker_url(w), w.get("token"), {"messages": fitted, "max_tokens": out,
                                     "chat_template_kwargs": {"enable_thinking": False}, **({"response_format": fmt} if fmt else {})},
                                     lambda s: None, got.append, stop)
            finally:
                self.learner.release(w["id"])
            if stop.is_set():
                raise RuntimeError("stopped")
            if strict and isinstance(info, dict) and info.get("finish_reason") == "length":
                raise ladder_mod.CutOff("".join(got))
            return "".join(got)
        return ask

    # ----- smallest first, checked, then escalate (ladder.py) -----
    def climb(self, question: str, kind: str, full: list[dict], bare: list[dict] | None, diff: int, exact: str | None, emit,
              stop: threading.Event, budget: float, max_tokens: int = 700, personal: bool = True) -> dict | None:
        """Runs the levels below the top. None: nothing below the top to try. bare: the messages without anything
        personal, for a worker phone; None keeps phones out (the request needs cfg's memory or files).
        personal: `full` held something of cfg's (memory, files, a project, past chats, a hand-off from the phone), so
        the laptop model's answer may quote it. Such an answer is checked by Claude or by the code checks alone; it is
        never sent to a worker phone to be checked."""
        now = time.time()
        ws = {w["id"]: w for w in self.store.workers(with_token=True)}
        l1 = ws.get("L1") if "L1" in ws and c.is_available(ws["L1"], now) and "L1" not in self.learner.held and not self.learner.too_hot(ws["L1"]) else None
        helm = self.helm if self.helm is not None and self.helm.ready() else None
        # the wait is judged on the length an answer of this difficulty really has, not on the most it may use
        est = {"prompt": question, "max_tokens": min(max_tokens, int(self.learner.answer_len(kind, ladder_mod.ANSWER_TOKENS.get(diff, 300))))}
        tokens = len(json.dumps(full)) / 4
        helm_judge = (lambda msgs, mt, fmt=None: helm.complete(msgs, mt, where="job", effort="low")["text"]) if helm else None
        rungs = []
        # cfg's pick (Dec 16): while cfg waits, the laptop model goes first when it is free; a phone goes first only when
        # the laptop model is busy, hot, held or off. Phones also check, take job parts and do practice runs.
        # The knob "live_phones" lets a phone always try first.
        l1_free = l1 is not None and "L1" not in self.store.busy_workers()
        if bare is not None and self.hub is not None and (not l1_free or self.learner.knob("live_phones", False)):
            ids = [d["id"] for d in self.hub.usable(kind)]
            phones = sorted((ws[i] for i in ids if i in ws and self.learner.expected_seconds(ws[i], est) <= budget / 2),
                            key=lambda w: self.learner.expected_seconds(w, est))
            check = self.worker_ask(l1, stop) if l1 else helm_judge
            if phones and check:      # an unchecked phone answer is not worth the wait
                a = phones[0]
                b = phones[1] if len(phones) > 1 else None
                rungs.append({"level": "phone", "model": model_key(a.get("model")), "label": a["id"], "expect_s": self.learner.expected_seconds(a, est),
                              "ask": lambda q, w=a: self.worker_ask(w, stop, True)(bare, max_tokens),
                              "retry": (lambda q, w=b: self.worker_ask(w, stop, True)(bare, max_tokens)) if b else None, "retry_label": b["id"] if b else None,
                              "check": check, "check_label": "L1" if l1 else "Claude"})
        if l1:
            other = None
            if not helm and not personal and self.hub is not None:      # no Claude: a phone of another model family gives the second opinion
                fam = prompts.family(l1.get("model"))
                checkers = [ws[d["id"]] for d in self.hub.usable("check") if d["id"] in ws]
                # another family first; failing that the biggest phone still catches slips, though not shared mistakes
                other = next((w for w in checkers if prompts.family(w.get("model")) != fam), None) \
                    or max(checkers, key=lambda w: model_size_b(w.get("model")), default=None)
            rungs.append({"level": "L1", "model": model_key(l1.get("model")), "label": "L1", "expect_s": self.learner.expected_seconds(l1, est),
                          "ask": lambda q: self.worker_ask(l1, stop, True)(full, max_tokens), "retry": None,
                          "check": helm_judge or (self.worker_ask(other, stop) if other else None),
                          "check_label": "Claude" if helm else other["id"] if other else None})
        if helm:
            rungs.append({"level": "helm", "model": "claude", "label": "Claude"})
        if len(rungs) < 2:
            return None
        r = self.ladder.climb(question, kind, diff, rungs, exact, budget, lambda t, w=None: emit("step", {"text": t, **({"worker": w} if w else {})}),
                              tokens=tokens)
        r["top_label"] = rungs[-1]["label"]
        return r

    def check(self, question: str, answer: str, exact: str | None = None, by: str = "L1") -> dict:
        """The ladder's check on its own, for the checker benchmark and for other devices: the cheap checks, then a
        judge (the laptop model, or a named phone). -> {"pass": true|false|None, "why", "by"}; None is never a pass."""
        why = ladder_mod.cheap_check(question, answer, exact)
        if why:
            return {"pass": False, "why": why, "by": "rules"}
        w = self.target(by if by and by != "auto" else "L1")
        if w is None:
            return {"pass": None, "why": "no checker is up", "by": None}
        kept = screen.looks_personal(question + "\n" + answer) if off_laptop(w) else None
        if kept:
            return {"pass": None, "why": f"kept on the laptop: it holds {kept}", "by": None}
        verdict, jwhy = ladder_mod.judge(self.worker_ask(w, threading.Event()), question, answer)
        return {"pass": verdict, "why": jwhy, "by": w["id"]}

    def _practice_quietly(self, question: str, kind: str, bare: list[dict]):
        try:
            r = self.practice(question, kind, bare)
            if r and r.get("result") == "skipped":
                print(time.strftime("%H:%M:%S"), "practice skipped:", r["why"], flush=True)
        except Exception as e:      # practice is never allowed to break anything
            print("practice error:", str(e)[:200], flush=True)

    # ----- practice runs: an idle phone answers the same request out of sight, and the judge scores it -----
    def practice(self, question: str, kind: str, bare: list[dict], max_tokens: int = 300, wait_s: float = 90) -> dict | None:
        """Never for a request that needs cfg's memory or files (the caller passes `bare` only when it does not),
        and never on a phone that is busy, hot or low on battery. The laptop model judges once it is free; Claude's
        plan usage is not spent on practice. -> what happened, or None when there was nobody to practise."""
        if self.hub is None or self.ladder is None or not self.learner.knob("practice", True):
            return None
        kept = screen.check_messages(bare)
        if kept:
            return {"result": "skipped", "why": f"kept on the laptop: it holds {kept}"}
        if heavy.holder() or heavy.room():      # practice is background work: never beside a heavy job or on low memory
            return None
        lock = self.__dict__.setdefault("_practice_lock", threading.Lock())
        if not lock.acquire(blocking=False):      # one at a time: practice must never crowd out real work
            return None
        try:
            now = time.time()
            ws = {w["id"]: w for w in self.store.workers(with_token=True)}
            busy = self.store.busy_workers()
            phones = [ws[d["id"]] for d in self.hub.usable(kind) if d["id"] in ws and d["id"] not in busy
                      and re.fullmatch(r"P\d+", d["id"]) and not self.learner.too_hot(ws[d["id"]]) and d["id"] not in self.learner.held]
            l1 = ws.get("L1") if "L1" in ws and c.is_available(ws["L1"], now) and "L1" not in self.learner.held else None
            if not phones or l1 is None:
                return {"result": "skipped", "why": "the laptop model is not up" if l1 is None else
                        f"no idle, cool phone for {kind} (usable: {[d['id'] for d in self.hub.usable(kind)]}, busy: {sorted(busy)})"}
            # the phone with the thinnest record for this kind learns the most from the run
            w = min(phones, key=lambda p: sum(self.learner.quality(kind, p.get("model"))))
            model, tokens, stop = model_key(w.get("model")), len(json.dumps(bare)) / 4, threading.Event()
            hid = self.hub.log("practice", question[:400], None, route="worker", kind=kind, worker=w["id"], model=model)
            t0, why, checked = time.time(), None, ""
            try:
                text = (self.worker_ask(w, stop, True)(bare, max_tokens) or "").strip()
                why = ladder_mod.cheap_check(question, text)
            except ladder_mod.CutOff:
                text, why = "", "cut off at the length limit"
            except Exception as e:
                self.hub.finish(hid, seconds=round(time.time() - t0, 1), ok=False, note=("practice: " + str(e))[:200])
                return {"by": w["id"], "result": "error"}
            took = round(time.time() - t0, 1)
            if why is None:
                end = time.time() + wait_s
                l1_busy = lambda: "L1" in self.store.busy_workers() or "L1" in self.learner.reserved()      # noqa: E731
                while l1_busy() and time.time() < end:      # cfg's own requests come first
                    time.sleep(1)
                if l1_busy() or self.learner.too_hot(l1):
                    self.hub.finish(hid, seconds=took, note="practice: no judge free, not scored")
                    return {"by": w["id"], "result": "unscored"}
                verdict, jwhy = ladder_mod.judge(self.worker_ask(l1, stop), question, text)
                if verdict is None:
                    self.hub.finish(hid, seconds=took, note="practice: the judge gave no verdict")
                    return {"by": w["id"], "result": "unscored"}
                checked, why = "L1", (None if verdict else jwhy or "failed the check")
            ok = why is None
            self.learner.record_quality(kind, model, ok, tokens=tokens)
            if ok:
                self.learner.record_answer_len(kind, len(text) / 4)
            self.hub.finish(hid, seconds=took, ok=ok, note=("practice: " + ("pass" if ok else why) + (", checked by " + checked if checked else ""))[:200])
            return {"by": w["id"], "result": "pass" if ok else "fail", "why": why, "seconds": took}
        finally:
            lock.release()

    # ----- a product: document, spreadsheet or code project -----
    def product_ladder(self, want: str, stop: threading.Event) -> list:
        """[(label, ask)] weakest first. Auto: the laptop model, then Claude. A picked model does it alone.
        Phones are left out: a whole document or project does not fit their 2,048-token window."""
        worker_ask = lambda w: self.worker_ask(w, stop)      # noqa: E731

        def helm_ask(msgs, max_tokens):
            return self.helm.complete(msgs, max_tokens, where="job", effort="medium")["text"]
        if want == "helm":
            return [("Claude", helm_ask)]
        if want.startswith("cloud-"):
            return [(want[6:], lambda msgs, mt: cloud.complete(want[6:], msgs, mt)["text"])]
        if want != "auto":
            w = self.target(want)
            return [(w["id"], worker_ask(w))] if w else []
        ladder = []
        w = self.target("L1")
        if w:
            ladder.append(("L1", worker_ask(w)))
        if self.helm is not None and self.helm.ready():
            ladder.append(("Claude", helm_ask))
        return ladder

    def make_product(self, kind: str, text: str, want: str, emit, stop: threading.Event, opts: dict) -> dict:
        ladder = self.product_ladder(want, stop)
        if not ladder:
            raise RuntimeError("No model that can make this is up right now. Start the laptop model in Settings.")
        r = products.make(kind, text, ladder, self.products_root, on_step=lambda s: emit("step", {"text": s}),
                          max_tokens=int(opts.get("max_tokens") or 2600))
        body = r.pop("text", "")
        r["folder"] = Path(r["dir"]).name
        links = "  ".join(f"[{f}](geeg://product/{r['folder']}/{f})" for f in r["files"])
        how = {"document": "checked for length, headings and that it is the finished thing",
               "spreadsheet": "checked that every row lines up", "code": "its own tests were run"}[kind]
        if r["ok"]:
            head = f"Done: {r['summary']}. Made by {r['by']} in {r['tries']} {'try' if r['tries'] == 1 else 'tries'}; {how}.\n\n{links}"
            if kind == "document":
                head += "\n\n" + body.strip()
            elif kind == "spreadsheet":
                head += "\n\n```\n" + "\n".join(products.fenced(body)[0][2].strip().splitlines()[:12] if products.fenced(body) else body.strip().splitlines()[:12]) + "\n```"
            r["reply"] = head
        else:
            r["reply"] = (f"I couldn't finish this {kind} properly after {r['tries']} tries (last by {r['by']}). What is still wrong:\n\n"
                          + "\n".join("- " + products.gist(p) for p in r["problems"])
                          + (f"\n\nThe unfinished draft is saved: {links}" if links else ""))
        return r

    # ----- a picture -----
    def make_image(self, text: str, want: str, emit, stop: threading.Event) -> dict:
        """The chosen brain writes the image prompt, the image model draws it, the picture is checked."""
        step = lambda s: emit("step", {"text": s})      # noqa: E731
        # one heavy thing at a time: this laptop shuts off when a picture lands on top of other model work
        l1 = next((w for w in self.store.workers() if w["id"] == "L1"), None)
        working = "L1" in self.store.busy_workers() or bool(l1 and self._live.get(c.worker_url(l1), 0))
        if working or self.learner.too_hot({"id": "L1"}):
            why = "the laptop model is in the middle of other work" if working else "the laptop is running hot"
            return {"ok": False, "kind": "image", "folder": "", "file": "", "files": [], "problems": [why], "by": "", "seconds": 0,
                    "prompt": text, "prompt_by": "",
                    "reply": f"I haven't started the picture, because {why} and this laptop can't take both at once. Ask again in a minute."}
        prompt, writer = text, ""
        ladder = self.product_ladder(want if want != "swarm" else "auto", stop)
        if ladder:
            label, ask = ladder[-1]      # the strongest brain on hand writes the prompt
            step("Writing the picture prompt")
            try:
                got = (ask([{"role": "system", "content": IMAGE_PROMPT}, {"role": "user", "content": text}], 220) or "").strip().strip('"')
                if 8 <= products.words(got) <= 160 and not products.HALF.search(got):
                    prompt, writer = got, label
            except Exception:
                pass                     # the request itself is still a usable prompt
        shape = "wide" if WIDE.search(text) else "tall" if TALL.search(text) else ""
        folder = products.new_folder(self.products_root, text)
        with heavy.Turn("picture") as turn:      # the laptop load rule: a picture is heavy
            if not turn:
                h = heavy.other()
                why = (f"the laptop is busy with {h['what']}" if h else heavy.room() or "the laptop is busy")
                return {"ok": False, "kind": "image", "folder": "", "file": "", "files": [], "problems": [why], "by": "", "seconds": 0,
                        "prompt": prompt, "prompt_by": writer,
                        "reply": f"I haven't started the picture, because {why}. Ask again in a few minutes."}
            r = self.images.draw(prompt, folder, shape, step)
        r.update(kind="image", folder=folder.name, files=[r["file"]] if r["file"] else [], prompt=prompt, prompt_by=writer)
        if r["ok"]:
            link = f"geeg://product/{r['folder']}/{r['file']}"
            r["reply"] = (f"![{text[:80]}]({link})\n\nDrawn on the laptop by {r['by']} in {int(r['seconds'])} s ({r['w']}x{r['h']}). "
                          f"[{r['file']}]({link})\n\nPrompt used: {prompt}")
        else:
            r["reply"] = "I couldn't draw that properly:\n\n" + "\n".join("- " + p for p in r["problems"])
        return r

    # ----- a swarm job inside a chat turn -----
    def job_view(self, jid: int) -> dict:
        j = self.jobs.get(jid)
        parts = []
        for p in j["parts"]:
            t = self.store.get(p["task_id"]) if p["task_id"] else None
            ct = self.store.get(p["check_task"]) if p.get("check_task") else None
            state = ({"pass": "checked", "unchecked": "done", "fail": "failed"}.get(p["verdict"]) if p["verdict"] else
                     "being checked" if ct and ct["state"] not in c.FINAL else
                     "queued" if not t or t["state"] in ("pending", "queued") else "running")
            parts.append({"n": p["idx"] + 1, "text": p["prompt"][:110], "state": state, "worker": (t or {}).get("worker"),
                          "note": p.get("note") or ""})
        return {"id": jid, "state": j["state"], "parts": parts, "error": j.get("error")}

    def run_job(self, text: str, kind: str, emit, stop: threading.Event, max_tokens: int, timeout: float = 900) -> dict:
        brain = "helm" if self.helm is not None and self.helm.ready() else None
        jid = self.jobs.add(text, None, "research" if kind == "LONG_RESEARCH" else kind, True, max_tokens, "chat", brain=brain)
        emit("step", {"text": "Planning the parts", "worker": "Claude" if brain else "Swarm"})
        t0, last, view = time.time(), None, None
        while True:
            view = self.job_view(jid)
            if view != last:
                last = view
                emit("job", view)
                if view["state"] == "merging":
                    emit("step", {"text": "Putting the parts together"})
                elif view["state"] == "running" and view["parts"]:
                    done = sum(1 for p in view["parts"] if p["state"] in ("checked", "done", "failed"))
                    n = len(view["parts"])
                    emit("step", {"text": f"Working on {n} part{'' if n == 1 else 's'} ({done} done)"})
            if view["state"] in ("done", "failed", "cancelled"):
                break
            if stop.is_set() or time.time() - t0 > timeout:
                self.jobs.cancel(jid)
                if stop.is_set():
                    return {"text": "", "view": self.job_view(jid)}
                raise JobFailed("The swarm job took too long and was stopped.", self.job_view(jid))
            self.sleep(0.5)
        j = self.jobs.get(jid)
        if view["state"] != "done" or not j.get("result"):
            raise JobFailed(j.get("error") or "The swarm job did not finish.", view)
        return {"text": j["result"], "view": view, "brain": j.get("brain")}

    # ----- background: rolling summary + archive copy on the 5 TB drive -----
    def complete_once(self, msgs: list[dict], max_tokens: int = 400) -> str | None:
        w = self.target("auto")
        if not w:
            return None
        n_ctx = self.ctx_for(w)
        max_tokens = min(max_tokens, max(96, n_ctx // 3))
        msgs, _ = fit_messages(msgs, n_ctx - max_tokens - 96)
        gate = self.streamer.one_at_a_time.get(c.worker_url(w))      # the laptop model writes one answer at a time
        body = {"messages": one_system(msgs), "max_tokens": max_tokens, "chat_template_kwargs": {"enable_thinking": False}}
        if gate is not None:
            gate.acquire(background=True)      # a chat summary is background work: short, cut, after the longer rest
            body = careful(body)
        try:
            r = self.post(c.worker_url(w) + "/v1/chat/completions", w.get("token"), body,
                          timeout=300)
            return r["choices"][0]["message"]["content"]
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            return None
        finally:
            if gate is not None:
                gate.release()

    def maybe_summarize(self, cid: int):
        conv = self.mind.conversation(cid)
        if not conv:
            return
        fresh = [m for m in conv["messages"] if m["id"] > (conv["summarized_upto"] or 0)]
        if len(fresh) > SUMMARIZE_AFTER:
            fold = fresh[:-KEEP_RECENT]
            text = "\n".join(f"{m['role']}: {m['content'][:1500]}" for m in fold)
            s = self.complete_once([{"role": "system", "content": "Summarize this chat so far in under 150 words: "
                                     "facts, decisions, open questions. Plain sentences."},
                                    {"role": "user", "content": (conv["summary"] + "\n\n" + text).strip()}])
            if s:
                self.mind.set_summary(cid, s.strip(), fold[-1]["id"])
                conv = self.mind.conversation(cid)
        if self.vault:
            try:
                self.vault.put_chat({"id": f"laptop-{cid}", "device": "laptop", "title": conv["title"],
                                     "project": conv["project"], "summary": conv["summary"],
                                     "messages": [{"role": m["role"], "content": m["content"]} for m in conv["messages"]]})
            except (OSError, ValueError):
                pass

    def reflect(self, cid: int | None = None) -> list[dict]:
        """Ask the model what is worth remembering; results become suggestions for cfg to accept."""
        convs = [self.mind.conversation(cid)] if cid else [self.mind.conversation(x["id"]) for x in self.mind.conversations(3)]
        text = "\n\n".join("\n".join(f"{m['role']}: {m['content'][:800]}" for m in cv["messages"][-30:]) for cv in convs if cv)
        if not text.strip():
            return []
        out = self.complete_once([
            {"role": "system", "content": "From these chats, pick what is worth remembering long term about cfg: facts, "
             "people, preferences, and lessons (how cfg wants Geeg to do things). Reply with only a JSON list of "
             '{"category": "FACT|PERSON|PREFERENCE|LESSON|PLAN|NOTE", "text": "...", "why": "..."}; at most 6; '
             "[] if nothing new."}, {"role": "user", "content": text[-12000:]}], 600)
        m = re.search(r"\[.*\]", out or "", re.S)
        try:
            items = json.loads(m.group(0)) if m else []
        except ValueError:
            items = []
        known = {x["text"].lower() for x in self.mind.list(limit=2000)}
        made = []
        for it in items[:6]:
            if isinstance(it, dict) and isinstance(it.get("text"), str) and it["text"].strip().lower() not in known:
                made.append(self.mind.suggest(str(it.get("category", "")).upper(), it["text"], str(it.get("why", ""))))
        return made
