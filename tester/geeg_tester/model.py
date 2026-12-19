"""The tester's one door to a model.

This is THE ONLY module of the tester that may import the Anthropic SDK, and it imports it only
inside `ModelWrapper._real_call`, the function that makes a real call. A deterministic run, and
every test, injects a client instead, so the SDK is never imported there. A test scans every
module's source to keep it that way.

The wrapper:

- cannot call without a reservation from the ledger, and settles after every call, with the real
  usage (an error the provider answered with a status code costs nothing; a call whose outcome is
  unknown is settled at its full reservation);
- stops for good after the ledger refuses: no model call follows a refusal;
- refuses any base URL whose host is not `api.anthropic.com` (https, port 443, no user info), and
  refuses to start when `ANTHROPIC_BASE_URL` names another host;
- takes the key from `ANTHROPIC_API_KEY`, or from a first line `{"op":"key","value":...}` that the
  eval bridge writes to the sidecar's standard input. The key is held in a `Secret` whose text is
  `[redacted]`; it is never logged, printed, traced or put in an error message;
- has a model and an effort per role (ADR 0009, from the configuration's `models`), and never
  falls back to another model: a model that fails fails the call, with an error that names the
  role, the model and the provider's reason;
- keeps the optimizer inside its own limit of 20,000 input and 4,000 output tokens per pass.

The SDK's `fallbacks` parameter is deliberately not sent: automatic fallback is ruled out.
"""

from __future__ import annotations

import importlib.util
import json
import os
import urllib.parse
from dataclasses import dataclass
from typing import IO, Any, Callable, Mapping

from .ledger import LedgerRefused, PriceUnknown, cost_micros, estimate_input_tokens, reservation_micros
from .trace import redact_text

ALLOWED_HOST = "api.anthropic.com"
DEFAULT_BASE_URL = "https://api.anthropic.com"


@dataclass(frozen=True)
class Role:
    name: str
    model: str
    effort: str
    max_output_tokens: int
    pass_input_limit: int | None = None
    pass_output_limit: int | None = None


ROLES: dict[str, Role] = {
    "scenario_author": Role("scenario_author", "claude-sonnet-5-5", "medium", 4_000),
    "simulation": Role("simulation", "claude-haiku-5-5", "low", 2_048),
    "judge_tier3": Role("judge_tier3", "claude-haiku-5-5", "low", 600),
    "judge_tier4": Role("judge_tier4", "claude-sonnet-5-5", "medium", 1_500),
    "judge_tier5": Role("judge_tier5", "claude-sonnet-5-5", "medium", 1_500),
    "optimizer": Role("optimizer", "claude-fable-5-2", "high", 4_000, pass_input_limit=20_000, pass_output_limit=4_000),
}


class ModelError(Exception):
    """A model call did not happen, or failed. The message never holds the key."""


class HostRefused(ModelError):
    pass


class NoKey(ModelError):
    pass


class BudgetExceeded(ModelError):
    """The ledger refused the reservation. The wrapper has stopped."""

    def __init__(self, refusal: LedgerRefused) -> None:
        super().__init__(f"budget_exceeded: the ledger refused {refusal.micros} micro-dollars "
                         f"(spent {refusal.spent} of {refusal.cap})")
        self.refusal = refusal


class BudgetStopped(ModelError):
    """A call asked for after the ledger refused. Nothing was reserved and nothing was called."""


class PassLimitExceeded(ModelError):
    """The optimizer's own limit per pass would be passed."""


class ModelCallFailed(ModelError):
    """The configured model failed. Nothing was substituted and nothing was retried elsewhere."""

    def __init__(self, role: str, model: str, reason: str, *, status: int | None = None, billed: bool | None = False, kind: str = "provider_error") -> None:
        reason = redact_text(reason)
        super().__init__(f"The {role} model {model} failed: {reason}. Nothing was substituted.")
        self.role = role
        self.model = model
        self.reason = reason
        self.status = status
        self.billed = billed  # False: nothing billed; None: unknown
        self.kind = kind  # provider_error, rate_limit, refusal, connection


class Secret:
    """A key. Its text is `[redacted]`; only `reveal()` gives the value."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "Secret([redacted])"

    __str__ = __repr__

    def __reduce__(self) -> Any:
        raise TypeError("a secret is not pickled")


def key_from_environment(env: Mapping[str, str] | None = None) -> Secret | None:
    value = (env if env is not None else os.environ).get("ANTHROPIC_API_KEY", "")
    return Secret(value) if value.strip() else None


def key_from_bridge(reader: IO[str]) -> Secret:
    """Reads the bridge's first line, `{"op":"key","value":...}`. Raises NoKey otherwise; the
    error never repeats the line."""
    line = reader.readline()
    if not line:
        raise NoKey("the eval bridge sent no key line")
    try:
        message = json.loads(line)
    except json.JSONDecodeError:
        raise NoKey("the eval bridge's first line is not JSON") from None
    if not isinstance(message, dict) or message.get("op") != "key":
        raise NoKey("the eval bridge's first line is not a key line")
    value = message.get("value")
    if not isinstance(value, str) or not value.strip():
        raise NoKey("the eval bridge's key line has no key")
    return Secret(value)


def check_base_url(url: str) -> None:
    """Raises HostRefused unless the URL is https://api.anthropic.com (port 443, no user info)."""
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        raise HostRefused("the base URL could not be read") from None
    host = (parts.hostname or "").lower()
    if parts.scheme != "https":
        raise HostRefused(f"only https to {ALLOWED_HOST} is allowed, not the scheme '{parts.scheme}'")
    if parts.username is not None or parts.password is not None:
        raise HostRefused("a base URL with user info is refused")
    if host != ALLOWED_HOST:
        raise HostRefused(f"the host '{host}' is refused: the tester talks only to {ALLOWED_HOST}")
    if port not in (None, 443):
        raise HostRefused(f"the port {port} is refused: the tester talks only to {ALLOWED_HOST}:443")


@dataclass
class Answer:
    text: str
    role: str
    model: str
    input_tokens: int
    output_tokens: int
    micros: int
    stop_reason: str
    request: int


def _field(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(name, default)
    return getattr(value, name, default)


EventHook = Callable[[dict[str, Any]], None]


class ModelWrapper:
    """Every model call of the tester goes through `call`."""

    def __init__(
        self,
        ledger: Any,
        *,
        client: Any = None,
        key: Secret | None = None,
        base_url: str = DEFAULT_BASE_URL,
        models: Mapping[str, Mapping[str, str]] | None = None,
        on_event: EventHook | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        check_base_url(base_url)
        environment = env if env is not None else os.environ
        override = environment.get("ANTHROPIC_BASE_URL", "")
        if override.strip():
            check_base_url(override.strip())
        self._ledger = ledger
        self._client = client
        self._key = key
        self._base_url = base_url
        self._on_event = on_event
        self._stopped = False
        self._roles: dict[str, Role] = {}
        for name, role in ROLES.items():
            chosen = (models or {}).get(name, {})
            self._roles[name] = Role(
                name,
                str(chosen.get("model", role.model)),
                str(chosen.get("effort", role.effort)),
                role.max_output_tokens,
                role.pass_input_limit,
                role.pass_output_limit,
            )
        self._pass_input = 0
        self._pass_output = 0

    @property
    def stopped(self) -> bool:
        return self._stopped

    @property
    def simulated(self) -> bool:
        return self._client is not None

    def role(self, name: str) -> Role:
        if name not in self._roles:
            raise ModelError(f"'{name}' is not a role of the tester")
        return self._roles[name]

    def model_ids(self) -> dict[str, str]:
        return {name: role.model for name, role in sorted(self._roles.items())}

    def start_optimizer_pass(self) -> None:
        """A new optimizer pass: its own token limit starts again."""
        self._pass_input = 0
        self._pass_output = 0

    def call(self, role_name: str, *, system: str, prompt: str, max_tokens: int | None = None, what: str = "") -> Answer:
        role = self.role(role_name)
        if self._stopped:
            self._emit(role, "stopped", 0, 0, 0, 0, what)
            raise BudgetStopped("the ledger refused earlier: the run has stopped and no model is called")
        if self._client is None and self._key is None:
            raise NoKey("no key: set ANTHROPIC_API_KEY or start the run from the eval bridge")
        if self._client is None and importlib.util.find_spec("anthropic") is None:
            # Checked without importing it, before anything is reserved.
            raise ModelError("the Anthropic SDK for Python is not installed for this Python; a real call cannot be made")
        limit = role.max_output_tokens if max_tokens is None else min(int(max_tokens), role.max_output_tokens)
        characters = len(system) + len(prompt)
        factor = self._ledger.factor
        estimated_input = estimate_input_tokens(characters, factor)
        if role.pass_input_limit is not None and self._pass_input + estimated_input > role.pass_input_limit:
            raise PassLimitExceeded(
                f"the {role.name} pass would use more than {role.pass_input_limit} input tokens")
        if role.pass_output_limit is not None and self._pass_output + limit > role.pass_output_limit:
            raise PassLimitExceeded(
                f"the {role.name} pass would use more than {role.pass_output_limit} output tokens")
        try:
            micros = reservation_micros(role.model, characters, limit, factor)
        except PriceUnknown as error:
            raise ModelError(f"The {role.name} model {role.model} cannot be estimated: {error}") from None
        try:
            reservation = self._ledger.reserve(micros, role.model, what or role.name)
        except LedgerRefused as refusal:
            self._stopped = True
            self._emit(role, "budget_refused", 0, 0, 0, refusal.request, what)
            raise BudgetExceeded(refusal) from None
        params = {
            "model": role.model,
            "max_tokens": limit,
            "system": system,
            "messages": [{"role": "user", "content": prompt}],
            "output_config": {"effort": role.effort},
        }
        try:
            if self._client is not None:
                response = self._client.messages.create(**params)
            else:
                response = self._real_call(role, params)
        except ModelCallFailed as failure:
            spent = 0 if failure.billed is False else reservation.micros
            self._ledger.settle(reservation, spent)
            self._emit(role, failure.kind, 0, 0, spent, reservation.request, what)
            raise
        except Exception as error:  # an injected client failed in its own way
            self._ledger.settle(reservation, reservation.micros)
            self._emit(role, "provider_error", 0, 0, reservation.micros, reservation.request, what)
            raise ModelCallFailed(role.name, role.model, f"the call failed ({error.__class__.__name__})", billed=None) from None
        usage = _field(response, "usage", {}) or {}
        input_tokens = int(_field(usage, "input_tokens", 0) or 0)
        cache_write = int(_field(usage, "cache_creation_input_tokens", 0) or 0)
        cache_read = int(_field(usage, "cache_read_input_tokens", 0) or 0)
        output_tokens = int(_field(usage, "output_tokens", 0) or 0)
        try:
            actual = cost_micros(role.model, input_tokens + cache_write, output_tokens)
            actual += -(-cost_micros(role.model, cache_read, 0) // 10) if cache_read else 0
        except PriceUnknown:
            actual = reservation.micros
        self._ledger.settle(reservation, actual)
        self._pass_input += input_tokens + cache_write + cache_read
        self._pass_output += output_tokens
        stop_reason = str(_field(response, "stop_reason", "") or "")
        text = "".join(
            str(_field(block, "text", "") or "")
            for block in (_field(response, "content", []) or [])
            if _field(block, "type") == "text"
        )
        if stop_reason == "refusal":
            self._emit(role, "refusal", input_tokens, output_tokens, actual, reservation.request, what)
            raise ModelCallFailed(role.name, role.model, "the model refused the request (stop_reason refusal)", kind="refusal", billed=True)
        self._emit(role, "ok", input_tokens, output_tokens, actual, reservation.request, what)
        return Answer(text, role.name, role.model, input_tokens, output_tokens, actual, stop_reason, reservation.request)

    def _real_call(self, role: Role, params: dict[str, Any]) -> Any:
        """The one real call. The SDK is imported here and nowhere else in the tester."""
        if os.environ.get("ANTHROPIC_LOG", "").strip():
            raise ModelError("ANTHROPIC_LOG is set: the SDK could log request headers; unset it for a tester run")
        if self._key is None:
            raise NoKey("no key for a real call")
        import anthropic  # noqa: PLC0415 - lazily, so no other path ever loads the SDK

        # No proxy from the environment: the key goes to api.anthropic.com and nowhere else, as in
        # the app's own client (ADR 0016).
        client = anthropic.Anthropic(
            api_key=self._key.reveal(),
            base_url=self._base_url,
            max_retries=0,
            http_client=anthropic.DefaultHttpxClient(trust_env=False),
        )
        try:
            return client.messages.create(**params)
        except anthropic.RateLimitError:
            raise ModelCallFailed(role.name, role.model, "the provider rate-limited the call (429)", status=429, kind="rate_limit") from None
        except anthropic.APIStatusError as error:
            status = getattr(error, "status_code", None)
            raise ModelCallFailed(role.name, role.model, f"the provider answered with status {status}", status=status) from None
        except anthropic.APIConnectionError:
            raise ModelCallFailed(role.name, role.model, "the connection to the provider failed", billed=None, kind="connection") from None

    def _emit(self, role: Role, outcome: str, input_tokens: int, output_tokens: int, micros: int, request: int, what: str) -> None:
        if self._on_event is None:
            return
        self._on_event({
            "role": role.name,
            "model": role.model,
            "effort": role.effort,
            "simulated": self.simulated,
            # False when the wrapper refused before any call: a refused reservation, or a call
            # asked for after the run stopped.
            "called": outcome not in ("budget_refused", "stopped"),
            "outcome": outcome,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "micros": micros,
            "request": request,
            "what": what,
        })
