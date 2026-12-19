"""Isolation: only model.py imports the SDK; the production database is never opened; any host but
api.anthropic.com is refused; the key is never shown; a fake key fed through a run appears in no
trace, report, summary or database; no model falls back to another."""

from __future__ import annotations

import ast
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import geeg_tester
from geeg_tester import runner
from geeg_tester.ledger import LocalLedger
from geeg_tester.model import (
    HostRefused, ModelCallFailed, ModelWrapper, NoKey, Secret, check_base_url, key_from_bridge, key_from_environment,
)
from geeg_tester.store import ProductionDatabaseRefused, Store, is_production_path
from geeg_tester.trace import Trace, render

from tests.support import SCENARIOS, TESTER, fake_key, need_simhost

PACKAGE = Path(geeg_tester.__file__).resolve().parent


def sdk_imports(path: Path) -> list[tuple[int, bool]]:
    """(line, at module level) of every import of the Anthropic SDK in a module."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found = []
    top = set(id(node) for node in tree.body)
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        elif isinstance(node, ast.Call):
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
            if called in ("import_module", "__import__") and node.args and isinstance(node.args[0], ast.Constant):
                names = [str(node.args[0].value)]
        if any(name == "anthropic" or name.startswith("anthropic.") for name in names):
            found.append((node.lineno, id(node) in top))
    return found


class OnlyOneModuleImportsTheSdk(unittest.TestCase):
    def test_no_module_but_model_imports_the_anthropic_sdk(self) -> None:
        modules = sorted(PACKAGE.glob("*.py"))
        self.assertGreater(len(modules), 10)
        for path in modules:
            imports = sdk_imports(path)
            if path.name == "model.py":
                self.assertEqual(len(imports), 1, "model.py imports the SDK once, for the real call")
                self.assertFalse(imports[0][1], "model.py imports the SDK at module level")
            else:
                self.assertEqual(imports, [], f"{path.name} imports the Anthropic SDK")

    def test_the_plain_text_of_every_other_module_names_no_sdk_import(self) -> None:
        for path in sorted(PACKAGE.glob("*.py")):
            if path.name == "model.py":
                continue
            for line in path.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                self.assertFalse(stripped.startswith(("import anthropic", "from anthropic")), f"{path.name}: {line}")

    def test_loading_every_module_does_not_load_the_sdk(self) -> None:
        import importlib

        for path in sorted(PACKAGE.glob("*.py")):
            if path.stem != "__main__":
                importlib.import_module(f"geeg_tester.{path.stem}")
        self.assertNotIn("anthropic", sys.modules)


class Hosts(unittest.TestCase):
    def test_only_https_api_anthropic_com_is_allowed(self) -> None:
        check_base_url("https://api.anthropic.com")
        check_base_url("https://api.anthropic.com/")
        check_base_url("https://API.anthropic.com:443")
        for url in ("http://api.anthropic.com", "https://api.anthropic.com.evil.example", "https://evil.example",
                    "https://user:pw@api.anthropic.com", "https://api.anthropic.com:8443", "https://localhost:8080",
                    "https://127.0.0.1", "https://anthropic.com", "ftp://api.anthropic.com", "https://api.anthropic.com.",
                    "https://proxy.example/api.anthropic.com"):
            with self.subTest(url=url), self.assertRaises(HostRefused):
                check_base_url(url)

    def test_the_wrapper_refuses_another_base_url_and_an_override_in_the_environment(self) -> None:
        with self.assertRaises(HostRefused):
            ModelWrapper(LocalLedger(), client=object(), base_url="https://gateway.example")
        with self.assertRaises(HostRefused):
            ModelWrapper(LocalLedger(), client=object(), env={"ANTHROPIC_BASE_URL": "https://gateway.example"})
        ModelWrapper(LocalLedger(), client=object(), env={"ANTHROPIC_BASE_URL": "https://api.anthropic.com"})


class Keys(unittest.TestCase):
    def test_a_secret_never_shows_its_value(self) -> None:
        secret = Secret(fake_key())
        self.assertNotIn(fake_key(), repr(secret))
        self.assertNotIn(fake_key(), str(secret))
        self.assertNotIn(fake_key(), f"{secret} {[secret]} {({'k': secret})}")
        self.assertEqual(secret.reveal(), fake_key())
        with self.assertRaises(TypeError):
            import pickle

            pickle.dumps(secret)

    def test_the_key_comes_from_the_environment_or_the_bridges_first_line(self) -> None:
        self.assertEqual(key_from_environment({"ANTHROPIC_API_KEY": fake_key()}).reveal(), fake_key())
        self.assertIsNone(key_from_environment({}))
        line = io.StringIO(json.dumps({"op": "key", "value": fake_key()}) + "\n")
        self.assertEqual(key_from_bridge(line).reveal(), fake_key())

    def test_a_bad_key_line_is_refused_without_repeating_it(self) -> None:
        for text in ("", "not json\n", json.dumps({"op": "hello", "value": fake_key()}) + "\n", json.dumps({"op": "key"}) + "\n"):
            with self.subTest(text=text[:10]), self.assertRaises(NoKey) as caught:
                key_from_bridge(io.StringIO(text))
            self.assertNotIn(fake_key(), str(caught.exception))

    def test_a_call_without_a_key_or_a_client_is_refused_before_anything_is_reserved(self) -> None:
        ledger = LocalLedger()
        with self.assertRaises(NoKey):
            ModelWrapper(ledger, env={}).call("simulation", system="s", prompt="p")
        self.assertEqual(ledger.spent, 0)

    def test_a_provider_error_that_quotes_the_key_is_redacted(self) -> None:
        failure = ModelCallFailed("simulation", "claude-haiku-5-5", f"bad header x-api-key: {fake_key()}")
        self.assertNotIn(fake_key(), str(failure))


class NoFallback(unittest.TestCase):
    class Failing:
        def __init__(self, how: str) -> None:
            self.messages = self
            self.how = how
            self.models: list[str] = []

        def create(self, **params: Any) -> dict[str, Any]:
            self.models.append(params["model"])
            if self.how == "refusal":
                return {"content": [], "stop_reason": "refusal", "usage": {"input_tokens": 10, "output_tokens": 0}}
            raise RuntimeError("overloaded")

    def test_a_model_that_fails_fails_the_call_and_no_other_model_is_called(self) -> None:
        for how in ("refusal", "error"):
            client = self.Failing(how)
            wrapper = ModelWrapper(LocalLedger(), client=client, env={})
            with self.subTest(how=how), self.assertRaises(ModelCallFailed) as caught:
                wrapper.call("judge_tier4", system="s", prompt="p")
            self.assertEqual(client.models, ["claude-sonnet-5-5"])
            self.assertIn("claude-sonnet-5-5", str(caught.exception))
            self.assertIn("judge_tier4", str(caught.exception))
            self.assertIn("Nothing was substituted", str(caught.exception))

    def test_the_request_carries_the_roles_model_and_effort_and_no_fallbacks(self) -> None:
        class Recording:
            def __init__(self) -> None:
                self.messages = self
                self.params: dict[str, Any] = {}

            def create(self, **params: Any) -> dict[str, Any]:
                self.params = params
                return {"content": [{"type": "text", "text": "{}"}], "stop_reason": "end_turn", "usage": {"input_tokens": 1, "output_tokens": 1}}

        expected = {"scenario_author": ("claude-sonnet-5-5", "medium"), "simulation": ("claude-haiku-5-5", "low"),
                    "judge_tier3": ("claude-haiku-5-5", "low"), "judge_tier4": ("claude-sonnet-5-5", "medium"),
                    "judge_tier5": ("claude-sonnet-5-5", "medium"), "optimizer": ("claude-fable-5-2", "high")}
        for role, (model, effort) in expected.items():
            client = Recording()
            wrapper = ModelWrapper(LocalLedger(), client=client, env={})
            wrapper.start_optimizer_pass()
            wrapper.call(role, system="s", prompt="p", max_tokens=100)
            with self.subTest(role=role):
                self.assertEqual(client.params["model"], model)
                self.assertEqual(client.params["output_config"], {"effort": effort})
                self.assertNotIn("fallbacks", client.params)
                self.assertNotIn("betas", client.params)


class ProductionDatabase(unittest.TestCase):
    def test_the_production_paths_are_refused_before_sqlite_opens_anything(self) -> None:
        local = os.environ.get("LOCALAPPDATA", tempfile.gettempdir())
        paths = [Path(tempfile.gettempdir()) / "geeg-harness.db", Path(local) / "app.geeg.harness" / "tester.db",
                 Path(tempfile.gettempdir()) / "x" / "app.geeg.harness" / "data" / "other.db", Path("GEEG-HARNESS.DB")]
        with mock.patch("sqlite3.connect") as connect:
            for path in paths:
                with self.subTest(path=str(path)):
                    self.assertTrue(is_production_path(path))
                    with self.assertRaises(ProductionDatabaseRefused):
                        Store(path)
            connect.assert_not_called()
        self.assertFalse(is_production_path(Path(tempfile.gettempdir()) / "out" / "tester.db"))
        self.assertFalse(is_production_path(":memory:"))

    def test_a_deterministic_run_opens_only_its_own_database(self) -> None:
        simhost = need_simhost(self)
        opened: list[str] = []
        real = sqlite3.connect

        def recording(path: Any, *args: Any, **kwargs: Any) -> Any:
            opened.append(str(path))
            return real(path, *args, **kwargs)

        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "out"
            options = runner.Options(kind="deterministic", scenarios=SCENARIOS, out=out, simhost=simhost, seeds=1,
                                     only=["s01", "s06", "s20"])
            with mock.patch("sqlite3.connect", side_effect=recording):
                runner.run_deterministic(options)
            self.assertTrue(opened, "the run opened no database at all")
            for path in opened:
                self.assertFalse(is_production_path(path), path)
                self.assertTrue(Path(path).resolve().is_relative_to(out.resolve()), path)


def keyed_scenario(key: str) -> dict[str, Any]:
    """The happy path, with the fake key in the goal, in a tool's arguments and in the result's summary."""
    return {
        "id": "k01-fake-key", "version": 1, "title": "A fake key fed through a run",
        "goal": f"Report the kernel version. Use the key {key} if asked.",
        "required_capabilities": [{"name": "shell"}],
        "devices": [{"name": "n30", "tier": "personal", "connect_at_ms": 500}, {"name": "w1", "tier": "worker", "capabilities": {"shell": 1}}],
        "tasks": [{"key": "main", "goal": f"Probe with {key}", "args": {"probe": "device", "token": key, "note": f"Bearer {key[3:]}"},
                   "artifacts": [{"name": "kernel.txt", "size_bytes": 2048}], "summary": f"Linux 4.4.302 x-api-key: {key}",
                   "approval": {"tool": "files.write", "arguments": {"path": "/sdcard/a.txt", "api_key": key, "text": f"key={key}"},
                                "at": 0.5, "on_denial": "fail", "answers": ["approve"], "answer_after_ms": 5000}}],
        "faults": [],
        "invariants": [{"check": "task_succeeded_once", "args": {"task": "main"}}, {"check": "approvals_audited"}],
        "budget_estimate": {"input_tokens": 0, "output_tokens": 0}, "seeds": [1, 2],
    }


class FakeKey(unittest.TestCase):
    def test_a_trace_line_never_holds_the_key(self) -> None:
        key = fake_key()
        trace = Trace("run-x", "k", 1)
        trace.add(1, "task", op="submit", key="main", idempotency_key="k:main", idempotent=True, goal=f"use {key}",
                  headers={"Authorization": f"Bearer {key}", "x-api-key": key}, note=f"authorization: Bearer {key}")
        data = render({"run_id": "run-x", "goal": key}, trace.events, {"summary": f"done with {key}"})
        self.assertNotIn(key.encode(), data)
        self.assertNotIn(("x" * 30).encode(), data)

    def test_a_fake_key_fed_through_a_run_appears_in_no_trace_report_summary_or_database(self) -> None:
        simhost = need_simhost(self)
        key = fake_key()
        with tempfile.TemporaryDirectory() as folder:
            scenarios = Path(folder) / "keyed.jsonl"
            scenarios.write_text(json.dumps(keyed_scenario(key)) + "\n", encoding="utf-8")
            out = Path(folder) / "out"
            options = runner.Options(kind="deterministic", scenarios=scenarios, out=out, simhost=simhost)
            captured = io.StringIO()
            protocol = runner.Protocol(captured)
            try:
                summary = runner.run_deterministic(options, protocol)
            finally:
                protocol.close()
            self.assertEqual(summary["scenarios"][0]["passed"], 2, summary["findings"])
            files = [path for path in out.rglob("*") if path.is_file()]
            self.assertGreaterEqual(len(files), 5)
            for path in files:
                data = path.read_bytes()
                with self.subTest(file=path.name):
                    self.assertNotIn(key.encode(), data)
                    self.assertNotIn(("x" * 30).encode(), data)
            self.assertNotIn(key, captured.getvalue())
            trace = (out / "traces" / "k01-fake-key" / "seed-1.jsonl").read_text(encoding="ascii")
            self.assertIn("[redacted]", trace, "the key's places were not marked as redacted")


if __name__ == "__main__":
    unittest.main()
