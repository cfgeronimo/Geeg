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

    def test_the_report_has_the_six_sections_in_order(self):
        r = {"route": {"right": 19, "of": 20, "wrong": [{"text": "x", "got": "direct", "want": "swarm"}]},
             "steer": {"phone": "P6", "passed": 6, "of": 6}, "uptime": {"answered": 10, "checks": 10}}
        text = b.report(1, r)
        heads = ["**Ran:**", "**Results:**", "**Phones:**", "**Problems:**", "**Changes I'd make:**", "**Decisions for next batch:**"]
        self.assertEqual([h for h in heads if h in text], heads)
        self.assertLess(text.index("**Ran:**"), text.index("**Decisions for next batch:**"))
        self.assertIn("P6", text)

    def test_a_step_that_failed_is_named_and_the_report_still_comes(self):
        text = b.report(1, {"route": {"ok": False, "error": "HTTPError 401"}, "uptime": {"checks": 2, "answered": 0}})
        self.assertIn("route did not run: HTTPError 401", text)

    def test_steps_wait_for_another_programs_lock_then_say_not_run(self):
        t = [0.0]
        seen = iter([{"who": "eval loop", "what": "farm"}, None])
        self.assertIsNone(b.wait_free(60, lambda s: None, lambda: next(seen), lambda s: t.__setitem__(0, t[0] + s), lambda: t[0]))
        held = b.wait_free(30, lambda s: None, lambda: {"who": "eval loop"}, lambda s: t.__setitem__(0, t[0] + s), lambda: t[0])
        self.assertEqual(held["who"], "eval loop")
        self.assertIsNone(b.wait_free(30, lambda s: None, lambda: {"who": "laptop app hand-off"}))

    def test_no_made_up_case_looks_personal(self):
        import screen
        for t, _, _ in b.ROUTE_CASES:
            if "remember" in t:
                continue
            self.assertIsNone(screen.looks_personal(t), t)


if __name__ == "__main__":
    unittest.main()
