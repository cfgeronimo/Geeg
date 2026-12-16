"""The hub: four-way routing, helpers, the shared log. Run: python test_hub.py"""
import json
import sqlite3
import threading
import unittest
from pathlib import Path

import laptop_app as a
from hub import Hub, calculate, product_of
from learner import MIN_MODEL_B
from triage import Triage

KINDS = [k for k in MIN_MODEL_B if k.isupper()]
PHONES = [{"id": "P1", "up": True, "busy": False, "hot": False, "held": False, "size_b": 2},
          {"id": "P5", "up": True, "busy": False, "hot": False, "held": False, "size_b": 2},
          {"id": "P7", "up": True, "busy": False, "hot": False, "held": False, "size_b": 4}]


def make(devices=PHONES, ask=None):
    db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
    lock = threading.RLock()
    t = Triage(db, lock, a.classify, KINDS, ask, a._KIND_RULES)
    return Hub(db, lock, t, lambda: devices, now=lambda: 1797400000.0)


class HubTest(unittest.TestCase):
    def test_benchmark_routes_with_the_laptop_model_down(self):
        """The finish plan asks for 27 of 30 right routes; the rules alone must get there."""
        tasks = json.loads((Path(__file__).parent / "results" / "benchmark30.json").read_text())["tasks"]
        self.assertEqual(len(tasks), 30)
        h, wrong = make(), []
        for t in tasks:
            d = h.route(t["prompt"])
            if (d["route"], d["tool"], d["product"]) != (t["route"], t["tool"], t["product"]):
                wrong.append((t["id"], d["route"], d["tool"], d["product"]))
        self.assertLessEqual(len(wrong), 3, wrong)
        print(f"\nroutes right: {30 - len(wrong)}/30 {wrong}")

    def test_calculator_is_exact_and_refuses_anything_else(self):
        self.assertEqual(calculate("4,812 times 379"), "1,823,748")
        self.assertEqual(calculate("15% of 80"), "12")
        self.assertEqual(calculate("(4 + 5) * 3 / 2"), "13.5")
        self.assertEqual(calculate("2 ^ 10"), "1,024")
        for bad in ("__import__('os')", "9 ** 9 ** 9", "1/0", "two plus two", "open('x')"):
            self.assertIsNone(calculate(bad), bad)
        h = make()
        self.assertEqual(h.run_helper("calculator", "What is 17 times 23?"), "Calculator: 17 times 23 = 391")
        self.assertIn("2026", h.run_helper("clock", "what time is it"))

    def test_products(self):
        self.assertEqual(product_of("draw a logo for my shop"), "image")
        self.assertEqual(product_of("put my expenses in a spreadsheet"), "spreadsheet")
        self.assertEqual(product_of("write a python script that renames files"), "code")
        self.assertEqual(product_of("draft a letter to my landlord"), "document")
        self.assertEqual(product_of("why is the sky blue"), "answer")

    def test_devices_decide_worker_and_swarm(self):
        given = "Extract the dates from this: starts March 3, ends June 15."
        big = ("research and compare the Pixel 4a, the OnePlus 5T and the Moto G as workers, "
               "with battery, heat and speed for each of them")
        self.assertEqual(make().route(given)["route"], "worker")
        self.assertEqual(make().route(big)["route"], "swarm")
        hot = [dict(p, hot=True) for p in PHONES]
        self.assertEqual(make(hot).route(given)["route"], "direct")          # no cool phone: the brain does it
        one = [PHONES[0], dict(PHONES[1], up=False), dict(PHONES[2], held=True)]
        d = make(one).route(big)
        self.assertEqual(d["route"], "direct")                               # a swarm of one is not a swarm
        self.assertIn("fewer than two", d["why"])
        self.assertEqual(make().route("summarize this on P5: the lease starts in March")["target"], "P5")

    def test_a_pick_by_name_wins_but_helpers_still_run(self):
        h = make()
        d = h.route("What is 17 times 23?", picked="helm")
        self.assertEqual((d["route"], d["tool"]), ("direct", "calculator"))
        self.assertEqual(h.route("draw a cat", picked="P1")["route"], "worker")
        self.assertEqual(h.route("who wrote Dune", picked="swarm")["route"], "swarm")
        self.assertEqual(h.route("what's the latest news on Mars", picked="L1")["tool"], None)

    def test_one_log_for_every_source(self):
        h = make()
        d = h.route("What is 17 times 23?")
        hid = h.log("n30", "What is 17 times 23?", d)
        h.finish(hid, worker="Claude", model="claude-opus-5-5", seconds=1.9, ok=True)
        h.log("desktop", "who wrote Dune", h.route("who wrote Dune"), ok=1, seconds=4.0, worker="L1")
        h.log("worker", "status ping", None)
        rows = h.recent()
        self.assertEqual([r["source"] for r in rows], ["worker", "desktop", "n30"])
        self.assertEqual((rows[2]["route"], rows[2]["tool"], rows[2]["worker"], rows[2]["ok"]), ("tool", "calculator", "Claude", 1))
        self.assertEqual(len(h.recent(source="n30")), 1)
        self.assertEqual(h.summary()["direct"]["n"], 1)


class HubWiringTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        from chat import ChatEngine
        from mind import Mind
        from vault import Vault
        from test_laptop_app import FakeFetch, fresh
        from test_mind_chat import FakeStream
        self.s, self.l = fresh()
        root = tempfile.mkdtemp()
        self.m = Mind(root)
        self.fs = FakeStream("", "an answer")
        self.e = ChatEngine(self.m, Vault(root), self.l, self.s, a.classify, post=FakeFetch(), streamer=self.fs)
        t = Triage(self.s.db, self.s.lock, a.classify, KINDS, None, a._KIND_RULES)
        self.hub = self.e.hub = Hub(self.s.db, self.s.lock, t, lambda: a.phone_state(self.s, self.l),
                                    lambda kind, d: self.l.fits(kind, d))
        self.cid = self.m.new_conversation()["id"]

    def test_chat_goes_through_the_hub(self):
        evs = []
        meta = self.e.turn(self.cid, "What is 4,812 times 379?", {}, lambda ev, d: evs.append((ev, d)))
        self.assertEqual(meta["route"]["tool"], "calculator")
        self.assertIn("4,812 times 379 = 1,823,748", json.dumps(self.fs.bodies[-1]["messages"]))     # the model is handed the exact result
        self.assertEqual(meta["worker"], "L1")
        meta = self.e.turn(self.cid, "Extract the dates from this: starts March 3, ends June 15.", {}, lambda ev, d: None)
        self.assertEqual((meta["route"]["route"], meta["worker"]), ("worker", "L1"))                # the brain is free: no waiting on a phone
        self.m.truncate_conversation(self.cid, self.m.conversation(self.cid)["messages"][-2]["id"])
        self.hub.db.execute("DELETE FROM hub_log WHERE id=(SELECT MAX(id) FROM hub_log)")
        self.e.brain_busy = lambda: True
        meta = self.e.turn(self.cid, "Extract the dates from this: starts March 3, ends June 15.", {}, lambda ev, d: None)
        self.assertEqual(meta["route"]["route"], "worker")
        self.assertRegex(meta["worker"], r"^P\d")                                                  # one phone did it, the brain stayed free
        meta = self.e.turn(self.cid, "Extract the dates from this: starts March 3.", {"model": "L1"}, lambda ev, d: None)
        self.assertEqual(meta["worker"], "L1")                                                     # a pick by name wins
        meta = self.e.turn(self.cid, "draw a red bicycle", {}, lambda ev, d: None)
        self.assertIn("can't make pictures", meta["error"])
        rows = self.hub.recent()
        self.assertEqual([r["route"] for r in rows], ["tool", "direct", "worker", "tool"])
        self.assertEqual((rows[3]["source"], rows[3]["worker"], rows[3]["ok"], rows[0]["ok"]), ("desktop", "L1", 1, 0))
        self.assertTrue(all(r["ref"] == f"chat:{self.cid}" for r in rows))

    def test_a_spreadsheet_request_becomes_a_checked_file(self):
        import products
        from pathlib import Path
        self.e.products_root = Path(self.m.root if hasattr(self.m, "root") else __import__("tempfile").mkdtemp())
        self.fs.text = "```csv\nitem,cost\nmilk,3.5\nbread,2\n```"
        evs = []
        meta = self.e.turn(self.cid, "Make a spreadsheet of my grocery budget with item and cost", {}, lambda ev, d: evs.append((ev, d)))
        p = meta["product"]
        self.assertTrue(p["ok"], p)
        self.assertEqual((p["kind"], p["by"], meta["worker"]), ("spreadsheet", "L1", "L1"))
        self.assertTrue(products.locate(self.e.products_root, p["folder"], p["files"][1]))
        self.assertIsNone(products.locate(self.e.products_root, p["folder"], "../../mind.db"))
        saved = self.m.conversation(self.cid)["messages"][-1]["content"]
        self.assertIn(f"geeg://product/{p['folder']}/", saved)
        self.assertEqual(self.hub.recent()[0]["ok"], 1)
        self.fs.text = "```csv\nitem,cost\nmilk\n```"            # never right: says so, and the log shows a miss
        meta = self.e.turn(self.cid, "Make a spreadsheet of my grocery budget with item and cost", {}, lambda ev, d: None)
        self.assertFalse(meta["product"]["ok"])
        self.assertIn("couldn't finish", self.m.conversation(self.cid)["messages"][-1]["content"])
        self.assertEqual(self.hub.recent()[0]["ok"], 0)

    def test_a_picture_request_is_drawn_and_shown(self):
        import tempfile
        from pathlib import Path
        import imagegen
        from test_imagegen import FakeTool
        self.e.products_root = Path(tempfile.mkdtemp())
        tool = FakeTool("good")
        self.e.images = imagegen.Images(lambda: {"on": True, "exe": "sd", "model": "z.gguf", "name": "Z"}, lambda d: None, run=tool,
                                        exists=lambda p: True)
        self.fs.text = "A bright red bicycle leaning on a white wall in soft morning light, photo, shallow depth of field"
        meta = self.e.turn(self.cid, "draw a red bicycle", {}, lambda ev, d: None)
        p = meta["product"]
        self.assertTrue(p["ok"], p)
        self.assertEqual((p["prompt_by"], meta["worker"], meta["model"]), ("L1", "Z", "image"))
        self.assertIn("white wall", tool.cmds[0][tool.cmds[0].index("-p") + 1])       # the brain wrote the prompt the image model got
        self.assertIn(f"![draw a red bicycle](geeg://product/{p['folder']}/picture.png)", self.m.conversation(self.cid)["messages"][-1]["content"])
        self.assertEqual(self.hub.recent()[0]["ok"], 1)

    def test_media_commands_run_without_a_model(self):
        import media
        from test_media import FakeRun, R
        run = FakeRun(R(0, 'Playing "Alien" (1979) on the Apple TV.\n'), R(1, "", "Error: Spotify can't see your phone.\n"))
        self.hub.media_parse = media.parse
        self.e.media = media.Media(run=run, fetch=lambda url, timeout=6: {}, python="py")
        n = len(self.fs.bodies)
        meta = self.e.turn(self.cid, "Hey Geeg, play the movie Alien", {}, lambda ev, d: None)
        self.assertEqual((meta["route"]["tool"], meta["worker"], meta["media"]), ("media", "Media", {"command": "movie.play", "ok": True}))
        self.assertEqual(self.m.conversation(self.cid)["messages"][-1]["content"], 'Playing "Alien" (1979) on the Apple TV.')
        meta = self.e.turn(self.cid, "play Redbone by Childish Gambino", {"model": "L1"}, lambda ev, d: None)      # also with a model picked
        self.assertIn("Open Spotify on your iPhone", self.m.conversation(self.cid)["messages"][-1]["content"])
        self.assertEqual(len(self.fs.bodies), n)                                    # no model was asked
        self.assertEqual([r["ok"] for r in self.hub.recent()[:2]], [0, 1])
        self.assertEqual(self.hub.route("How do I play chess?")["tool"], None)

    def test_a_slow_part_moves_to_the_strongest_model(self):
        import time
        jobs = a.Jobs(self.s, self.l)
        self.l.knobs = {"baseline_rate": 0, "part_deadline_s": 30}
        jid = jobs.add("job", ["part one", "part two"], "research")
        j = jobs.get(jid)
        tid = j["parts"][0]["task_id"]
        self.s.transition(tid, "queued")
        self.s.transition(tid, "assigned", worker="P1")
        self.s.db.execute("UPDATE tasks SET updated=? WHERE id=?", (time.time() - 200, tid))
        jobs.tick()
        p = jobs.get(jid)["parts"][0]
        self.assertNotEqual(p["task_id"], tid)
        self.assertEqual(self.s.get(tid)["state"], "cancelled")
        new = self.s.get(p["task_id"])["request"]
        self.assertEqual((new["biggest"], new["avoid"], p["redo"]), (True, ["P1"], 2))
        self.assertIn("too slow on P1", p["note"])



class CodeProductWords(unittest.TestCase):
    def test_a_signature_or_a_language_makes_it_a_code_product(self):
        import hub
        self.assertEqual(hub.product_of("Write slugify(text) in Python with unittest tests"), "code")
        self.assertEqual(hub.product_of("Create fizzbuzz in Rust"), "code")
        self.assertEqual(hub.product_of("write tests for my patience"), "answer")

if __name__ == "__main__":
    unittest.main()
