"""Traces: one JSON object per line (`docs/HARNESS_PLAN.md`, section 6).

A trace file has three parts:

- a header line, `{"header": {...}}`: the run id, the scenario's id and version, the scenario
  set's digest, the configuration hash, the orchestrator settings sent to simhost, the devices,
  the model id of every role, the seeds and the grader version;
- one line per event, with exactly the fields `t`, `run_id`, `scenario_id`, `seed`, `seq`,
  `kind`, `task_id`, `device_id` and `attrs`. `t` is virtual time on the laptop's clock in
  milliseconds; `seq` counts from 0; `kind` is one of `KINDS`;
- a footer line, `{"footer": {...}}`: the final state, the cost and the scores.

Every line passes redaction before it is written: anything shaped like a provider key
(`sk-...`), a bearer token, an `authorization` or `x-api-key` header value, a value under a
secret-sounding key, and e-mail addresses become `[redacted]`. Events are redacted when they are
added, so the graders see what is written; the serialized line is checked once more. Keys are
sorted and the output is ASCII with `\n` line ends, so the bytes are stable.

The event vocabulary (the `op` attribute per kind) is listed in `OPS`; `schema.py` checks it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable

KINDS: tuple[str, ...] = (
    "task",
    "lease",
    "heartbeat",
    "tool_call",
    "approval",
    "artifact",
    "routing",
    "model_call",
    "fault",
    "budget",
)

# The `op` values each kind uses. `model_call` and `fault` events carry no `op`.
OPS: dict[str, tuple[str, ...]] = {
    "task": (
        "submit", "accepted", "refused", "state", "cancel_sent", "result_recorded", "result_sent",
        "result_answer", "result_converted", "exec_start", "exec_stop", "origin_notified",
        "decision", "plan", "aggregate", "submit_dropped", "submit_queued",
    ),
    "lease": ("claim", "decline", "claim_refused", "lost", "abandoned", "laptop_down", "laptop_restarted"),
    "heartbeat": ("beat", "ack", "device_changed", "session", "ledger", "status"),
    "tool_call": ("call", "refused"),
    "approval": ("request", "answer", "resolved", "closed", "refused"),
    "artifact": ("upload_start", "upload_interrupted", "stored", "refused", "skipped", "linked"),
    "routing": ("offer", "offer_received", "offer_repeat", "offer_lost"),
    "model_call": (),
    "fault": (),
    "budget": ("reserve", "settle", "refused", "estimator_fault", "scenario_skipped"),
}

EVENT_FIELDS: tuple[str, ...] = (
    "t", "run_id", "scenario_id", "seed", "seq", "kind", "task_id", "device_id", "attrs",
)

REDACTED = "[redacted]"

# Not preceded by a letter or digit, so words such as "task-0001" are left alone.
_KEY_RE = re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9][A-Za-z0-9_\-]{6,}")
_BEARER_RE = re.compile(r"(?i)\b(bearer)(\s+)(?!\[redacted\])[A-Za-z0-9._~+/=\-]{4,}")
_HEADER_RE = re.compile(
    r"(?i)\b(authorization|proxy-authorization|x-api-key)(\"?\s*[:=]\s*\"?)(?!\[redacted\])[^\r\n\"},\\]+"
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}")

_SECRET_KEYS = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "x-api-key",
        "api_key",
        "api-key",
        "apikey",
        "anthropic_api_key",
        "password",
        "secret",
        "token",
        "session_token",
        "access_token",
        "refresh_token",
        "key_value",
    }
)


def redact_text(text: str) -> str:
    """The text with provider keys, bearer tokens, auth header values and e-mail addresses
    replaced by `[redacted]`."""
    if not text:
        return text
    text = _KEY_RE.sub(REDACTED, text)
    text = _BEARER_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", text)
    text = _HEADER_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", text)
    text = _EMAIL_RE.sub(REDACTED, text)
    return text


def redact(value: Any) -> Any:
    """A redacted copy of a JSON value: strings are cleaned, and the value under a secret-sounding
    key (`authorization`, `x-api-key`, `api_key`, `token`, ...) is replaced whole."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            clean_key = redact_text(str(key))
            if str(key).lower() in _SECRET_KEYS and item is not None:
                out[clean_key] = REDACTED
            else:
                out[clean_key] = redact(item)
        return out
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    return value


def canonical(value: Any) -> str:
    """Stable JSON text: sorted keys, no spaces, ASCII only."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def line_of(value: Any) -> str:
    """One trace line: the value redacted, serialized canonically, and checked once more."""
    return redact_text(canonical(redact(value)))


class Trace:
    """The events of one scenario run with one seed, redacted as they are added."""

    def __init__(self, run_id: str, scenario_id: str, seed: int) -> None:
        self.run_id = run_id
        self.scenario_id = scenario_id
        self.seed = seed
        self.events: list[dict[str, Any]] = []

    def add(
        self,
        t: int,
        kind: str,
        *,
        task_id: str | None = None,
        device_id: str | None = None,
        **attrs: Any,
    ) -> dict[str, Any]:
        if kind not in KINDS:
            raise ValueError(f"unknown trace kind '{kind}'")
        event = {
            "t": int(t),
            "run_id": self.run_id,
            "scenario_id": self.scenario_id,
            "seed": self.seed,
            "seq": len(self.events),
            "kind": kind,
            "task_id": task_id,
            "device_id": device_id,
            "attrs": redact(attrs),
        }
        self.events.append(event)
        return event


def render(header: dict[str, Any], events: Iterable[dict[str, Any]], footer: dict[str, Any]) -> bytes:
    """The bytes of a trace file."""
    lines = [line_of({"header": header})]
    lines.extend(line_of(event) for event in events)
    lines.append(line_of({"footer": footer}))
    return ("\n".join(lines) + "\n").encode("ascii")


def write_trace(path: str | Path, header: dict[str, Any], events: Iterable[dict[str, Any]], footer: dict[str, Any]) -> bytes:
    """Writes a trace file and returns its bytes. Written in binary, so line ends stay `\\n`."""
    data = render(header, events, footer)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return data


def parse_trace(data: bytes | str) -> tuple[dict[str, Any] | None, list[dict[str, Any]], dict[str, Any] | None]:
    """The header, the events and the footer of a trace's text. Raises ValueError on a line that is
    not a JSON object."""
    text = data.decode("ascii") if isinstance(data, bytes) else data
    header = None
    footer = None
    events: list[dict[str, Any]] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as error:
            raise ValueError(f"line {number} is not JSON: {error}") from None
        if not isinstance(value, dict):
            raise ValueError(f"line {number} is not a JSON object")
        if set(value) == {"header"}:
            header = value["header"]
        elif set(value) == {"footer"}:
            footer = value["footer"]
        else:
            events.append(value)
    return header, events, footer


def read_trace(path: str | Path) -> tuple[dict[str, Any] | None, list[dict[str, Any]], dict[str, Any] | None]:
    return parse_trace(Path(path).read_bytes())
