"""The budget client (`docs/HARNESS_PLAN.md`, section 11, and ADR 0012).

Money is whole micro-dollars, and a cost is rounded up. Before every model call the wrapper in
`model.py` reserves the worst case: the estimated input tokens plus the call's output limit, at
the model's price. The input estimate is one token per three characters, times 1.25. After the
call the real usage replaces the reservation. A real usage above its reservation is an estimator
fault: it is recorded and the factor is raised by a quarter.

Two ledgers have the same interface:

- `BridgeLedger` talks to the eval bridge (`geeg-eval`, Rust) over the sidecar's standard input
  and output, one JSON object per line. The sidecar writes
  `{"op":"reserve","request":N,"micros":M,"model":"...","what":"..."}` and reads
  `{"op":"reserved","request":N,"ok":true}` or
  `{"op":"reserved","request":N,"ok":false,"reason":"budget_exceeded","spent":S,"cap":C}`;
  after the call it writes `{"op":"settle","request":N,"micros":ACTUAL}` and reads
  `{"op":"settled","request":N,"spent":S}`; at the end it writes `{"op":"done","summary":{...}}`.
  Standard output carries nothing else: the sidecar's ordinary output goes to standard error.
- `LocalLedger` is in-process, with the same 1,000,000 micro-dollar cap, for tests and for the
  simulated model calls of a deterministic run.

After a refusal a ledger refuses everything: the run stops and reports what it has.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from fractions import Fraction
from typing import IO, Any, Callable

CAP_MICROS = 1_000_000

# Micro-dollars per million tokens: (input, output). Read from Anthropic's pricing page on
# 2026-12-18 (HARNESS_PLAN section 11; the Haiku price holds for prompts up to 100,000 tokens).
PRICES: dict[str, tuple[int, int]] = {
    "claude-opus-5-5": (4_000_000, 20_000_000),
    "claude-sonnet-5-5": (2_000_000, 10_000_000),
    "claude-haiku-5-5": (100_000, 500_000),
    "claude-fable-5-2": (8_000_000, 40_000_000),
}
# Above this many prompt tokens no Haiku price has been entered, so no call is estimated.
PROMPT_LIMITS: dict[str, int] = {"claude-haiku-5-5": 100_000}

DEFAULT_FACTOR = Fraction(5, 4)


class PriceUnknown(Exception):
    """No price has been entered for this model, or for a prompt this long."""


class LedgerRefused(Exception):
    """The ledger would not reserve: the run is past its cap."""

    def __init__(self, reason: str, *, spent: int, cap: int, request: int, micros: int) -> None:
        super().__init__(f"{reason}: spent {spent} of {cap} micro-dollars, asked for {micros}")
        self.reason = reason
        self.spent = spent
        self.cap = cap
        self.request = request
        self.micros = micros


class BridgeError(Exception):
    """The eval bridge answered something the protocol does not allow, or stopped answering."""


def cost_micros(model: str, input_tokens: int, output_tokens: int) -> int:
    """What a call costs, rounded up to a whole micro-dollar."""
    if model not in PRICES:
        raise PriceUnknown(f"no price has been entered for the model '{model}'")
    limit = PROMPT_LIMITS.get(model)
    if limit is not None and input_tokens > limit:
        raise PriceUnknown(f"no price has been entered for '{model}' with more than {limit} prompt tokens")
    price_in, price_out = PRICES[model]
    numerator = int(input_tokens) * price_in + int(output_tokens) * price_out
    return -(-numerator // 1_000_000)


def estimate_input_tokens(characters: int, factor: Fraction = DEFAULT_FACTOR) -> int:
    """One token per three characters, times the factor, rounded up."""
    value = Fraction(int(characters), 3) * factor
    return -(-value.numerator // value.denominator)


def reservation_micros(model: str, input_characters: int, max_output_tokens: int, factor: Fraction = DEFAULT_FACTOR) -> int:
    """The worst case of a call: the estimated input plus the output limit, at the model's price."""
    return cost_micros(model, estimate_input_tokens(input_characters, factor), max_output_tokens)


@dataclass
class Reservation:
    request: int
    micros: int
    model: str
    what: str


@dataclass
class _Account:
    cap: int
    spent: int = 0
    outstanding: dict[int, Reservation] = field(default_factory=dict)
    refused: bool = False
    estimator_faults: list[dict[str, int]] = field(default_factory=list)
    factor: Fraction = DEFAULT_FACTOR
    calls: int = 0

    @property
    def held(self) -> int:
        return sum(reservation.micros for reservation in self.outstanding.values())

    def remaining(self) -> int:
        return max(0, self.cap - self.spent - self.held)


EventHook = Callable[..., None]


class LocalLedger:
    """An in-process ledger with the same interface as the bridge's."""

    def __init__(self, cap_micros: int = CAP_MICROS, *, prespent_micros: int = 0, on_event: EventHook | None = None) -> None:
        self._account = _Account(cap=int(cap_micros), spent=int(prespent_micros))
        self._next = 1
        self._on_event = on_event

    # -- what both ledgers offer --

    @property
    def cap(self) -> int:
        return self._account.cap

    @property
    def spent(self) -> int:
        return self._account.spent

    @property
    def refused(self) -> bool:
        return self._account.refused

    @property
    def factor(self) -> Fraction:
        return self._account.factor

    @property
    def estimator_faults(self) -> list[dict[str, int]]:
        return list(self._account.estimator_faults)

    def remaining(self) -> int:
        return self._account.remaining()

    def reserve(self, micros: int, model: str, what: str) -> Reservation:
        request = self._next
        self._next += 1
        account = self._account
        micros = int(micros)
        if account.refused or account.spent + account.held + micros > account.cap:
            account.refused = True
            self._emit("refused", request=request, micros=micros, model=model, what=what,
                       spent=account.spent, cap=account.cap, reason="budget_exceeded")
            raise LedgerRefused("budget_exceeded", spent=account.spent, cap=account.cap, request=request, micros=micros)
        reservation = Reservation(request, micros, model, what)
        account.outstanding[request] = reservation
        self._emit("reserve", request=request, micros=micros, model=model, what=what)
        return reservation

    def settle(self, reservation: Reservation, actual_micros: int) -> int:
        account = self._account
        if account.outstanding.pop(reservation.request, None) is None:
            raise ValueError(f"request {reservation.request} is not reserved")
        actual = int(actual_micros)
        account.spent += actual
        account.calls += 1
        if actual > reservation.micros:
            fault = {"request": reservation.request, "reserved": reservation.micros, "actual": actual}
            account.estimator_faults.append(fault)
            account.factor = account.factor * DEFAULT_FACTOR
            self._emit("estimator_fault", **fault)
        self._emit("settle", request=reservation.request, micros=actual, spent=account.spent)
        return account.spent

    def done(self, summary: dict[str, Any]) -> dict[str, Any]:
        return self.summary() | {"summary": summary}

    def summary(self) -> dict[str, Any]:
        account = self._account
        return {
            "cap_micros": account.cap,
            "spent_micros": account.spent,
            "calls": account.calls,
            "refused": account.refused,
            "estimator_faults": list(account.estimator_faults),
        }

    def _emit(self, op: str, **attrs: Any) -> None:
        if self._on_event is not None:
            self._on_event(op, **attrs)


class BridgeLedger:
    """The budget ledger kept by `geeg-eval`, reached over standard input and output."""

    def __init__(self, reader: IO[str], writer: IO[str], *, cap_micros: int = CAP_MICROS, on_event: EventHook | None = None) -> None:
        self._reader = reader
        self._writer = writer
        self._next = 1
        self._account = _Account(cap=int(cap_micros))
        self._on_event = on_event

    @property
    def cap(self) -> int:
        return self._account.cap

    @property
    def spent(self) -> int:
        return self._account.spent

    @property
    def refused(self) -> bool:
        return self._account.refused

    @property
    def factor(self) -> Fraction:
        return self._account.factor

    @property
    def estimator_faults(self) -> list[dict[str, int]]:
        return list(self._account.estimator_faults)

    def remaining(self) -> int:
        return self._account.remaining()

    def reserve(self, micros: int, model: str, what: str) -> Reservation:
        account = self._account
        request = self._next
        self._next += 1
        micros = int(micros)
        if account.refused:
            # The bridge has refused once: the run has stopped, and nothing more is asked.
            raise LedgerRefused("budget_exceeded", spent=account.spent, cap=account.cap, request=request, micros=micros)
        self._send({"op": "reserve", "request": request, "micros": micros, "model": model, "what": what})
        answer = self._receive("reserved", request)
        ok = answer.get("ok")
        if ok is True:
            reservation = Reservation(request, micros, model, what)
            account.outstanding[request] = reservation
            self._emit("reserve", request=request, micros=micros, model=model, what=what)
            return reservation
        if ok is not False:
            raise BridgeError("the bridge's answer to a reservation has no ok of true or false")
        account.refused = True
        spent = answer.get("spent")
        cap = answer.get("cap")
        if isinstance(spent, int) and not isinstance(spent, bool):
            account.spent = spent
        if isinstance(cap, int) and not isinstance(cap, bool):
            account.cap = cap
        reason = str(answer.get("reason") or "budget_exceeded")
        self._emit("refused", request=request, micros=micros, model=model, what=what,
                   spent=account.spent, cap=account.cap, reason=reason)
        raise LedgerRefused(reason, spent=account.spent, cap=account.cap, request=request, micros=micros)

    def settle(self, reservation: Reservation, actual_micros: int) -> int:
        account = self._account
        if account.outstanding.pop(reservation.request, None) is None:
            raise ValueError(f"request {reservation.request} is not reserved")
        actual = int(actual_micros)
        self._send({"op": "settle", "request": reservation.request, "micros": actual})
        answer = self._receive("settled", reservation.request)
        spent = answer.get("spent")
        if not isinstance(spent, int) or isinstance(spent, bool):
            raise BridgeError("the bridge's settlement has no whole spent amount")
        account.spent = spent
        account.calls += 1
        if actual > reservation.micros:
            # The bridge records its own estimator fault; the sidecar raises its factor.
            fault = {"request": reservation.request, "reserved": reservation.micros, "actual": actual}
            account.estimator_faults.append(fault)
            account.factor = account.factor * DEFAULT_FACTOR
            self._emit("estimator_fault", **fault)
        self._emit("settle", request=reservation.request, micros=actual, spent=account.spent)
        return account.spent

    def done(self, summary: dict[str, Any]) -> dict[str, Any]:
        self._send({"op": "done", "summary": summary})
        return self.summary() | {"summary": summary}

    def summary(self) -> dict[str, Any]:
        account = self._account
        return {
            "cap_micros": account.cap,
            "spent_micros": account.spent,
            "calls": account.calls,
            "refused": account.refused,
            "estimator_faults": list(account.estimator_faults),
        }

    def _send(self, message: dict[str, Any]) -> None:
        try:
            self._writer.write(json.dumps(message, sort_keys=True, separators=(",", ":")) + "\n")
            self._writer.flush()
        except (OSError, ValueError) as error:
            raise BridgeError(f"the bridge's input is closed: {error.__class__.__name__}") from None

    def _receive(self, op: str, request: int) -> dict[str, Any]:
        try:
            line = self._reader.readline()
        except (OSError, ValueError) as error:
            raise BridgeError(f"the bridge's output could not be read: {error.__class__.__name__}") from None
        if not line:
            raise BridgeError("the bridge stopped answering")
        try:
            answer = json.loads(line)
        except json.JSONDecodeError:
            raise BridgeError("the bridge answered a line that is not JSON") from None
        if not isinstance(answer, dict) or answer.get("op") != op or answer.get("request") != request:
            raise BridgeError(f"the bridge did not answer '{op}' for request {request}")
        return answer

    def _emit(self, op: str, **attrs: Any) -> None:
        if self._on_event is not None:
            self._on_event(op, **attrs)
