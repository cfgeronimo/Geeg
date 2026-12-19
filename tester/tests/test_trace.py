"""Traces: redaction before every line, sorted keys and stable bytes; reading them back."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from geeg_tester.trace import EVENT_FIELDS, Trace, parse_trace, read_trace, redact, redact_text, render, write_trace

from tests.support import fake_key


class Redaction(unittest.TestCase):
    def test_provider_keys_bearer_tokens_and_auth_headers_become_redacted(self) -> None:
        key = fake_key()
        cases = {
            f"use {key} now": "use [redacted] now",
            "Authorization: Bearer abc.DEF-123_xyz": "Authorization: [redacted]",
            "sent with bearer abc.DEF-123_xyz": "sent with bearer [redacted]",
            "x-api-key: 12345abcdef": "x-api-key: [redacted]",
            '"authorization": "Basic dXNlcjpwYXNz"': '"authorization": "[redacted]"',
            "mail me at owner@example.com": "mail me at [redacted]",
            "sk-proj-abcdefghijkl": "[redacted]",
        }
        for text, expected in cases.items():
            with self.subTest(text=text[:20]):
                self.assertEqual(redact_text(text), expected)

    def test_words_that_only_contain_sk_dash_are_left_alone(self) -> None:
        for text in ("task-0001-abc", "s11-partition-dns-latency", "risk-note-1234567", "disk-full-warning"):
            self.assertEqual(redact_text(text), text)

    def test_the_value_under_a_secret_sounding_key_is_replaced_whole(self) -> None:
        value = redact({"headers": {"Authorization": "Basic abc", "X-API-Key": "k1", "accept": "json"}, "token": 12345,
                        "nested": [{"api_key": "plain"}], "input_tokens": 7})
        self.assertEqual(value["headers"], {"Authorization": "[redacted]", "X-API-Key": "[redacted]", "accept": "json"})
        self.assertEqual(value["token"], "[redacted]")
        self.assertEqual(value["nested"], [{"api_key": "[redacted]"}])
        self.assertEqual(value["input_tokens"], 7)

    def test_an_event_is_redacted_when_it_is_added(self) -> None:
        trace = Trace("run-1", "s", 3)
        event = trace.add(10, "task", op="submit", goal=f"with {fake_key()}")
        self.assertEqual(event["attrs"]["goal"], "with [redacted]")
        self.assertEqual(sorted(event), sorted(EVENT_FIELDS))


class Bytes(unittest.TestCase):
    def events(self) -> list[dict]:
        trace = Trace("run-1", "s", 3)
        trace.add(5, "task", task_id="11111111-1111-4111-8111-111111111111", op="state", to="queued", **{"from": "created"})
        trace.add(7, "heartbeat", device_id="0" * 32, op="beat", leases=[], status={"battery_pct": 50, "free_slots": 1})
        return trace.events

    def test_render_sorts_keys_writes_ascii_with_line_feeds_and_is_stable(self) -> None:
        header = {"z": 1, "a": "é"}
        first = render(header, self.events(), {"scores": {}})
        second = render(dict(reversed(list(header.items()))), self.events(), {"scores": {}})
        self.assertEqual(first, second)
        self.assertNotIn(b"\r\n", first)
        self.assertTrue(first.endswith(b"\n"))
        first.decode("ascii")
        self.assertTrue(first.startswith(b'{"header":{"a":"\\u00e9","z":1}}\n'))

    def test_a_written_trace_reads_back(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "t" / "seed-1.jsonl"
            data = write_trace(path, {"run_id": "run-1"}, self.events(), {"events": 2})
            self.assertEqual(path.read_bytes(), data)
            header, events, footer = read_trace(path)
            self.assertEqual(header, {"run_id": "run-1"})
            self.assertEqual(events, self.events())
            self.assertEqual(footer, {"events": 2})

    def test_a_line_that_is_not_json_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            parse_trace(b'{"header": {}}\nnot json\n')

    def test_an_unknown_kind_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            Trace("r", "s", 1).add(1, "gossip")


if __name__ == "__main__":
    unittest.main()
