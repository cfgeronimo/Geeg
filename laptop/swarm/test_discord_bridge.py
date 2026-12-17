"""Geeg on Discord: privacy, formatting, steering, and the bridge against a fake Discord and the real laptop app."""
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

import discord_bridge as d
import laptop_app as a
import threads
from test_laptop_app import fresh

TOKEN = "tok-for-tests"


class Privacy(unittest.TestCase):
    def test_secrets_and_contacts_are_taken_out(self):
        s = d.clean('Authorization: Bearer abcdefghijklmnop12345 key="sk-abcdefghijklmnop" ghp_' + "a" * 30
                    + " mail me@example.com or 415-555-1234, C:\\Users\\cfg\\x 192.168.1.7 " + "f" * 40, personal_ok=True)
        for bad in ("abcdefghijklmnop12345", "sk-abc", "ghp_", "me@example.com", "555-1234", "\\cfg\\", "192.168.1.7", "f" * 40):
            self.assertNotIn(bad, s)

    def test_discord_token_and_webhook_hidden(self):
        tok = "M" + "T" * 25 + ".Gabcde." + "x" * 38
        s = d.clean(f"token {tok} https://discord.com/api/webhooks/1/abc", personal_ok=True)
        self.assertNotIn(tok, s)
        self.assertNotIn("webhooks/1", s)

    def test_personal_text_is_replaced(self):
        self.assertIn("kept on the laptop", d.clean("call 415-555-1234 now"))

    def test_no_pings_and_no_code_block_escape(self):
        s = d.clean("@everyone look <@123> ```x```", personal_ok=True)
        self.assertNotIn("@everyone", s)
        self.assertNotIn("<@123>", s)
        self.assertNotIn("```", s)

    def test_placeholders_are_not_secrets(self):
        self.assertIn('"bot_token": "<the token>"', d.clean('{"bot_token": "<the token>"}', 400, personal_ok=True))

    def test_cut(self):
        self.assertTrue(d.clean("x" * 500, 50).endswith("…"))
        self.assertLessEqual(len(d.clean("x" * 500, 50)), 50)


ROW = {"time": "2026-12-16 04:00:00", "gpu_c": "88", "gpu_w": "70", "gpu_load": "97", "vram_mb": "5200", "gpu_apps": "llama-server",
       "cpu_load": "40", "cpu_c": "70", "ram_free_gb": "6.2", "ac": "1", "battery": "100", "adb": "9", "usb": "14",
       "heavy": "n30: gradle build", "l1_writing": "1", "busy": "L1 P3", "last": "n30 chat: what is 2+2"}


class Formatting(unittest.TestCase):
    def test_health_card(self):
        e = d.health_embed(ROW, True, 5, [{"brain": "L1", "prompt": 1000, "completion": 200}])
        self.assertEqual(e["color"], d.RED)      # 88 °C is past the 85 °C stop
        names = [f["name"] for f in e["fields"]]
        self.assertIn("GPU heat", names)
        self.assertIn("Tokens today", names)
        self.assertIn("gradle build", e["description"])
        self.assertLessEqual(len(json.dumps(e)), 6000)

    def test_health_card_stale_and_down(self):
        cool = dict(ROW, gpu_c="50", heavy="")
        self.assertEqual(d.health_embed(cool, True, 5)["color"], d.GREEN)
        self.assertEqual(d.health_embed(cool, True, 600)["color"], d.RED)
        self.assertIn("old", d.health_embed(cool, True, 600)["description"])
        self.assertEqual(d.health_embed(cool, False, 5)["color"], d.RED)
        self.assertIn("No health trace", d.health_embed(None, True, None)["description"])

    def test_board(self):
        devs = [{"id": "P1", "model": "qwen 2b", "status": "working", "temp_c": 61.0, "tg_tps": 5.5, "day": {"ok": 3, "bad": 1},
                 "doing": {"task": 7, "kind": "chat", "prompt": "write a haiku"}, "testing": {"source": "eval", "n": 3, "of": 40}},
                {"id": "L1", "model": "9b", "status": "off", "note": "server down", "day": {}}]
        e = d.board_embed(devs)
        self.assertTrue(e["description"].startswith("🔴 **L1**"))      # the laptop model first
        self.assertIn("#7 chat: write a haiku", e["description"])
        self.assertIn("1/2 up", e["title"])

    def test_lines(self):
        self.assertIn("✓", d.feed_line({"at": 0, "kind": "answer", "ok": True, "case": "c1", "text": "fine", "ms": 1200}))
        self.assertIn("1.2 s", d.feed_line({"at": 0, "kind": "answer", "ok": True, "case": "c1", "ms": 1200}))
        self.assertIn("queued", d.log_line({"at": 0, "task": 4, "from": None, "to": "queued", "kind": "chat", "prompt": "hi"}))
        h = d.hub_line({"at": 0, "ok": 1, "route": "direct", "kind": "CHAT", "worker": "L1", "seconds": 2.5, "text": "secret plan"})
        self.assertNotIn("secret plan", h)
        self.assertIn("secret plan", d.hub_line({"at": 0, "ok": 1, "route": "direct", "text": "secret plan"}, show_text=True))
        ev = d.event_line("2026-12-16 04:00:01 service start")
        self.assertIn("[04:00:01]", ev)
        self.assertIn("service start", ev)

    def test_log_lines(self):
        mem = {}
        self.assertEqual(d.say_event("laptop model starts an answer", mem, at=100), ("laptop  answer started model=L1", "info"))
        self.assertEqual(d.say_event("laptop model finished", mem, at=112), ("laptop  answer finished model=L1 dur=12s", "ok"))
        self.assertEqual(d.say_event("heavy lock taken by n30: gradle build", mem, at=0)[0],
                         'laptop  heavy_lock acquired by=n30 job="gradle build"')
        self.assertIn("held=2m", d.say_event("heavy lock given back by n30", {"heavy": 1}, at=121)[0])
        self.assertEqual(d.say_event("request n30 CHAT: secret", {})[0], "laptop  request received from=n30 kind=chat")
        self.assertIn('text="what is 2+2"', d.say_event("request evalloop CHAT: what is 2+2", {})[0])
        self.assertEqual(d.say_event("service stop", {})[1], "bad")
        self.assertEqual(d.say_log({"task": 3, "to": "awaiting_approval", "kind": "LONG_RESEARCH"}, "P3"),
                         ("P3      task 3 awaiting_approval kind=long_research", "warn"))
        self.assertEqual(d.say_feed({"source": "eval", "kind": "answer", "ok": False, "case": "c1", "n": 2, "of": 9, "ms": 1500}, "P1"),
                         ("P1      eval case FAIL case=c1 progress=2/9 dur=1.5s", "bad"))
        self.assertEqual(d.say_hub({"ok": 1, "kind": "CHAT", "route": "direct", "worker": "L1", "seconds": 2.0, "text": "x"})[0],
                         "n30     request OK kind=chat route=direct worker=L1 dur=2.0s")

    def test_device_titles(self):
        phones = d.phone_names()
        self.assertEqual(d.device_title("P3", "Huihui-Qwen3.5-2B-abliterated.Q8_0", phones), "P3 · OnePlus 5T · Qwen3.5-2B Q8_0")
        self.assertEqual(d.device_title("P5", None, phones), "P5 · Moto G 5G 2024")
        self.assertEqual(d.device_title("L1", "Huihui-Qwen3.5-9B-abliterated.Q4_K_M"), "L1 · Laptop GTX 1660 Ti · Qwen3.5-9B Q4_K_M")

    def test_tokens_and_no_emojis(self):
        self.assertEqual(d.tok_words({"prompt": 1240, "completion": 310}), " tokens_in=1240 tokens_out=310")
        self.assertEqual(d.tok_words(None), "")
        line = d.console_lines([(0, "✅ laptop  answer finished", "ok")])[0]
        self.assertIn("INFO", line)
        self.assertIn("laptop  answer finished", line)
        self.assertNotIn("✅", line)
        self.assertIn("ERROR", d.console_lines([(0, "x", "bad")])[0])

    def test_code_chunks_fit(self):
        out = d.code_chunks([f"line {i} " + "x" * 80 for i in range(100)])
        self.assertGreater(len(out), 1)
        for m in out:
            self.assertLessEqual(len(m), 2000)
            self.assertTrue(m.startswith("```ansi\n") and m.endswith("```"))

    def test_report_cards(self):
        md = ("# Batch 2\n**Ran** 166 cases on 8 phones\n**Results** chat 91%\n**Phones** P8 dropped (battery)\n"
              "**Problems** P3 hot\n**Changes I'd make** fan\n**Decisions for next batch**\n1. Keep P8? (a) yes (b) no\n**Tokens** 120k")
        es = d.report_embeds(md)
        self.assertEqual(es[0]["title"], "🧪 Batch 2")
        self.assertEqual(len(es[0]["fields"]), 7)
        self.assertEqual(es[0]["color"], d.RED)

    def test_report_long_section_splits(self):
        es = d.report_embeds("**Results** " + "y" * 3000)
        self.assertTrue(all(len(f["value"]) <= 1024 for e in es for f in e["fields"]))

    def test_docs_tables_links_and_size(self):
        md = "# Title\n\nSee [spec](docs/SPEC.md) and [web](https://x.y).\n\n| a | bb |\n|---|---|\n| 1 | 2 |\n\n" + ("para " * 300 + "\n\n") * 6
        msgs = d.doc_messages(md, "https://github.com/cfgeronimo/geeg/blob/main/docs/discord/x.md")
        self.assertIn(f"{d.REPO}/blob/main/docs/SPEC.md", msgs[0])
        self.assertIn("(https://x.y)", msgs[0])
        self.assertIn("```", msgs[0])
        self.assertNotIn("|---|", "".join(msgs))
        self.assertTrue(all(len(m) <= 2000 for m in msgs))
        self.assertIn("Source on GitHub", msgs[-1])

    def test_doc_cards_fit_and_keep_fences(self):
        md = "# T\nintro\n## A\n" + "\n".join("line %d %s" % (i, "w" * 70) for i in range(120)) + "\n## B\n```\n" + \
             "\n".join("c%d %s" % (i, "z" * 70) for i in range(80)) + "\n```\n| x | y |\n|---|---|\n| 1 | 2 |"
        msgs = d.doc_cards(md, "https://example.org/src")
        for m in msgs:
            self.assertLessEqual(len(m), 10)
            self.assertLessEqual(sum(len(c.get("title", "")) + len(c.get("description", "")) for c in m), 6000)
            for c in m:
                self.assertLessEqual(len(c.get("description", "")), 4096)
                self.assertEqual(c.get("description", "").count("```") % 2, 0)
        self.assertEqual(msgs[0][0]["url"], "https://example.org/src")
        self.assertIn("Source on GitHub", msgs[-1][-1]["description"])

    def test_docs_long_code_block_stays_closed(self):
        md = "```\n" + "\n".join("code line %d %s" % (i, "z" * 60) for i in range(80)) + "\n```"
        msgs = d.doc_messages(md)
        self.assertGreater(len(msgs), 1)
        for m in msgs:
            self.assertEqual(m.count("```") % 2, 0, m[:80])
            self.assertLessEqual(len(m), 2000)


class Steering(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(d.parse("what's the weather"), {"cmd": "ask", "device": "geeg", "text": "what's the weather"})
        self.assertEqual(d.parse("ask p3 write a poem"), {"cmd": "ask", "device": "P3", "text": "write a poem"})
        self.assertEqual(d.parse("!steer laptop shorter please")["device"], "L1")
        self.assertEqual(d.parse("help")["cmd"], "help")
        self.assertEqual(d.parse("confirm 1234"), {"cmd": "confirm", "code": "1234"})
        self.assertEqual(d.parse("ask n30 hi")["cmd"], "error")
        self.assertEqual(d.parse("steer geeg hi")["cmd"], "error")
        self.assertEqual(d.parse("stop zz")["cmd"], "error")
        self.assertEqual(d.parse("ask P2")["cmd"], "error")
        self.assertEqual(d.parse("loop play"), {"cmd": "loop", "op": "play"})
        self.assertEqual(d.parse("Loop Status"), {"cmd": "loop", "op": "status"})
        self.assertEqual(d.parse("yes q12"), {"cmd": "loop", "op": "yes", "id": "q12"})
        self.assertEqual(d.parse("no q-3.b"), {"cmd": "loop", "op": "no", "id": "q-3.b"})
        self.assertEqual(d.parse("loop faster")["cmd"], "error")
        self.assertEqual(d.parse("yes")["cmd"], "error")
        self.assertEqual(d.parse("yes ../x y")["cmd"], "error")

    def test_pending_lapses(self):
        t = [100.0]
        p = d.Pending(lambda: t[0])
        code = p.add({"cmd": "ask"})
        self.assertIsNone(p.take("0000"))
        t[0] += 61
        self.assertIsNone(p.take(code))
        code = p.add({"cmd": "ask"})
        self.assertEqual(p.take(code), {"cmd": "ask"})
        self.assertIsNone(p.take(code))

    def test_risky(self):
        self.assertTrue(d.RISKY.search("delete my notes"))
        self.assertTrue(d.RISKY.search("write it and then email it"))
        self.assertFalse(d.RISKY.search("which phone should I buy"))


class FakeDiscord:
    """Discord's REST API in memory: guild channels, messages, pins, and a 429 once."""

    def __init__(self):
        self.channels, self.messages, self.calls, self.n, self.limited, self.threads = [], {}, [], 100, False, []
        self.pins = set()

    def nid(self):
        self.n += 1
        return str(self.n)

    def __call__(self, method, url, headers, data):
        path = url.split("/api/v10", 1)[1]
        body = json.loads(data) if data else None
        self.calls.append((method, path, body))
        assert headers["Authorization"] == "Bot bot-token"
        if self.limited:
            self.limited = False
            return 429, {}, json.dumps({"retry_after": 0.01}).encode()
        out = None
        p = path.split("?")[0].strip("/").split("/")
        if p == ["users", "@me"]:
            out = {"id": "999"}
        elif p[0] == "guilds" and p[2] == "threads":
            out = {"threads": [t for t in self.threads if not t.get("archived")]}
        elif p[0] == "guilds" and p[2] == "channels":
            if method == "GET":
                out = self.channels
            else:
                out = dict(body, id=self.nid())
                self.channels.append(out)
        elif p[0] == "channels" and len(p) == 2:
            if method == "DELETE":
                self.channels = [c for c in self.channels if c["id"] != p[1]]
                return 200, {}, b"{}"
            c = next(c for c in self.channels + self.threads if c["id"] == p[1])
            c.update(body or {})
            out = c
        elif p[0] == "channels" and p[2] == "threads" and method == "GET":
            out = {"threads": [t for t in self.threads if t.get("archived") and t["parent_id"] == p[1]]}
        elif p[0] == "channels" and p[2] == "threads":
            tid = self.nid()
            out = {"id": tid, "name": body["name"], "parent_id": p[1], "type": 11}
            self.threads.append(out)
            self.messages[tid] = [dict(body["message"], id=tid, author={"id": "999", "bot": True})]
        elif p[0] == "channels" and p[2] == "messages":
            msgs = self.messages.setdefault(p[1], [])
            if method == "POST" and len(p) == 3:
                out = dict(body, id=self.nid(), author={"id": "999", "bot": True})
                msgs.append(out)
            elif method == "GET":
                after = int((path.split("after=")[1:] or ["0"])[0].split("&")[0])
                out = [m for m in msgs if int(m["id"]) > after][::-1]
            elif method == "PATCH":
                m = next((m for m in msgs if m["id"] == p[3]), None)
                if m is None:
                    return 404, {}, b'{"message": "Unknown Message"}'
                m.update(body)
                out = m
            elif method == "POST" and p[3:] == ["bulk-delete"]:
                self.messages[p[1]] = [m for m in msgs if m["id"] not in body["messages"]]
                return 204, {}, b""
            elif method == "DELETE":
                self.messages[p[1]] = [m for m in msgs if m["id"] != p[3]]
                return 204, {}, b""
        elif p[0] == "channels" and p[2] == "pins":
            if method == "GET":
                out = [m for m in self.messages.get(p[1], []) if m["id"] in self.pins]
            else:
                self.pins.add(p[3])
                return 204, {}, b""
        return 200, {}, json.dumps(out).encode()

    def say(self, chan, text, author="42"):
        self.messages.setdefault(chan, []).append({"id": self.nid(), "content": text, "author": {"id": author}})

    def thread(self, name_part):
        return next(t["id"] for t in self.threads if name_part in t["name"])

    def posted(self, chan):
        return [m for m in self.messages.get(chan, []) if (m.get("author") or {}).get("bot")]


class BridgeTest(unittest.TestCase):
    """The bridge against a fake Discord and the real laptop app on a free port."""

    def setUp(self):
        from chat import ChatEngine
        from mind import Mind
        from vault import Vault
        root = tempfile.mkdtemp()
        self.root = Path(root)
        os.environ["GEEG_CRASH_DIR"] = root
        self.s, self.l = fresh()
        m = Mind(root)
        eng = ChatEngine(m, Vault(root), self.l, self.s, a.classify, streamer=lambda *x, **k: {})
        self.s.live = threads.Live()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), a.make_app_handler(self.s, self.l, a.Jobs(self.s, self.l), TOKEN, "phone-token-xx",
                                                                            mind=m, engine=eng))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.dc = FakeDiscord()
        self.b = d.Bridge({"guild_id": "1", "owner_ids": ["42"]}, d.Discord("bot-token", self.dc, sleep=lambda s: None),
                          d.App(f"http://127.0.0.1:{self.srv.server_address[1]}", TOKEN), self.root / "state.json", self.root / "outbox")
        self.ids = [w["id"] for w in self.s.workers()]
        self.b.setup(self.ids)

    def tearDown(self):
        os.environ.pop("GEEG_CRASH_DIR", None)
        self.srv.shutdown()
        self.srv.server_close()

    def test_setup_makes_private_category_once(self):
        cat = next(c for c in self.dc.channels if c["type"] == 4)
        self.assertEqual(cat["permission_overwrites"][0], {"id": "1", "type": 0, "deny": "1024", "allow": "0"})
        self.assertIn("42", [o["id"] for o in cat["permission_overwrites"]])
        names = {c["name"]: c["type"] for c in self.dc.channels}
        for key, (n, typ, _) in d.LAYOUT.items():
            self.assertEqual(names.get(n), typ, n)
        threads_ = [t["name"] for t in self.dc.threads]
        self.assertIn("N30 · OnePlus N30", threads_)
        for w in self.ids:
            self.assertTrue(any(w in t for t in threads_), w)
        before_threads = len(self.dc.threads)
        before = len(self.dc.channels)
        self.assertEqual(self.b.setup(self.ids)["made"], [])
        self.assertEqual(len(self.dc.channels), before)
        self.assertEqual(len(self.dc.threads), before_threads)

    def test_first_layout_moves_over_without_losing_cfgs_channels(self):
        cat = self.b.state["category"]
        old = {}
        for n in ("geeg-status", "device-p1", "geeg-docs"):
            c = {"id": self.dc.nid(), "name": n, "type": 0, "parent_id": cat}
            self.dc.channels.append(c)
            old[n] = c["id"]
        keep = {"id": self.dc.nid(), "name": "device-p5", "type": 0, "parent_id": cat}      # not the bridge's: kept
        self.dc.channels.append(keep)
        other = {"id": self.dc.nid(), "name": "general", "type": 0, "parent_id": None}
        self.dc.channels.append(other)
        self.b.state = {"channels": {"geeg-status": old["geeg-status"], "device-p1": old["device-p1"], "geeg-docs": old["geeg-docs"]},
                        "category": cat}
        self.dc.channels = [c for c in self.dc.channels if c["name"] != "📊・status"]
        r = self.b.setup(self.ids)
        self.assertIn("📊・status", r["renamed"])      # the old status channel is renamed, keeping its id
        self.assertEqual(self.b.ch("geeg-status"), old["geeg-status"])
        self.assertEqual(sorted(r["removed"]), ["device-p1", "geeg-docs"])
        ids = [c["id"] for c in self.dc.channels]
        self.assertIn(keep["id"], ids)
        self.assertIn(other["id"], ids)

    def test_panel_posts_then_edits(self):
        (self.root / "crash_trace.csv").write_text("time,gpu_c\n" + "x\n" * 0 + ",".join(ROW.get(k, "") for k in
                                                   __import__("crashlog").FIELDS) + "\n", encoding="utf-8")
        self.b.panel()
        chan = self.b.ch("geeg-status")
        self.assertEqual(len(self.dc.posted(chan)), 2)
        self.b.panel()
        self.assertEqual(len(self.dc.posted(chan)), 2)      # edited in place, not reposted
        health = self.dc.posted(chan)[0]["embeds"][0]
        self.assertIn("Laptop app up", health["description"])
        self.assertEqual(health["color"], d.RED)

    def test_logs_start_from_now_then_follow(self):
        feed = threads.Feed(self.s.db, self.s.lock)
        self.s.feed = feed
        feed.add("P1", {"source": "farm", "kind": "start", "run": "r1", "of": 2})
        (self.root / "crash_events.log").write_text("2026-12-16 04:00:00 service start\n", encoding="utf-8")
        self.b.logs()      # first run: cursors set, the past not posted
        p1t = self.dc.thread("P1")
        self.assertEqual(len(self.dc.posted(p1t)), 1)      # only the thread's first card
        self.assertEqual(self.dc.posted(self.b.ch("laptop-console")), [])
        feed.add("P1", {"source": "eval", "kind": "answer", "case": "chat-1", "ok": True, "text": "ok answer"})
        with open(self.root / "crash_events.log", "a", encoding="utf-8") as f:
            f.write("2026-12-16 04:00:05 request n30 CHAT: hi\n")
        self.b.logs()
        p1 = self.dc.posted(p1t)
        self.assertEqual(len(p1), 2)
        self.assertIn("chat-1", p1[1]["content"])
        self.assertIn("eval case PASS case=chat-1", p1[1]["content"])
        self.assertTrue(p1[1]["content"].startswith("```ansi"))
        con = self.dc.posted(self.b.ch("laptop-console"))[0]["content"]
        self.assertTrue(con.startswith("```ansi"))
        self.assertIn("request received from=n30 kind=chat", con)
        self.assertNotIn("**", con)
        self.assertNotIn("📥", con)      # no emojis in the console
        self.assertIn("[", con)
        self.assertNotIn("text=", con)      # the N30's words stay on the laptop
        self.b.logs()
        self.assertEqual(len(self.dc.posted(p1t)), 2)      # nothing twice

    def test_console_shows_what_an_answer_cost(self):
        os.environ["GEEG_TOKEN_LOG"] = str(self.root / "tokens")
        try:
            import tokenlog
            (self.root / "tokens").mkdir()
            now = time.time()
            stamp = lambda t: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))
            (self.root / "crash_events.log").write_text("", encoding="utf-8")
            self.b.logs()
            (self.root / "tokens" / f"tokens-{time.strftime('%Y-%m-%d')}.jsonl").write_text(
                json.dumps({"at": now - 3, "brain": "L1", "prompt": 1240, "completion": 310}) + "\n", encoding="utf-8")
            with open(self.root / "crash_events.log", "a", encoding="utf-8") as f:
                f.write(f"{stamp(now - 10)} laptop model starts an answer\n{stamp(now - 2)} laptop model finished\n")
            self.b.logs()
            con = self.dc.posted(self.b.ch("laptop-console"))[-1]["content"]
            self.assertIn("answer finished model=L1 dur=8s tokens_in=1240 tokens_out=310", con)
        finally:
            os.environ.pop("GEEG_TOKEN_LOG", None)

    def test_steer_only_cfg_and_confirm(self):
        chan = self.b.ch("steer")
        self.b.steer_poll()      # first poll sets the cursor
        self.dc.say(chan, "help", author="7")      # someone else: ignored
        self.dc.say(chan, "help")
        self.dc.say(chan, "ask P1 delete the old files")
        self.assertEqual(self.b.steer_poll(), 2)
        posted = self.dc.posted(chan)
        self.assertIn("Steering Geeg", posted[0]["content"])
        self.assertIn("confirm", posted[1]["content"])
        code = posted[1]["content"].split("`confirm ")[1][:4]
        with self.s.lock:
            before = self.s.db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        self.dc.say(chan, f"confirm {code}")
        self.b.steer_poll()
        with self.s.lock:
            row = self.s.db.execute("SELECT want_worker, request FROM tasks ORDER BY id DESC LIMIT 1").fetchone()
            after = self.s.db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        self.assertEqual(after, before + 1)
        self.assertEqual(row["want_worker"], "P1")
        self.assertIn("Task #", self.dc.posted(chan)[2]["content"])

    def test_steer_personal_text_stays_off_worker_phones(self):
        chan = self.b.ch("steer")
        self.b.steer_poll()
        self.dc.say(chan, "ask P5 my number is 415-555-1234 remember it")
        self.b.steer_poll()
        self.assertIn("stays on the laptop", self.dc.posted(chan)[0]["content"])

    def test_steer_idle_device_and_stop(self):
        chan = self.b.ch("steer")
        self.b.steer_poll()
        self.dc.say(chan, "steer P1 shorter")
        self.dc.say(chan, "stop P1")
        self.dc.say(chan, "hold P5")
        self.b.steer_poll()
        out = [m["content"] for m in self.dc.posted(chan)]
        self.assertIn("isn't writing", out[0])
        self.assertIn("stop", out[1])
        self.assertIn("on hold", out[2])
        self.assertIn("P5", self.l.held)

    def test_loop_commands_write_inbox_files(self):
        self.b.split_inbox = self.root / "split" / "inbox"
        chan = self.b.ch("steer")
        self.b.steer_poll()
        self.dc.say(chan, "loop play", author="7")      # someone else: ignored
        self.dc.say(chan, "loop play")
        self.dc.say(chan, "loop pause")
        self.dc.say(chan, "yes q12")
        self.dc.say(chan, "no q13")
        self.dc.say(chan, "loop status")
        self.dc.say(chan, "loop stop")
        self.assertEqual(self.b.steer_poll(), 6)
        files = sorted(self.b.split_inbox.glob("*.json"))
        got = [json.loads(f.read_text()) for f in files]
        self.assertEqual(got, [{"cmd": "play", "by": "discord"}, {"cmd": "pause", "by": "discord"},
                               {"cmd": "yes", "by": "discord", "id": "q12"}, {"cmd": "no", "by": "discord", "id": "q13"},
                               {"cmd": "status", "by": "discord"}, {"cmd": "stop", "by": "discord"}])
        self.assertEqual(list(self.b.split_inbox.glob("*.tmp")), [])
        out = [m["content"] for m in self.dc.posted(chan)]
        self.assertIn("play", out[0])
        self.assertIn("q12", out[2])

    def test_ask_geeg_makes_a_live_handoff(self):
        chan = self.b.ch("steer")
        self.b.steer_poll()
        self.dc.say(chan, "what is a good name for a cat")
        self.b.steer_poll()
        self.assertIn("Geeg is on it", self.dc.posted(chan)[0]["content"])
        self.assertIn("discord", a.LIVE_SOURCES)      # cfg's own words: live, not background work

    def test_organize_moves_and_never_deletes(self):
        old = {"id": self.dc.nid(), "name": "pogo-chat", "type": 0, "parent_id": None}
        self.dc.channels.append(old)
        n = len(self.dc.channels)
        r = self.b.organize({"📦 POGOBOX": ["pogo-chat", "nope"]})
        self.assertEqual((r["made"], r["moved"], r["missing"]), (["📦 POGOBOX"], ["pogo-chat → 📦 POGOBOX"], ["nope"]))
        self.assertEqual(len(self.dc.channels), n + 1)
        self.assertIsNotNone(old["parent_id"])
        self.assertTrue(any(c["name"] == "pogo-chat" for c in self.b.server_map()))

    def test_tidy_clears_only_the_bots_old_posts_and_empty_categories(self):
        con = self.b.ch("laptop-console")
        self.b.dc.post(con, "```ansi\n[04:57:29] laptop model finished\n```")                  # format 1
        self.b.dc.post(con, None, [{"title": "🖥️ Laptop", "description": "`04:58` ✍️ started"}])  # format 2
        new = self.b.dc.post(con, d.code_chunks(d.console_lines([(time.time(), "laptop  service started", "ok")]))[0])
        self.dc.say(con, "cfg's own note")
        empty = {"id": self.dc.nid(), "name": "Live", "type": 4}
        tickets = {"id": self.dc.nid(), "name": "private-tickets", "type": 4}
        used = {"id": self.dc.nid(), "name": "📦 POGOBOX", "type": 4}
        self.dc.channels += [empty, tickets, used, {"id": self.dc.nid(), "name": "rentals", "type": 0, "parent_id": used["id"]}]
        p1 = self.dc.thread("P1")
        self.b.dc.post(p1, "```ansi\n[04:57:29] eval ✓ c1\n```")
        r = self.b.tidy()
        self.assertEqual(r["messages"], 3)
        left = [m.get("content") for m in self.dc.messages[con]]
        self.assertEqual(len(left), 2)
        self.assertIn("cfg's own note", left)
        self.assertEqual(self.dc.messages[con][0]["id"], new["id"])
        self.assertEqual([m["id"] for m in self.dc.messages[p1]], [p1])      # the thread's first card stays
        self.assertEqual(r["categories"], ["Live"])
        names = [c["name"] for c in self.dc.channels]
        self.assertIn("private-tickets", names)
        self.assertIn("📦 POGOBOX", names)
        self.assertIn(d.CATEGORY, names)
        self.assertEqual(self.b.state["log_format"], d.LOG_FORMAT)

    def test_threads_follow_the_model(self):
        p1 = self.dc.thread("P1")
        self.b.retitle([{"id": "P1", "model": "Huihui-Qwen3.5-2B-abliterated.Q8_0"}])
        t = next(t for t in self.dc.threads if t["id"] == p1)
        self.assertEqual(t["name"], "P1 · OnePlus 5T · Qwen3.5-2B Q8_0")
        n = len([c for c in self.dc.calls if c[0] == "PATCH"])
        self.b.retitle([{"id": "P1", "model": "Huihui-Qwen3.5-2B-abliterated.Q8_0"}])
        self.assertEqual(len([c for c in self.dc.calls if c[0] == "PATCH"]), n)      # no rename when nothing changed

    def test_rename_limit_never_holds_the_logs(self):
        self.dc.limited = True      # the next call answers 429
        slept = []
        self.b.dc.sleep = slept.append
        self.assertEqual(self.b.retitle([{"id": "P1", "model": "Huihui-Qwen3.5-2B-abliterated.Q8_0"}]), [])
        self.assertEqual(slept, [])
        self.assertGreater(self.b.state["retitle_after"], time.time())
        self.assertEqual(self.b.retitle([{"id": "P1", "model": "x"}]), [])      # waits its turn without calling

    def test_lost_state_finds_the_same_threads_and_cards(self):
        before = dict(self.b.state["threads"])
        self.b.panel()
        panel = dict(self.b.state["panel"])
        n = len(self.dc.threads)
        self.b.state = {"channels": {}}      # the state file came back empty after a cut
        self.b.setup(self.ids)
        self.assertEqual(len(self.dc.threads), n)      # no thread made twice
        self.assertEqual(self.b.state["threads"], before)
        self.b.panel()
        self.assertEqual(self.b.state["panel"], panel)

    def test_rate_limit_is_waited_out(self):
        self.dc.limited = True
        self.b.dc.post(self.b.ch("geeg-dev"), "hello")
        self.assertEqual(self.dc.posted(self.b.ch("geeg-dev"))[0]["content"], "hello")

    def test_outbox_and_docs(self):
        out = self.root / "outbox"
        out.mkdir()
        (out / "report-batch2.md").write_text("# Batch 2\n**Verdict:** passed\n**Ran** 8 phones\n**Problems** none", encoding="utf-8")
        (out / "report-q7.md").write_text("# Needs a yes\nKey test q7 wants to spend", encoding="utf-8")
        (out / "request-q8.md").write_text("Use the paid key?", encoding="utf-8")
        (out / "dev-q9.md").write_text("Loop paused. Reply `yes q9` or `no q9`.", encoding="utf-8")
        (out / "dev-pr7.md").write_text("PR 7 opened: Discord hub", encoding="utf-8")
        (out / "update-0.5.md").write_text("# Geeg 0.5 beta\nWhat's new\n## Phone\nFaster answers", encoding="utf-8")
        self.assertEqual(self.b.drain_outbox(), 3)
        upd = self.dc.posted(self.b.ch("updates"))[0]["embeds"]
        self.assertEqual(upd[0]["title"], "Geeg 0.5 beta")
        rep = self.dc.posted(self.dc.thread("Batch 2"))[0]
        self.assertEqual(rep["embeds"][0]["title"], "🧪 Batch 2")
        self.assertIn("PR 7", self.dc.posted(self.b.ch("geeg-dev"))[0]["embeds"][0]["description"])
        self.assertTrue((out / "sent").is_dir())
        held = sorted(f.name.split("-", 2)[2] for f in (out / "held").iterdir())
        self.assertEqual(held, ["dev-q9.md", "report-q7.md", "request-q8.md"])
        self.assertFalse(any("Needs a yes" in t["name"] for t in self.dc.threads))
        docs = self.root / "docs"
        docs.mkdir()
        (docs / "01-welcome.md").write_text("# Start\nsee <#steer>", encoding="utf-8")
        (docs / "02-a.md").write_text("# A\nhello <#steer>\n## One\n```\ncode\n```\n## Two\ntext", encoding="utf-8")
        self.assertEqual(self.b.docs(docs), {"01-welcome.md": "posted 1", "02-a.md": "posted 1"})
        start = self.dc.posted(self.b.ch("start-here"))[0]["embeds"][0]
        self.assertIn(f"<#{self.b.ch('steer')}>", start["description"])
        cards = self.dc.posted(self.dc.thread("A"))[0]["embeds"]
        self.assertEqual([c.get("title") for c in cards], ["A", "▸ One", "▸ Two"])
        self.assertIn("```\ncode\n```", cards[1]["description"])
        (docs / "02-a.md").write_text("# A\nhello again\n## One\nx\n## Two\ny", encoding="utf-8")
        self.assertEqual(self.b.docs(docs)["02-a.md"], "edited")
        self.assertIn("hello again", self.dc.posted(self.dc.thread("A"))[0]["embeds"][0]["description"])
        # the running loop holds an older copy of the state: its saves keep what the docs run wrote
        loop = d.Bridge({"guild_id": "1", "owner_ids": ["42"]}, self.b.dc, self.b.app, self.root / "state.json", self.root / "outbox")
        loop.state["docs2"] = {}
        loop.save()
        self.assertIn("02-a.md", json.loads((self.root / "state.json").read_text())["docs2"])
        self.assertEqual(self.b.docs(docs)["02-a.md"], "edited")


class StartsWithTheService(unittest.TestCase):
    def test_bridge_starts_only_when_set_up(self):
        import importlib.util
        from importlib.machinery import SourceFileLoader
        loader = SourceFileLoader("geeglaptop_dc", str(Path(__file__).parent / "GeegLaptop.pyw"))
        g = importlib.util.module_from_spec(importlib.util.spec_from_loader("geeglaptop_dc", loader))
        loader.exec_module(g)                  # load_module() is gone in Python 3.15
        root = Path(tempfile.mkdtemp())
        calls = []
        self.assertFalse(g.start_discord_bridge(root / "discord.json", popen=lambda *a, **k: calls.append(a)))
        (root / "discord.json").write_text("{}", encoding="utf-8")
        g.ROOT = root
        self.assertTrue(g.start_discord_bridge(root / "discord.json", popen=lambda *a, **k: calls.append(a)))
        self.assertEqual(calls[0][0][-2:], [str(Path(g.HERE) / "discord_bridge.py"), "run"])


class Config(unittest.TestCase):
    TOK = "M" + "T" * 25 + ".Gabcde." + "x" * 38

    def test_txt_file_and_plain_text(self):
        root = Path(tempfile.mkdtemp())
        (root / "discord.json.txt").write_text(f'{{"bot_token": "{self.TOK}", "username": "cfg"}}', encoding="utf-8")
        cfg, p = d.read_cfg(root)
        self.assertEqual((cfg["bot_token"], p.name), (self.TOK, "discord.json.txt"))
        (root / "discord.json.txt").write_text(f"token: {self.TOK}\nserver 123456789012345678\nusername cfg", encoding="utf-8")
        cfg, _ = d.read_cfg(root)
        self.assertEqual(cfg, {"bot_token": self.TOK, "guild_id": "123456789012345678"})

    def test_owner_and_server_from_the_token(self):
        fake = FakeDiscord()
        inner = fake.__call__

        def send(method, url, headers, data):
            if url.endswith("/oauth2/applications/@me"):
                return 200, {}, json.dumps({"owner": {"id": "42"}}).encode()
            if url.endswith("/users/@me/guilds"):
                return 200, {}, json.dumps([{"id": "7", "name": "home"}]).encode()
            return inner(method, url, headers, data)
        cfg = d.complete_cfg({"bot_token": "bot-token"}, d.Discord("bot-token", send, sleep=lambda s: None))
        self.assertEqual((cfg["owner_ids"], cfg["guild_id"], cfg["private"]), (["42"], "7", True))

    def test_setup_sets_the_icon_once(self):
        fake = FakeDiscord()
        b = d.Bridge({"guild_id": "1", "owner_ids": ["42"]}, d.Discord("bot-token", fake, sleep=lambda s: None),
                     d.App("http://127.0.0.1:9", "x"), Path(tempfile.mkdtemp()) / "s.json")
        b.setup(["P1"])
        patch = [c for c in fake.calls if c[0] == "PATCH" and c[1] == "/users/@me"]
        self.assertEqual(len(patch), 1)
        self.assertTrue(patch[0][2]["avatar"].startswith("data:image/png;base64,"))



class AlwaysOn(unittest.TestCase):
    def test_run_waits_for_the_app_instead_of_quitting(self):
        os.environ["GEEG_DISCORD_LOCK_PORT"] = "18779"
        try:
            calls, slept = [], []

            def make_bridge():
                calls.append(1)
                raise SystemExit("laptop app not up")
            self.assertEqual(d.run_forever(make_bridge, slept.append, tries=3), 1)
            self.assertEqual((len(calls), slept), (3, [15, 30]))
        finally:
            os.environ.pop("GEEG_DISCORD_LOCK_PORT", None)

    def test_install_runs_on_battery_with_no_time_limit(self):
        got = []
        out = d.install(lambda cmd: (got.append(cmd), type("R", (), {"returncode": 0, "stderr": ""})())[1])
        self.assertEqual(out, ["Geeg Discord bridge: ok", "Startup shortcut: ok"])
        ps = got[0][-1]
        for want in ("-AllowStartIfOnBatteries", "-DontStopIfGoingOnBatteries", "-Seconds 0", "-Minutes 5", "IgnoreNew"):
            self.assertIn(want, ps)
        self.assertIn("discord_bridge.py", got[1][-1])

    def test_log_file_is_kept_small(self):
        p = Path(tempfile.mkdtemp()) / "logs" / "b.log"
        t = d._Tee(p, keep=1000)
        for _ in range(100):
            t.write("x" * 50 + "\n")
        self.assertLess(p.stat().st_size, 1200)


if __name__ == "__main__":
    unittest.main()
