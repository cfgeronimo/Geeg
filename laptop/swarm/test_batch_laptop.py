"""The laptop's batch script: scoring and the report, without a running app."""
import unittest

import batch_laptop as b
import test_hub


class BatchTest(unittest.TestCase):
    def test_routes_are_scored_by_route_and_tool(self):
        got = [("hi", "direct", None, {"route": "direct"}), ("1+1", "tool", "calculator", {"route": "tool", "tool": "clock"})]
        s = b.score_routes(got)
        self.assertEqual((s["right"], s["of"], s["rate"]), (1, 2, 0.5))
        self.assertEqual(s["wrong"][0]["got"], "tool/clock")

    def test_the_offline_hub_gets_the_helper_and_tool_cases_right(self):
        h = test_hub.make()
        tools = [(t, r, tool) for t, r, tool in b.ROUTE_CASES if r in ("tool", "worker") and tool != "media"]
        s = b.score_routes([(t, r, tool, h.route(t)) for t, r, tool in tools])
        self.assertEqual(s["wrong"], [])

    def test_the_report_follows_cfgs_layout_in_order(self):
        r = {"route": {"right": 19, "of": 20, "rate": 0.95, "wrong": [{"text": "x", "got": "direct", "want": "swarm"}]},
             "steer": {"phone": "P6", "passed": 6, "of": 6}, "uptime": {"answered": 10, "checks": 10},
             "device": {"cases": 20, "pass_rate": 0.95, "first_try_right": 0.9, "route_right": 0.95}}
        text = b.report(2, r, {"pass_rate": 0.8, "first_try_right": 0.7, "route_right": 0.8})
        heads = ["**Verdict:**", "## What we tested", "## Laptop", "**Results:**", "**What got better:**", "**Problems:**",
                 "**Decisions (already made):**", "**Device line:**", "## Tokens", "## Questions and decisions for you"]
        self.assertEqual([h for h in heads if h in text], heads)
        self.assertEqual(sorted(heads, key=text.index), heads)
        self.assertIn("passed 80% → 95%", text)
        self.assertIn("P6", text)
        self.assertNotRegex(text, r"\b[0-9a-f]{7,40}\b")      # no hashes

    def test_a_step_that_failed_is_named_and_the_report_still_comes(self):
        text = b.report(1, {"route": {"ok": False, "error": "HTTPError 401"}, "uptime": {"checks": 2, "answered": 0}})
        self.assertIn("routing (HTTPError 401)", text)
        self.assertIn("first measured batch", text)

    def test_steps_wait_for_another_programs_lock_then_say_not_run(self):
        t = [0.0]
        seen = iter([{"who": "eval loop", "what": "farm"}, None])
        self.assertIsNone(b.wait_free(60, lambda s: None, lambda: next(seen), lambda s: t.__setitem__(0, t[0] + s), lambda: t[0]))
        held = b.wait_free(30, lambda s: None, lambda: {"who": "eval loop"}, lambda s: t.__setitem__(0, t[0] + s), lambda: t[0])
        self.assertEqual(held["who"], "eval loop")
        self.assertIsNone(b.wait_free(30, lambda s: None, lambda: {"who": "laptop app hand-off"}))

    def test_the_case_file_loads_and_scores_ladder_levels(self):
        routes = b.load_cases("laptop_route")
        self.assertGreaterEqual(len(routes), 30)
        self.assertEqual({len(b.load_cases(k)) >= 5 for k in ("laptop_research", "laptop_firstword", "laptop_steer")}, {True})
        h = test_hub.make()
        got = [(c["say"], c["expect"]["route"], c["expect"].get("tool"), h.route(c["say"]), c["expect"].get("ladder"), c["id"])
               for c in routes if c["expect"].get("ladder") is not None]
        s = b.score_routes(got)
        self.assertEqual(len(s["cases"]), len(got))
        self.assertGreaterEqual(s["right"], len(got) - 3)       # the offline hub; misses are findings for the batch

    def test_research_facts_are_checked_without_case_or_commas(self):
        e = {"all": ["299792458", "1983"], "any": ["speed of light"], "any2": ["metre", "meter"]}
        self.assertTrue(b.facts_found("Since 1983 the Metre uses the Speed of Light, 299,792,458 m/s.", e)["ok"])
        self.assertEqual(b.facts_found("It uses light.", e)["missing"], ["299792458", "1983", "one of speed of light", "one of metre/meter"])

    def test_results_lines_in_the_swarm_format(self):
        r = {"route": {"cases": [{"id": "laptop-route-01", "pass": True, "answer": "direct L0"}]},
             "research": {"runs": [{"case": "laptop-research-01", "ok": True, "pass": False, "within_3_min": True,
                                    "facts_missing": ["Fresnel"], "seconds": 40.5, "answer": "a lens"}]},
             "firstword": {"error": "not run: eval loop held the laptop"}}
        rows = b.results_rows(r)
        self.assertEqual(rows[0]["phone"], "L-app")
        self.assertEqual((rows[1]["fixed"], rows[1]["cause"], rows[1]["ms"]), (False, "missing Fresnel", 40500))
        fw = [x for x in rows if x["case"].startswith("laptop-firstword")]
        self.assertEqual(len(fw), len(b.load_cases("laptop_firstword")))
        self.assertTrue(all(x["cause"] == "no answer" and x["error"] for x in fw))
        self.assertEqual(set(rows[0]), {"case", "trial", "phone", "answer", "ms", "fixed", "cause", "error"})

    def test_the_device_line_for_laptop_md(self):
        r = {"route": {"rate": 0.9, "cases": [{"id": "a", "pass": True}, {"id": "b", "pass": False}]},
             "research": {"runs": [{"case": "c", "pass": True, "first_try": False, "redos": 1}],
                          "cases": [{"id": "c", "pass": True}]},
             "steer": {"cases": [{"id": "s", "skipped": "x"}]},
             "uptime": {"power_cuts": 0, "service_starts_during_batch": 0},
             "tokens": {"calls": 3, "groups": [{"prompt": 100, "completion": 20}, {"prompt": 5, "completion": 1}]}}
        d = b.device_summary(r, "abc123")
        self.assertEqual((d["cases"], d["pass_rate"], d["first_try_right"], d["route_right"], d["research_redos"]),
                         (3, 0.667, 0.333, 0.9, 1))
        self.assertEqual(d["tokens"], {"calls": 3, "prompt": 105, "completion": 21})
        self.assertIn("**Device line:** passed 67%, right first time 33%", b.report(2, {**r, "device": d}))

    def test_simulated_runs_say_so(self):
        r = {"simulated": True, "route": {"cases": [{"id": "laptop-route-01", "pass": True, "answer": "direct L0"}]},
             "device": {"cases": 1, "pass_rate": 1.0}}
        self.assertTrue(b.results_rows(r)[0]["simulated"])
        text = b.report(2, r)
        self.assertIn("SIMULATED", text)
        self.assertIn("Device line (simulated laptop model)", text)

    def test_no_made_up_case_looks_personal(self):
        import screen
        texts = [t for t, _, _ in b.ROUTE_CASES] + [c["say"] for k in ("laptop_route", "laptop_research", "laptop_firstword", "laptop_steer")
                                                    for c in b.load_cases(k)]
        for t in texts:
            if "remember" in t:
                continue
            self.assertIsNone(screen.looks_personal(t), t)


if __name__ == "__main__":
    unittest.main()
