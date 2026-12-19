"""`py -3.12 -E -s -m geeg_tester run --kind deterministic|graded|optimize --scenarios PATH --out DIR
--simhost PATH [--seeds N] [--config PATH] [--only IDS]`, from `tester/`.

- It refuses to start unless `GEEG_EVAL=1` (ADR 0012).
- `deterministic` needs no key and no network, reads no key, and grades tiers 0 to 2.
- `graded` and `optimize` need the eval bridge and a key. The bridge (`geeg-eval`) starts the
  sidecar with `GEEG_EVAL_BRIDGE=1` and keeps the budget ledger over standard input and output;
  the key comes from `ANTHROPIC_API_KEY` or, when that is not set, from the bridge's first line
  `{"op":"key","value":...}`. Without them the run stops with a clear message.
- Standard output carries only protocol lines (reserve, settle, progress, done). Everything else
  goes to standard error.

Defaults: `--scenarios scenarios/v1.jsonl`, `--out out`, `--simhost` the workspace's
`target/debug/geeg-simhost(.exe)`, every seed of each scenario.

Exit codes: 0 the run finished (failed checks are findings, not errors); 2 refused to start or
bad arguments; 3 simhost is missing or failed; 4 the bridge or the ledger failed.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .ledger import BridgeError, BridgeLedger
from .model import ModelError, ModelWrapper, NoKey, key_from_bridge, key_from_environment
from .runner import KINDS, Options, Protocol, log, prepare, run_deterministic, run_graded, run_optimize
from .scenarios import ScenarioError
from .simhost import SimhostError, default_path


def parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="geeg_tester", description="Geeg Harness's built-in tester (Gate 6).")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run the scenarios")
    run.add_argument("--kind", choices=KINDS, required=True)
    run.add_argument("--scenarios", default="scenarios/v1.jsonl", help="the scenario file (default scenarios/v1.jsonl)")
    run.add_argument("--out", default="out", help="the run's output folder (default out)")
    run.add_argument("--simhost", default=str(default_path()), help="the geeg-simhost program")
    run.add_argument("--seeds", type=int, default=None, help="use the first N seeds of each scenario (default all)")
    run.add_argument("--config", default=None, help="a configuration file (default: the defaults of section 12)")
    run.add_argument("--only", default="", help="comma-separated scenario ids or id prefixes")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse(argv)
    if os.environ.get("GEEG_EVAL") != "1":
        log("The tester runs only with GEEG_EVAL=1 (ADR 0012). Nothing was run.")
        return 2
    options = Options(
        kind=args.kind,
        scenarios=Path(args.scenarios),
        out=Path(args.out),
        simhost=Path(args.simhost),
        seeds=args.seeds,
        config=Path(args.config) if args.config else None,
        only=[item.strip() for item in args.only.split(",") if item.strip()],
    )
    if args.seeds is not None and args.seeds < 1:
        log("--seeds must be 1 or more.")
        return 2
    if not options.simhost.is_file():
        log(f"geeg-simhost is not at {options.simhost}. Build it (cargo build -p geeg-simhost) or pass --simhost.")
        return 3
    try:
        prepare(options)  # checks the scenarios and the configuration before anything else
    except (ScenarioError, ValueError, OSError) as error:
        log(f"Cannot start: {error}")
        return 2
    if options.kind != "deterministic":
        if os.environ.get("GEEG_EVAL_BRIDGE") != "1":
            log(f"A {options.kind} run needs the eval bridge, which keeps the budget ledger: start it from geeg-eval or the "
                "tester dashboard (it sets GEEG_EVAL_BRIDGE=1). Nothing was run.")
            return 2
    try:
        sys.stdout.reconfigure(newline="\n")  # protocol lines end with a bare line feed, on Windows too
    except (AttributeError, ValueError):
        pass
    protocol = Protocol(sys.stdout)
    try:
        if options.kind == "deterministic":
            summary = run_deterministic(options, protocol)
        else:
            try:
                key = key_from_environment() or key_from_bridge(sys.stdin)
            except NoKey as error:
                log(f"A {options.kind} run needs a key: set ANTHROPIC_API_KEY or let the bridge send it ({error}). Nothing was run.")
                return 2
            ledger = BridgeLedger(sys.stdin, protocol)
            from .config import load_config  # noqa: PLC0415

            config = load_config(options.config)
            wrapper = ModelWrapper(ledger, key=key, models=config["models"])
            if options.kind == "graded":
                summary = run_graded(options, protocol, wrapper, ledger)
            else:
                summary = run_optimize(options, protocol, wrapper, ledger)
        passed = sum(row["passed"] for row in summary["scenarios"])
        total = sum(row["runs"] for row in summary["scenarios"])
        log(f"{options.kind} run {summary['run_id']}: {passed} of {total} scenario runs held every check. "
            f"Report: {options.out / 'report.md'}")
        return 0
    except SimhostError as error:
        log(f"simhost failed: {error}")
        return 3
    except (BridgeError, ModelError) as error:
        log(f"The run stopped: {error}")
        return 4
    finally:
        protocol.close()


if __name__ == "__main__":
    sys.exit(main())
