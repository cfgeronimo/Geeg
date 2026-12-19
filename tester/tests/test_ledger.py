"""Ledger: with a fake model, reserve, settle and refusal at the cap; no model call follows a
refusal; an actual above the reservation records an estimator fault; the bridge protocol."""

from __future__ import annotations

import io
import json
import unittest
from fractions import Fraction
from typing import Any

from geeg_tester.ledger import (
    CAP_MICROS, BridgeError, BridgeLedger, LedgerRefused, LocalLedger, PriceUnknown, cost_micros, estimate_input_tokens,
    reservation_micros,
)
from geeg_tester.model import BudgetExceeded, BudgetStopped, ModelWrapper


class CountingClient:
    """A fake model that answers every call and counts them."""

    def __init__(self, input_tokens: int = 50, output_tokens: int = 100) -> None:
        self.messages = self
        self.calls = 0
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens

    def create(self, **params: Any) -> dict[str, Any]:
        self.calls += 1
        return {"content": [{"type": "text", "text": "{}"}], "stop_reason": "end_turn",
                "usage": {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens}}


class Prices(unittest.TestCase):
    def test_the_input_estimate_is_one_token_per_three_characters_times_one_and_a_quarter(self) -> None:
        self.assertEqual(estimate_input_tokens(300), 125)
        self.assertEqual(estimate_input_tokens(301), 126)
        self.assertEqual(estimate_input_tokens(0), 0)
        self.assertEqual(estimate_input_tokens(300, Fraction(3, 2)), 150)

    def test_prices_are_micro_dollars_per_million_tokens_rounded_up(self) -> None:
        self.assertEqual(cost_micros("claude-haiku-5-5", 1_000_000 // 10, 0), 10_000)
        self.assertEqual(cost_micros("claude-sonnet-5-5", 0, 1_000), 10_000)
        self.assertEqual(cost_micros("claude-opus-5-5", 1_000_000, 0), 4_000_000)
        # The optimizer's own limit on Fable: 0.16 + 0.16 USD.
        self.assertEqual(cost_micros("claude-fable-5-2", 20_000, 4_000), 320_000)
        self.assertEqual(cost_micros("claude-haiku-5-5", 1, 0), 1)

    def test_a_model_without_a_price_or_a_haiku_prompt_past_its_price_is_not_estimated(self) -> None:
        with self.assertRaises(PriceUnknown):
            cost_micros("claude-unknown", 1, 1)
        with self.assertRaises(PriceUnknown):
            cost_micros("claude-haiku-5-5", 100_001, 1)

    def test_a_reservation_is_the_estimated_input_plus_the_output_limit(self) -> None:
        self.assertEqual(reservation_micros("claude-sonnet-5-5", 3_000, 1_000), cost_micros("claude-sonnet-5-5", 1_250, 1_000))


class Local(unittest.TestCase):
    def test_the_cap_is_one_dollar(self) -> None:
        self.assertEqual(LocalLedger().cap, CAP_MICROS)
        self.assertEqual(CAP_MICROS, 1_000_000)

    def test_reserve_then_settle_replaces_the_reservation_with_the_actual(self) -> None:
        ledger = LocalLedger()
        reservation = ledger.reserve(400_000, "claude-sonnet-5-5", "a call")
        self.assertEqual(ledger.remaining(), 600_000)
        self.assertEqual(ledger.settle(reservation, 1_000), 1_000)
        self.assertEqual(ledger.remaining(), 999_000)

    def test_a_reservation_past_the_cap_is_refused_and_so_is_everything_after(self) -> None:
        ledger = LocalLedger(prespent_micros=999_000)
        with self.assertRaises(LedgerRefused) as refused:
            ledger.reserve(2_000, "claude-sonnet-5-5", "too much")
        self.assertEqual(refused.exception.reason, "budget_exceeded")
        self.assertEqual((refused.exception.spent, refused.exception.cap), (999_000, 1_000_000))
        with self.assertRaises(LedgerRefused):
            ledger.reserve(1, "claude-haiku-5-5", "small")
        self.assertTrue(ledger.refused)

    def test_an_actual_above_the_reservation_records_an_estimator_fault_and_raises_the_factor(self) -> None:
        ledger = LocalLedger()
        reservation = ledger.reserve(100, "claude-haiku-5-5", "x")
        ledger.settle(reservation, 150)
        self.assertEqual(ledger.estimator_faults, [{"request": 1, "reserved": 100, "actual": 150}])
        self.assertEqual(ledger.factor, Fraction(5, 4) * Fraction(5, 4))

    def test_settling_twice_is_an_error(self) -> None:
        ledger = LocalLedger()
        reservation = ledger.reserve(10, "claude-haiku-5-5", "x")
        ledger.settle(reservation, 5)
        with self.assertRaises(ValueError):
            ledger.settle(reservation, 5)


class WithAFakeModel(unittest.TestCase):
    def test_every_call_reserves_first_and_settles_after(self) -> None:
        events: list[tuple[str, dict[str, Any]]] = []
        ledger = LocalLedger(on_event=lambda op, **attrs: events.append((op, attrs)))
        client = CountingClient()
        wrapper = ModelWrapper(ledger, client=client, env={})
        answer = wrapper.call("judge_tier4", system="s" * 300, prompt="p" * 300, what="t")
        self.assertEqual([op for op, _ in events], ["reserve", "settle"])
        self.assertEqual(answer.micros, cost_micros("claude-sonnet-5-5", 50, 100))
        self.assertEqual(events[0][1]["micros"], reservation_micros("claude-sonnet-5-5", 600, 1_500))
        self.assertEqual(ledger.spent, answer.micros)

    def test_at_the_cap_the_call_is_refused_and_no_model_call_follows(self) -> None:
        client = CountingClient()
        # 16,000 left: the first call reserves 15,002 and costs 1,100; the second's 15,002 no longer fits.
        ledger = LocalLedger(prespent_micros=CAP_MICROS - 16_000)
        wrapper = ModelWrapper(ledger, client=client, env={})
        wrapper.call("judge_tier4", system="s", prompt="p")
        calls = client.calls
        with self.assertRaises(BudgetExceeded):
            wrapper.call("judge_tier4", system="s", prompt="p")
        self.assertEqual(client.calls, calls, "the refused call reached the model")
        for role in ("judge_tier3", "simulation", "judge_tier4"):
            with self.assertRaises(BudgetStopped):
                wrapper.call(role, system="s", prompt="p")
        self.assertEqual(client.calls, calls, "a model was called after the refusal")
        self.assertTrue(wrapper.stopped)

    def test_an_actual_above_the_reservation_records_an_estimator_fault(self) -> None:
        client = CountingClient(input_tokens=90_000, output_tokens=10)
        ledger = LocalLedger()
        wrapper = ModelWrapper(ledger, client=client, env={})
        wrapper.call("simulation", system="short", prompt="short")
        self.assertEqual(len(ledger.estimator_faults), 1)
        fault = ledger.estimator_faults[0]
        self.assertGreater(fault["actual"], fault["reserved"])

    def test_the_optimizer_keeps_to_its_own_limit_per_pass(self) -> None:
        from geeg_tester.model import PassLimitExceeded

        client = CountingClient(input_tokens=15_000, output_tokens=3_000)
        wrapper = ModelWrapper(LocalLedger(), client=client, env={})
        wrapper.start_optimizer_pass()
        wrapper.call("optimizer", system="s", prompt="p" * 3_000, max_tokens=3_000)
        with self.assertRaises(PassLimitExceeded):
            wrapper.call("optimizer", system="s", prompt="p" * 3_000, max_tokens=3_000)
        self.assertEqual(client.calls, 1)
        with self.assertRaises(PassLimitExceeded):
            wrapper.call("optimizer", system="s", prompt="p" * 60_000, max_tokens=100)
        wrapper.start_optimizer_pass()
        wrapper.call("optimizer", system="s", prompt="p", max_tokens=100)
        self.assertEqual(client.calls, 2)


def bridge(answers: list[dict[str, Any]]) -> tuple[BridgeLedger, io.StringIO]:
    reader = io.StringIO("".join(json.dumps(answer) + "\n" for answer in answers))
    writer = io.StringIO()
    return BridgeLedger(reader, writer), writer


def written(writer: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in writer.getvalue().splitlines()]


class Bridge(unittest.TestCase):
    def test_reserve_and_settle_speak_the_agreed_lines(self) -> None:
        ledger, writer = bridge([{"op": "reserved", "request": 1, "ok": True}, {"op": "settled", "request": 1, "spent": 1234}])
        reservation = ledger.reserve(5000, "claude-haiku-5-5", "tier 3 judge")
        self.assertEqual(ledger.settle(reservation, 1234), 1234)
        self.assertEqual(written(writer), [
            {"op": "reserve", "request": 1, "micros": 5000, "model": "claude-haiku-5-5", "what": "tier 3 judge"},
            {"op": "settle", "request": 1, "micros": 1234},
        ])

    def test_a_refusal_carries_spent_and_cap_and_nothing_more_is_asked(self) -> None:
        ledger, writer = bridge([{"op": "reserved", "request": 1, "ok": False, "reason": "budget_exceeded", "spent": 999000, "cap": 1000000}])
        with self.assertRaises(LedgerRefused) as refused:
            ledger.reserve(5000, "claude-sonnet-5-5", "x")
        self.assertEqual((refused.exception.spent, refused.exception.cap), (999000, 1000000))
        with self.assertRaises(LedgerRefused):
            ledger.reserve(1, "claude-haiku-5-5", "y")
        self.assertEqual(len(written(writer)), 1, "a reservation was asked for after the refusal")

    def test_an_answer_to_another_request_or_silence_is_a_bridge_error(self) -> None:
        ledger, _ = bridge([{"op": "reserved", "request": 7, "ok": True}])
        with self.assertRaises(BridgeError):
            ledger.reserve(1, "claude-haiku-5-5", "x")
        ledger, _ = bridge([])
        with self.assertRaises(BridgeError):
            ledger.reserve(1, "claude-haiku-5-5", "x")

    def test_done_sends_the_summary(self) -> None:
        ledger, writer = bridge([])
        ledger.done({"runs": 3})
        self.assertEqual(written(writer), [{"op": "done", "summary": {"runs": 3}}])

    def test_the_wrapper_works_through_the_bridge(self) -> None:
        ledger, writer = bridge([{"op": "reserved", "request": 1, "ok": True}, {"op": "settled", "request": 1, "spent": 60}])
        client = CountingClient()
        ModelWrapper(ledger, client=client, env={}).call("judge_tier3", system="s", prompt="p")
        self.assertEqual([line["op"] for line in written(writer)], ["reserve", "settle"])
        self.assertEqual(client.calls, 1)


if __name__ == "__main__":
    unittest.main()
