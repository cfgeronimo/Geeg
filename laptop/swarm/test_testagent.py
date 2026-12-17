"""Tests for the built-in testing agent: testagent.py, claudechat.py, web_testagent.py and the Desktop page hook.
All offline: split/fakeclaude.FakeClaudeApi stands in for Claude, temp folders only."""
import io
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import claudechat
import testagent as ta
import web_testagent
from split import autoloop
from split.fakeclaude import BudgetExhausted, FakeClaudeApi

WIDE = "Plan a made-up picnic for four friends: list the food, work out the cost at 3 dollars each, and write an invite."


def bank_cases():
    return [
        {"id": "chat-d01", "area": "chat", "set": "dev", "level": 2, "say": "say hi to Testy", "rubric": "natural",
         "tag": "personality"},
        {"id": "tasks-d01", "area": "tasks", "set": "dev", "level": 1, "say": "what's 12 times 7",
         "expect": {"all": ["84"]}, "tag": "tool args"},
        {"id": "chat-h01", "area": "chat", "set": "heldout", "level": 3, "say": "SECRET HELD OUT TEXT about Sam",
         "rubric": "natural", "tag": "personality"},
    ]


class Scripted:
    """Claude, scripted: each converse call takes the next reply from the list (blocks, text or an exception)."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.seen = []

    def __call__(self, req):
        if not req.get("converse"):
            return "The answer is 84."
        self.seen.append(req)
        return self.replies.pop(0) if self.replies else "done"


def tool(name, **inp):
    return {"type": "tool_use", "name": name, "input": inp}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # Windows can't delete a folder whose agent.db is still open: close every connection first (cleanups run
        # last-in first-out, so this runs before the folder is removed)
        conns, real_connect = [], ta.sqlite3.connect

        def connect(*a, **kw):
            c = real_connect(*a, **kw)
            conns.append(c)
            return c
        cp = mock.patch.object(ta.sqlite3, "connect", connect)
        cp.start()
        self.addCleanup(lambda: [c.close() for c in conns])
        self.addCleanup(cp.stop)
        d = Path(self.tmp.name)
        self.bank = d / "repo" / "evalloop" / "bank"
        self.bank.mkdir(parents=True)
        (self.bank / "cases.jsonl").write_text("# made up\n" + "".join(json.dumps(c) + "\n" for c in bank_cases()),
                                               encoding="utf-8")
        (self.bank / "rubrics.json").write_text(json.dumps({"natural": {"v": 1, "text": "sounds natural"}}))
        (d / "repo" / "evalloop" / "NOTES.md").write_text("Notes: chat-d01 passed, chat-h01 failed.\n")
        (d / "repo" / "docs").mkdir()
        (d / "repo" / "docs" / "X.md").write_text("A doc.\n")
        self.split = d / "split"
        self.split.mkdir()
        env = {"GEEG_ROOT": str(d / "geeg"), "GEEG_SPLIT_ROOT": str(self.split),
               "GEEG_ROLES": str(d / "roles.json")}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        self.repo = d / "repo"
        self.dir = d

    def agent(self, *replies, **kw):
        self.claude = Scripted(*replies)
        self.api = FakeClaudeApi(self.claude, budget_usd=kw.pop("budget_usd", None))
        docs = tuple((label, self.repo / rel) for label, rel in (("NOTES", "evalloop/NOTES.md"), ("X", "docs/X.md")))
        with mock.patch.object(ta, "PACK_DOCS", (("Knowledge pack", ta.PROMPTS / "knowledge.md"),) + docs):
            ag = ta.Agent(self.dir / "agent", api=self.api, split_root=self.split, repo=self.repo, bank=self.bank)
        ag.pack_docs = docs
        return ag

    def run_turn(self, ag, cid, text, **kw):
        events = []
        with mock.patch.object(ta, "PACK_DOCS", (("NOTES", self.repo / "evalloop" / "NOTES.md"),)):
            out = ag.turn(cid, text, emit=lambda e, d: events.append((e, d)), **kw)
        return out, events


class TurnTests(Base):
    def test_tool_loop_streams_and_stores_a_valid_history(self):
        ag = self.agent([{"type": "thinking", "thinking": "check the loop", "signature": "sig"},
                         tool("loop_status"), tool("list_cases", area="chat")],
                        [{"type": "text", "text": "The loop is **stopped**. Chat has 1 case I can see."}])
        cid = ag.new_conversation()["id"]
        out, ev = self.run_turn(ag, cid, "where does testing stand?")
        self.assertTrue(out["ok"])
        kinds = [e for e, _ in ev]
        for k in ("thinking", "tool", "tool_done", "text", "done"):
            self.assertIn(k, kinds)
        self.assertEqual(out["model"], "claude-opus-5-5")                    # the test_agent role
        # the second request carried the tool results right after the tool_use turn, held-out never in them
        second = self.claude.seen[1]["messages"]
        self.assertEqual([m["role"] for m in second], ["user", "assistant", "user"])
        results = second[2]["content"]
        self.assertEqual({b["type"] for b in results}, {"tool_result"})
        blob = json.dumps(second)
        self.assertNotIn("chat-h01", blob)
        self.assertNotIn("SECRET HELD OUT", blob)
        self.assertIn("chat-d01", blob)
        # the thinking block went back unchanged, with its signature
        self.assertEqual(second[1]["content"][0], {"type": "thinking", "thinking": "check the loop", "signature": "sig"})
        # system: the charter, then the cached pack with held-out ids blanked
        sysb = self.claude.seen[0]["system"]
        self.assertIn("testing agent", sysb[0]["text"])
        self.assertEqual(sysb[-1]["cache_control"], {"type": "ephemeral"})
        self.assertIn("[held-out case]", sysb[-1]["text"])
        self.assertNotIn("chat-h01", sysb[-1]["text"])
        self.assertEqual(self.claude.seen[0]["tag"], "test-agent")
        v = ag.view(cid)
        self.assertEqual([i["kind"] for i in v["items"]], ["user", "assistant"])
        parts = v["items"][1]["parts"]
        self.assertEqual([p["t"] for p in parts], ["thinking", "tool", "tool", "text"])
        self.assertTrue(all(p["ok"] for p in parts if p["t"] == "tool"))
        self.assertEqual(v["title"], "where does testing stand?")
        self.assertGreater(v["cost_usd"], 0)
        self.assertGreater(self.api.spent("test-agent"), 0)

    def test_planning_asks_go_to_fable(self):
        ag = self.agent("A plan.")
        cid = ag.new_conversation()["id"]
        out, _ = self.run_turn(ag, cid, "Plan the next three batches")
        self.assertEqual(out["model"], "claude-fable-5-2")
        self.assertEqual(self.claude.seen[0]["effort"], "medium")
        out, _ = self.run_turn(ag, cid, "thanks", model="claude-haiku-5-5")
        self.assertEqual(out["model"], "claude-haiku-5-5")

    def test_personal_text_never_reaches_claude(self):
        ag = self.agent("never")
        cid = ag.new_conversation()["id"]
        out, ev = self.run_turn(ag, cid, "email the results to someone@example.com please")
        self.assertFalse(out["ok"])
        self.assertEqual(self.claude.seen, [])
        self.assertIn("stays on the laptop", ev[0][1]["message"])
        self.assertEqual(ag.view(cid)["items"], [])

    def test_edit_and_retry_replace_the_tail(self):
        ag = self.agent("one", "two", "three", "four")
        cid = ag.new_conversation()["id"]
        self.run_turn(ag, cid, "first")
        self.run_turn(ag, cid, "second")
        first_id = ag.view(cid)["items"][0]["id"]
        self.run_turn(ag, cid, "first, edited", edit_of=first_id)
        v = ag.view(cid)
        self.assertEqual([i.get("text") for i in v["items"] if i["kind"] == "user"], ["first, edited"])
        self.run_turn(ag, cid, "", retry=True)
        v = ag.view(cid)
        self.assertEqual([i.get("text") for i in v["items"] if i["kind"] == "user"], ["first, edited"])
        self.assertEqual(v["items"][-1]["parts"][-1]["text"], "four")

    def test_stop_mid_answer_keeps_history_valid(self):
        ag = self.agent([{"type": "text", "text": "x" * 200}, tool("loop_status")], "after")
        cid = ag.new_conversation()["id"]
        cancel = threading.Event()
        seen = []

        def emit(e, d):
            seen.append(e)
            if e == "text":
                cancel.set()
        with mock.patch.object(ta, "PACK_DOCS", ()):
            out = ag.turn(cid, "go", emit=emit, cancel=cancel)
        self.assertTrue(out["stopped"])
        msgs = ag.api_messages(cid)
        self.assertEqual(msgs[-1]["role"], "user")
        out, _ = self.run_turn(ag, cid, "carry on")
        self.assertTrue(out["ok"])
        roles = [m["role"] for m in self.claude.seen[-1]["messages"]]
        self.assertTrue(all(a != b for a, b in zip(roles, roles[1:])))       # no two turns of the same role

    def test_unrun_tool_use_gets_an_error_result(self):
        ag = self.agent("ok")
        cid = ag.new_conversation()["id"]
        ag.store.add(cid, "user", [{"type": "text", "text": "hi"}], {"text": "hi"})
        ag.store.add(cid, "assistant", [{"type": "tool_use", "id": "toolu_x", "name": "loop_status", "input": {}}], {})
        msgs = ag.api_messages(cid)
        self.assertEqual(msgs[-1]["content"][0]["tool_use_id"], "toolu_x")
        self.assertTrue(msgs[-1]["content"][0]["is_error"])

    def test_credit_out_is_said_plainly(self):
        ag = self.agent(BudgetExhausted("credit"))
        cid = ag.new_conversation()["id"]
        out, ev = self.run_turn(ag, cid, "status?")
        self.assertFalse(out["ok"])
        self.assertTrue(any(e == "error" and "credit is spent" in d["message"] for e, d in ev))
        self.assertIn("credit is spent", ag.view(cid)["items"][-1]["parts"][0]["text"])

    def test_one_turn_at_a_time_per_chat(self):
        ag = self.agent("x")
        cid = ag.new_conversation()["id"]
        ag.busy[cid] = threading.Event()
        out, ev = self.run_turn(ag, cid, "hi")
        self.assertFalse(out["ok"])
        self.assertIn("still answering", ev[0][1]["message"])


class ToolTests(Base):
    def run(self, result=None):
        return super().run(result)

    def tool(self, ag, name, **args):
        return ag.run_tool(1, "toolu_1", name, args)

    def test_held_out_cases_are_never_listed_read_or_tried(self):
        ag = self.agent()
        r = self.tool(ag, "list_cases")
        self.assertNotIn("chat-h01", r["text"])
        self.assertNotIn("SECRET", r["text"])
        self.assertFalse(self.tool(ag, "read_case", id="chat-h01")["ok"])
        self.assertFalse(self.tool(ag, "try_case", case_id="chat-h01")["ok"])
        self.assertFalse(self.tool(ag, "steer_next_batch", rerun_ids=["chat-h01"])["ok"])
        self.assertFalse(self.tool(ag, "read_doc", path="evalloop/bank/cases.jsonl")["ok"])
        self.assertFalse(self.tool(ag, "read_doc", path="../../etc/passwd")["ok"])
        doc = self.tool(ag, "read_doc", path="evalloop/NOTES.md")
        self.assertTrue(doc["ok"])
        self.assertIn("[held-out case]", doc["text"])
        self.assertNotIn("chat-h01", doc["text"])
        self.assertIn("docs/X.md", self.tool(ag, "read_doc")["text"])

    def test_try_case_runs_code_checks(self):
        ag = self.agent()
        r = self.tool(ag, "try_case", case_id="tasks-d01", model="claude-haiku-5-5")
        self.assertTrue(r["ok"])
        self.assertTrue(json.loads(r["text"])["code_check"]["pass"])
        self.assertEqual(self.api.calls[-1]["tag"], "test-agent")

    def test_loop_control_and_steering_go_through_the_loop(self):
        ag = self.agent()
        self.assertIn("playing", self.tool(ag, "loop_control", action="play")["text"])
        self.assertEqual(autoloop.Control(self.split).state()["by"], "test-agent")
        self.assertFalse(self.tool(ag, "loop_control", action="explode")["ok"])
        self.assertFalse(self.tool(ag, "steer_next_batch", focus=["nope"])["ok"])
        self.assertFalse(self.tool(ag, "steer_next_batch")["ok"])
        r = self.tool(ag, "steer_next_batch", focus=["chat"], note="look at tone", rerun_ids=["chat-d01"])
        self.assertTrue(r["ok"], r["text"])
        files = list((self.split / "inbox").glob("*.json"))
        self.assertEqual(len(files), 1)
        cmd = json.loads(files[0].read_text())
        self.assertEqual((cmd["cmd"], cmd["focus"], cmd["rerun"]), ("steer", ["chat"], ["chat-d01"]))
        # the loop turns the inbox file into a steering note
        lp = autoloop.AutoLoop(self.split, dry=True, bank=self.bank, outbox=self.dir / "outbox")
        lp.read_inbox()
        self.assertEqual(autoloop.open_steers(self.split)[0]["text"], "look at tone")
        st = json.loads(self.tool(ag, "loop_status")["text"])
        self.assertEqual(st["state"], "playing")
        self.assertEqual(st["open_steering"][0]["focus"], ["chat"])

    def test_drafts_and_cfg_yes_bank_add(self):
        ag = self.agent()
        bad = self.tool(ag, "draft_cases", area="chat", cases=[{"say": "say hi to Testy", "level": 2,
                                                                "tag": "personality", "rubric": "natural"}])
        self.assertFalse(bad["ok"])                                          # a duplicate of the bank
        dup_held = self.tool(ag, "draft_cases", area="chat", cases=[{"say": "SECRET HELD OUT TEXT about Sam",
                                                                     "level": 3, "tag": "personality",
                                                                     "rubric": "natural"}])
        self.assertFalse(dup_held["ok"])
        r = self.tool(ag, "draft_cases", area="chat", note="tone traps", cases=[
            {"say": WIDE, "level": 4, "tag": "reasoning step", "expect": {"all": ["12"]}, "ideal": "12 dollars"},
            {"say": "call 555-201-3344 for Sam", "level": 2, "tag": "personality", "rubric": "natural"},
            {"say": "no checks", "level": 2, "tag": "personality"}])
        self.assertTrue(r["ok"], r["text"])
        d = json.loads(r["text"])
        self.assertEqual(len(d["ids"]), 1)
        self.assertEqual(len(d["problems"]), 2)
        draft = self.split / "cases" / "proposed" / d["draft_file"]
        self.assertTrue(draft.exists())
        self.assertFalse((self.bank / "cases.jsonl").read_text().count(WIDE))     # the bank is untouched
        y = ag.run_tool(1, "toolu_9", "request_cfg_yes", {"kind": "bank_add", "what": "bank the tone case",
                                                         "why": "it failed twice", "draft_file": d["draft_file"]})
        self.assertTrue(y["ok"], y["text"])
        aid = y["approval"]
        self.assertFalse((self.split / "cases" / "approved").exists())       # nothing until cfg taps
        self.assertEqual(ag.pending_notes(1), [])
        a = ag.answer_approval(aid, True)
        self.assertEqual(a["status"], "yes")
        banked = autoloop.read_jsonl(self.split / "cases" / "approved" / f"{aid}.jsonl")
        self.assertEqual([c["id"] for c in banked], d["ids"])
        self.assertEqual(banked[0]["set"], "dev")
        items = autoloop.CfgYes(self.split).items()
        self.assertTrue(any(i["kind"] == "bank_add" and i["status"] == "yes" for i in items.values()))
        self.assertEqual(ag.answer_approval(aid, False)["status"], "yes")    # a second tap changes nothing
        notes = ag.pending_notes(1)
        self.assertEqual(len(notes), 1)
        self.assertIn("tapped Yes", notes[0])
        self.assertEqual(ag.pending_notes(1), [])
        # the approved cases join the loop's bank
        lp = autoloop.AutoLoop(self.split, dry=True, bank=self.bank, outbox=self.dir / "outbox")
        self.assertIn(d["ids"][0], {c["id"] for c in lp.cases()})

    def test_other_yes_kinds_are_only_recorded(self):
        ag = self.agent()
        y = ag.run_tool(1, "t", "request_cfg_yes", {"kind": "locked_target", "what": "chat target 90 to 85",
                                                   "why": "three batches at 86"})
        a = ag.answer_approval(y["approval"], False)
        self.assertEqual(a["status"], "no")
        self.assertIn("nothing was changed", a["result"])
        self.assertFalse(ag.run_tool(1, "t", "request_cfg_yes", {"kind": "launch", "what": "x", "why": "y"})["ok"])

    def test_private_lines_are_withheld_but_dates_survive(self):
        ag = self.agent()
        rd = self.split / "reports"
        rd.mkdir(parents=True, exist_ok=True)
        (rd / "b7.md").write_text("# Batch 7\nStarted 2026-12-16T15:06Z\nmail sam@example.com about it\nchat 91\n")
        r = ag.run_tool(1, "t", "read_report", {"name": "b7.md"})
        self.assertTrue(r["ok"], r["text"])
        self.assertNotIn("sam@example.com", r["text"])
        self.assertIn("withheld by the privacy screen", r["text"])
        self.assertIn("chat 91", r["text"])
        s = self.tool(ag, "loop_status")
        self.assertTrue(s["ok"], s["text"])

    def test_prompt_change_is_a_proposal(self):
        ag = self.agent()
        r = self.tool(ag, "draft_prompt_change", target="rubric natural", before="a", after="b", why="too lenient")
        self.assertTrue(r["ok"])
        self.assertIn("After (proposal)", next((self.split / "proposals").glob("agent-*.md")).read_text())

    def test_unknown_tool_and_bad_input(self):
        ag = self.agent()
        self.assertFalse(self.tool(ag, "rm_rf")["ok"])
        self.assertFalse(ag.run_tool(1, "t", "loop_status", {}, bad=True)["ok"])

    def test_devtask_runs_in_the_background(self):
        ag = self.agent()
        self.assertFalse(self.tool(ag, "run_devtask", task="explode")["ok"])
        with mock.patch("split.devtasks.run", return_value={"status": "ok", "cost_usd": 0.01, "output": ["x.md"]}):
            r = self.tool(ag, "run_devtask", task="triage_logs")
            jid = json.loads(r["text"])["job"]
            for _ in range(100):
                if ag.devjobs[jid]["state"] != "running":
                    break
                threading.Event().wait(0.01)
        s = json.loads(self.tool(ag, "devtask_status", job=jid)["text"])
        self.assertEqual(s["state"], "done")


class ClaudeChatTests(unittest.TestCase):
    def sse(self, *events):
        lines = []
        for e in events:
            lines += [f"event: {e['type']}\n".encode(), f"data: {json.dumps(e)}\n".encode(), b"\n"]
        return lines

    def fake_http(self, lines):
        def http(body, beta, timeout):
            self.body, self.beta = body, beta
            return claudechat.sse_events(lines), {"request-id": "req_1"}, lambda: None
        return http

    def test_stream_rebuilds_blocks_and_charges_the_ledger(self):
        lines = self.sse(
            {"type": "message_start", "message": {"id": "m1", "model": "claude-opus-5-5",
                                                  "usage": {"input_tokens": 100, "cache_read_input_tokens": 1000}}},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "hmm"}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "s1"}},
            {"type": "content_block_stop", "index": 0},
            {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "Hel"}},
            {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "lo"}},
            {"type": "content_block_stop", "index": 1},
            {"type": "content_block_start", "index": 2, "content_block": {"type": "tool_use", "id": "tu1",
                                                                          "name": "read_case", "input": {}}},
            {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": '{"id": "ch'}},
            {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": 'at-d01"}'}},
            {"type": "content_block_stop", "index": 2},
            {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 50}},
            {"type": "message_stop"})
        ev = []
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"GEEG_CLAUDE_SPEND": d}):
            import claudeapi
            out = claudechat.converse([{"role": "user", "content": "hi"}], system="S", tools=[
                {"name": "read_case", "description": "x", "input_schema": {"type": "object"}}], tag="test-agent",
                on_event=lambda k, dd: ev.append((k, dd)), http=self.fake_http(lines))
            self.assertAlmostEqual(claudeapi.spent("test-agent"), out["cost_usd"], places=6)
        self.assertEqual(out["content"][0], {"type": "thinking", "thinking": "hmm", "signature": "s1"})
        self.assertEqual(out["content"][1]["text"], "Hello")
        self.assertEqual(out["content"][2]["input"], {"id": "chat-d01"})
        self.assertNotIn("_json", out["content"][2])
        self.assertEqual(out["stop_reason"], "tool_use")
        self.assertGreater(out["cost_usd"], 0)
        self.assertEqual([k for k, _ in ev], ["thinking", "text", "text", "tool"])
        self.assertTrue(self.body["stream"])
        self.assertTrue(self.body["tools"][0]["eager_input_streaming"])
        self.assertEqual(self.body["thinking"], {"type": "adaptive", "display": "summarized"})
        self.assertEqual(self.body["fallbacks"], "default")
        self.assertNotIn("temperature", self.body)
        self.assertEqual(self.body["system"][0]["cache_control"], {"type": "ephemeral"})

    def test_bad_tool_json_is_marked_and_echo_respects_fallback(self):
        lines = self.sse(
            {"type": "message_start", "message": {"model": "claude-opus-5-5", "usage": {"input_tokens": 1}}},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "id": "a", "name": "x"}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": '{"tru'}},
            {"type": "message_delta", "delta": {"stop_reason": "max_tokens"}, "usage": {"output_tokens": 3}})
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"GEEG_CLAUDE_SPEND": d}):
            out = claudechat.converse([{"role": "user", "content": "hi"}], http=self.fake_http(lines))
        self.assertTrue(out["content"][0]["_bad_input"])
        self.assertNotIn("_bad_input", claudechat.echo(out["content"])[0])
        content = [{"type": "thinking", "thinking": "", "signature": "a"}, {"type": "text", "text": "par"},
                   {"type": "tool_use", "id": "t0", "name": "x", "input": {}}, {"type": "fallback"},
                   {"type": "text", "text": "tial"}, {"type": "tool_use", "id": "t1", "name": "y", "input": {}}]
        self.assertEqual([b["type"] for b in claudechat.echo(content)], ["text", "fallback", "text", "tool_use"])
        self.assertEqual([b["id"] for b in claudechat.runnable_tool_uses(content)], ["t1"])

    def test_cancel_returns_the_partial_text_only(self):
        lines = self.sse(
            {"type": "message_start", "message": {"model": "claude-haiku-5-5", "usage": {"input_tokens": 1}}},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "par"}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "tial"}})
        cancel = threading.Event()
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"GEEG_CLAUDE_SPEND": d}):
            out = claudechat.converse([{"role": "user", "content": "hi"}], model="claude-haiku-5-5",
                                      on_event=lambda k, dd: cancel.set(), cancel=cancel, http=self.fake_http(lines))
        self.assertTrue(out["stopped"])
        self.assertEqual(out["content"], [{"type": "text", "text": "par"}])
        self.assertNotIn("fallbacks", self.body)

    def test_stream_error_event_raises(self):
        lines = self.sse({"type": "message_start", "message": {"model": "m", "usage": {}}},
                         {"type": "error", "error": {"type": "overloaded_error", "message": "busy"}})
        import claudeapi
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"GEEG_CLAUDE_SPEND": d}):
            with self.assertRaises(claudeapi.ClaudeAPIError):
                claudechat.converse([{"role": "user", "content": "hi"}], http=self.fake_http(lines))
            self.assertEqual(claudeapi._load()["pending"], {})                   # the reservation was settled


class FakeHandler:
    def __init__(self):
        self.sent = None
        self.wfile = io.BytesIO()
        self.status = None

    def send(self, code, body):
        self.sent = (code, body)
        return True

    def send_response(self, code):
        self.status = code

    def send_header(self, *a):
        pass

    def end_headers(self):
        pass


class WebTests(Base):
    def test_routes_and_stream(self):
        ag = self.agent([tool("loop_status")], "All quiet.")
        h = FakeHandler()
        web_testagent.handle(h, "GET", ["testagent"], {}, None, ag)
        self.assertEqual(h.sent[1]["default"], "claude-opus-5-5")
        web_testagent.handle(h, "POST", ["testagent", "conversations"], {}, {}, ag)
        cid = h.sent[1]["id"]
        h2 = FakeHandler()
        with mock.patch.object(ta, "PACK_DOCS", ()):
            web_testagent.handle(h2, "POST", ["testagent", "conversations", str(cid), "send"], {}, {"text": "status"}, ag)
        body = h2.wfile.getvalue().decode()
        self.assertEqual(h2.status, 200)
        self.assertIn("event: tool\n", body)
        self.assertIn("event: text\n", body)
        self.assertIn("event: done\n", body)
        web_testagent.handle(h, "GET", ["testagent", "conversations", str(cid)], {}, None, ag)
        self.assertEqual(len(h.sent[1]["items"]), 2)
        web_testagent.handle(h, "POST", ["testagent", "conversations", str(cid)], {}, {"title": "Loop check"}, ag)
        web_testagent.handle(h, "GET", ["testagent", "conversations"], {}, None, ag)
        self.assertEqual(h.sent[1][0]["title"], "Loop check")
        web_testagent.handle(h, "POST", ["testagent", "approvals", "a9999"], {}, {"answer": "yes"}, ag)
        self.assertEqual(h.sent[0], 404)
        web_testagent.handle(h, "POST", ["testagent", "approvals", "a9999"], {}, {"answer": "maybe"}, ag)
        self.assertEqual(h.sent[0], 400)
        web_testagent.handle(h, "POST", ["testagent", "conversations", str(cid), "delete"], {}, {}, ag)
        web_testagent.handle(h, "GET", ["testagent", "conversations", str(cid)], {}, None, ag)
        self.assertEqual(h.sent[0], 404)

    def test_phone_token_reaches_only_chat_stop_and_cards(self):
        ok = [["testagent", "conversations"], ["testagent", "conversations", "4", "send"],
              ["testagent", "conversations", "4", "stop"], ["testagent", "approvals", "a3"]]
        no = [["testagent"], ["testagent", "conversations", "4"], ["testagent", "conversations", "4", "delete"],
              ["testagent", "approvals"], ["testagent", "conversations", "4", "send", "x"]]
        for p in ok:
            self.assertTrue(web_testagent.phone_may(p), p)
        for p in no:
            self.assertFalse(web_testagent.phone_may(p), p)

    def test_page_gets_the_test_agent(self):
        import laptop_app
        page = b"<html><body><main></main></body></html>"
        out = laptop_app.with_test_agent(page)
        self.assertIn(b'id="tagent"', out)
        self.assertEqual(laptop_app.with_test_agent(out), out)
        self.assertTrue(out.endswith(b"</body></html>"))


class PackTests(unittest.TestCase):
    def test_real_pack_loads_screens_and_fits(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"GEEG_ROOT": d}):
            ag = ta.Agent(Path(d) / "a", api=FakeClaudeApi(), split_root=Path(d) / "split")
            try:
                blocks = ag.pack()
                held = ag.heldout_ids()
            finally:
                ag.store.close()                     # Windows can't remove the folder while agent.db is open
        self.assertIn("testing agent", blocks[0]["text"])
        text = blocks[1]["text"]
        self.assertIn('<document name="Knowledge pack">', text)
        self.assertIn('<document name="docs/BATCH_FLOW.md">', text)
        self.assertNotIn("Left out of this pack", text)
        self.assertTrue(held)                                              # the real bank has held-out cases
        self.assertFalse([i for i in held if i in text])
        self.assertLess(len(text), 400_000)


if __name__ == "__main__":
    unittest.main()
