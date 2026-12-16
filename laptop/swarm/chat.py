"""Geeg's chat on the laptop: memory and projects in, live steps and thinking out. Standard library only.

One turn is a generator of small events that Geeg Desktop shows as they come, like the N30's chat:
  {"step": "Checking memory and projects"}         the shimmering "what Geeg is doing" line
  {"saved": {...}}                                   "remember that ..." was filed in memory
  {"recall": {"memory": [...], "files": [...], "projects": [...]}}   what Geeg looked at, and why
  {"think": "..."}                                   the model's thinking, streamed (collapsible block)
  {"text": "..."}                                    the answer, streamed word by word
  {"done": {...message}}                             saved, with who answered and how long it took
  {"error": "..."}                                   plain reason; the chat offers Retry

Where it runs ("model"):
  auto     the laptop's own model (L1) when it is up, streamed; otherwise the best free phone
  laptop   L1 only;  phones  the learning router's pick among the phones;  swarm  split, check, merge
  cloud-claude | cloud-chatgpt | cloud-deepseek   only when cfg picks a paid model; labelled
"""
from __future__ import annotations

import json
import re
import time
import urllib.request

import cloud
import coordinator as c
from learner import DEFAULT_KIND, model_key
from mind import Mind, remember_request

HISTORY_CHARS = 12000
STEP_MEMORY = "Checking memory and projects"
STEP_WRITING = "Writing"

LINK_RULES = (
    "Links: when you mention one of cfg's projects, files or memories listed above, link it exactly as given, "
    "for example [Garage shelves](geeg://project/3) or [plan.md](geeg://file/3/plan.md). Never make up a link. "
    "If you used a memory, you may say so briefly. If you don't know something, say so; offer to look it up "
    "on a phone or with a paid model only if it matters.")


def stream_openai(url: str, body: dict, token: str | None = None, timeout: float = 600):
    """POST an OpenAI-style streaming chat; yields each choices[0].delta (plus a final timings dict)."""
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST")
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                return
            try:
                ev = json.loads(data)
            except ValueError:
                continue
            if ev.get("timings"):
                yield {"_timings": ev["timings"]}
            ch = (ev.get("choices") or [{}])[0]
            if ch.get("delta"):
                yield ch["delta"]


class ThinkSplitter:
    """For models that put <think>...</think> inside the content instead of reasoning_content."""

    def __init__(self):
        self.inside, self.buf = False, ""

    def feed(self, s: str) -> list[tuple[str, str]]:
        self.buf += s
        out = []
        while self.buf:
            tag = "</think>" if self.inside else "<think>"
            i = self.buf.find(tag)
            if i < 0:
                keep = next((k for k in range(len(tag) - 1, 0, -1) if self.buf.endswith(tag[:k])), 0)
                piece, self.buf = self.buf[:len(self.buf) - keep], self.buf[len(self.buf) - keep:]
                if piece:
                    out.append(("think" if self.inside else "text", piece))
                break
            if i:
                out.append(("think" if self.inside else "text", self.buf[:i]))
            self.buf = self.buf[i + len(tag):]
            self.inside = not self.inside
        return out


def short_model(name: str | None) -> str:
    m = model_key(name)
    m = re.sub(r"(?i)^huihui-|-abliterated|\.gguf$", "", m)
    return m.replace("-", " ")


class ChatEngine:
    def __init__(self, mind: Mind, vault=None, store: c.Store | None = None, jobs=None, learner=None,
                 laptop_url: str = "http://127.0.0.1:8091", classify=None, stream=stream_openai,
                 fetch=c.http_json, laptop_health=None):
        self.mind, self.vault, self.store, self.jobs, self.learner = mind, vault, store, jobs, learner
        self.laptop_url, self.stream, self.fetch = laptop_url, stream, fetch
        self.classify = classify or (lambda t: DEFAULT_KIND)
        self.laptop_health = laptop_health or self._laptop_health

    def _laptop_health(self) -> dict:
        try:
            m = self.fetch(self.laptop_url + "/v1/models", None, timeout=2)
            return {"up": True, "model": (m.get("data") or [{}])[0].get("id")}
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            return {"up": False, "model": None}

    # ---------- what goes to the model ----------
    def context(self, cid: str, text: str) -> tuple[list[dict], dict]:
        mind = self.mind
        core = mind.core()
        lessons = mind.lessons()
        recalled = mind.search(text, limit=6, chat=cid, exclude={m["id"] for m in core + lessons})
        files = mind.find_files(text)
        projects = mind.projects()[:12]
        persona = self.vault.persona() if self.vault else {}
        parts = [persona.get("style") or "You are Geeg, cfg's own assistant."]
        parts.append(f"Today is {time.strftime('%A %d %B %Y, %H:%M')}. You are running on cfg's laptop, the "
                     "strongest Geeg device; answer as well as you can, then stop.")
        legacy = [x for x in persona.get("lessons", []) if x not in {m["text"] for m in lessons}]
        if lessons or legacy:
            parts.append("Things cfg taught you (follow them):\n" + "\n".join(
                [f"- {m['text']}" for m in lessons] + [f"- {x}" for x in legacy[-20:]]))
        if core:
            parts.append("What you know about cfg:\n" + "\n".join(f"- {m['text']}" for m in core))
        if recalled:
            parts.append("Memories that may matter for this message (geeg://memory/<id>):\n" +
                         "\n".join(f"- [{m['category'].lower()}] {m['text']} (geeg://memory/{m['id']})" for m in recalled))
        if projects:
            parts.append("cfg's projects:\n" + "\n".join(
                f"- [{p['name']}](geeg://project/{p['id']}): {p['open_tasks']} open tasks, {p['files']} files"
                + (f". {p['note'][:160]}" if p.get("note") else "") for p in projects))
        if files:
            parts.append("Project files that match this message:\n" + "\n".join(
                f"- [{f['name']}]({f['link']}) in {f['pname']}: …{f['snip']}…" for f in files))
        parts.append(LINK_RULES)
        msgs = [{"role": "system", "content": "\n\n".join(parts)}]
        hist, size = [], 0
        for m in reversed(mind.messages(cid)):
            if m["role"] not in ("user", "assistant") or not m["content"]:
                continue
            size += len(m["content"])
            if size > HISTORY_CHARS and hist:
                break
            hist.append({"role": m["role"], "content": m["content"]})
        msgs += list(reversed(hist))
        info = {"memory": [{k: m[k] for k in ("id", "category", "text", "why")} for m in recalled],
                "core": [{"id": m["id"], "text": m["text"]} for m in core],
                "lessons": len(lessons) + len(legacy),
                "files": [{k: f[k] for k in ("name", "link", "pname")} for f in files],
                "projects": len(projects)}
        return msgs, info

    # ---------- one turn ----------
    def run(self, cid: str | None, text: str, model: str = "auto", thinking: bool | None = None,
            regenerate: bool = False, max_tokens: int = 2048):
        mind = self.mind
        if not cid or not mind.chat(cid):
            cid = mind.new_chat()["id"]
            yield {"chat": cid}
        if regenerate:
            last = mind.drop_last_answer(cid)
            if not last:
                yield {"error": "nothing to retry"}
                return
            text = last["content"]
        else:
            text = (text or "").strip()
            if not text:
                yield {"error": "empty message"}
                return
            uid = mind.add_message(cid, "user", text)
            yield {"user": {"id": uid, "content": text}}
        started = time.time()
        yield {"step": STEP_MEMORY}
        fact = remember_request(text)
        if fact and not regenerate:
            item = mind.add(fact, source="chat", chat=cid)
            yield {"saved": {k: item[k] for k in ("id", "category", "text")}}
        msgs, info = self.context(cid, text)
        if fact:
            msgs[0]["content"] += f"\n\nYou just saved this to memory: \"{fact}\". Confirm it in a few words."
        yield {"recall": info}
        kind = self.classify(text)
        if thinking is None:
            thinking = kind in ("BIG_THINKING", "LONG_RESEARCH", "CODE_OR_BUILD")
        answer, think, meta = "", "", {"kind": kind, "model_pick": model, "memory": [m["id"] for m in info["memory"]],
                                       "files": [f["link"] for f in info["files"]], "saved": fact}
        try:
            for ev in self._answer(msgs, model, thinking, kind, max_tokens, meta):
                if "text" in ev:
                    answer += ev["text"]
                elif "think" in ev:
                    think += ev["think"]
                yield ev
        except GeneratorExit:
            meta.update(stopped=True, secs=round(time.time() - started, 1))
            if answer or think:
                mind.add_message(cid, "assistant", answer, think, meta)
            raise
        except Exception as e:   # one failed turn must never break the chat
            meta.update(error=str(e)[:300])
            yield {"error": self._plain(e, meta)}
            return
        meta["secs"] = round(time.time() - started, 1)
        mid = mind.add_message(cid, "assistant", answer.strip(), think.strip(), meta)
        if info["memory"]:
            mind.log("used", f"answer {mid}", [m["id"] for m in info["memory"]], cid, mid)
        self._archive(cid)
        yield {"done": {"id": mid, "chat": cid, "content": answer.strip(), "thinking": think.strip(), "meta": meta}}

    @staticmethod
    def _plain(e: Exception, meta: dict) -> str:
        s = str(e)
        if "refused" in s or "10061" in s:
            return f"{meta.get('by', 'The model')} isn't answering. Start the laptop model in Settings, or pick Phones."
        return f"That didn't work: {s[:200]}"

    def _answer(self, msgs, model, thinking, kind, max_tokens, meta):
        if model.startswith("cloud-"):
            name = cloud.name_of(model[6:]) or model[6:]
            label = cloud.PROVIDERS.get(name, {}).get("label", name)
            meta.update(by=f"{label} (paid)")
            yield {"step": f"Asking {label} (paid)"}
            r = cloud.complete(name, msgs, max_tokens)
            meta.update(model=r["model"])
            yield {"text": r["text"]}
            return
        if model == "swarm":
            yield from self._swarm(msgs, kind, max_tokens, meta)
            return
        lap = self.laptop_health() if model in ("auto", "laptop") else {"up": False}
        if model == "laptop" or (model == "auto" and lap["up"]):
            yield from self._laptop(msgs, thinking, max_tokens, lap.get("model"), meta)
            return
        yield from self._phones(msgs, kind, thinking, max_tokens, meta)

    def _laptop(self, msgs, thinking, max_tokens, model_name, meta):
        meta.update(by="L1", model=model_key(model_name))
        yield {"step": f"Thinking on the laptop · {short_model(model_name)}" if thinking else
               f"Answering on the laptop · {short_model(model_name)}"}
        body = {"messages": msgs, "stream": True, "max_tokens": max_tokens,
                "chat_template_kwargs": {"enable_thinking": bool(thinking)}, "timings_per_token": False}
        split, writing = ThinkSplitter(), False
        for d in self.stream(self.laptop_url + "/v1/chat/completions", body):
            if "_timings" in d:
                t = d["_timings"]
                meta.update(tps=round(t.get("predicted_per_second") or 0, 1))
                if self.learner:
                    self.learner.record_speed("L1", model_name, t)
                continue
            if d.get("reasoning_content"):
                yield {"think": d["reasoning_content"]}
            if d.get("content"):
                for kind, piece in split.feed(d["content"]):
                    if kind == "text" and not writing:
                        writing = True
                        yield {"step": STEP_WRITING}
                    yield {kind: piece}

    def _phones(self, msgs, kind, thinking, max_tokens, meta):
        if not self.store:
            raise RuntimeError("no phones connected")
        tid = self.store.add_task({"messages": msgs, "kind": kind, "max_tokens": min(max_tokens, 1024),
                                   "thinking": bool(thinking), "chat": True}, max_attempts=2)
        meta.update(task=tid)
        yield {"step": "Waiting for a free phone"}
        announced, end = None, time.time() + c.TASK_TIMEOUT_S * 2
        while time.time() < end:
            t = self.store.get(tid)
            if t["worker"] and t["worker"] != announced and t["state"] not in ("queued", "failed", "cancelled"):
                announced = t["worker"]
                w = next((x for x in self.store.workers() if x["id"] == t["worker"]), {})
                yield {"step": f"Thinking on {t['worker']} · {short_model(w.get('model'))}"}
            if t["state"] in c.FINAL or t["state"] == "awaiting_verification":
                break
            time.sleep(0.4)
        else:
            self.store.transition(tid, "cancelled", "chat gave up waiting", expect=set(c.STATES) - c.FINAL)
            raise RuntimeError("no phone answered in time")
        if t["state"] != "completed":
            raise RuntimeError(t["error"] or t["state"])
        res = json.loads(t["result"])
        w = next((x for x in self.store.workers() if x["id"] == res.get("worker")), {})
        meta.update(by=res.get("worker"), model=model_key(w.get("model")),
                    tps=round((res.get("timings") or {}).get("predicted_per_second") or 0, 1))
        if res.get("reasoning"):
            yield {"think": res["reasoning"]}
        yield {"step": STEP_WRITING}
        for kind_, piece in ThinkSplitter().feed(res.get("text") or ""):
            yield {kind_: piece}

    def _swarm(self, msgs, kind, max_tokens, meta):
        if not self.jobs:
            raise RuntimeError("swarm is not running")
        goal = msgs[-1]["content"]
        jid = self.jobs.add(goal, None, "research" if kind == "LONG_RESEARCH" else kind, True, min(max_tokens, 800), "chat")
        meta.update(by="swarm", job=jid)
        last, end = None, time.time() + c.TASK_TIMEOUT_S * 4
        while time.time() < end:
            j = self.jobs.get(jid)
            p = self.jobs.progress(j)
            if p != last:
                last = p
                yield {"step": f"Swarm: {p}"}
            if j["state"] in ("done", "failed", "cancelled"):
                break
            time.sleep(0.5)
        if j["state"] != "done":
            raise RuntimeError(j["error"] or j["state"])
        yield {"step": STEP_WRITING}
        yield {"text": j["result"] or ""}

    def _archive(self, cid: str):
        """A copy of every laptop chat goes to the 5 TB drive's chat archive (searchable from the N30)."""
        if not self.vault:
            return
        ch = self.mind.chat(cid)
        try:
            self.vault.put_chat({"id": cid, "device": "laptop", "title": ch["title"], "project": ch.get("project"),
                                 "messages": [{"role": m["role"], "content": m["content"]} for m in ch["messages"]],
                                 "updated": ch["updated"]})
        except (OSError, ValueError, KeyError):
            pass

    # ---------- teaching from the chat ----------
    def feedback(self, mid: int, good: bool, note: str = "") -> dict:
        r = self.mind._q("SELECT * FROM message WHERE id=?", (mid,))
        if not r:
            raise ValueError("no such message")
        meta = json.loads(r[0]["meta"] or "{}")
        self.mind.set_meta(mid, feedback="good" if good else "bad", feedback_note=note or None)
        if self.learner and meta.get("model"):
            self.learner.record_quality(meta.get("kind") or DEFAULT_KIND, meta["model"], good, 2.0)
        lesson = None
        if note.strip():
            lesson = self.mind.add(note.strip(), "LESSON", source="teach", chat=r[0]["chat"])
        return {"ok": True, "lesson": lesson}
