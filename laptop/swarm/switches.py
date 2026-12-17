"""The swarm-worker switch registry (docs/SWARM_WORKER_DESIGN.md section 7; COMMANDS.md "Swarm workers").

Every switch lives in the coordinator's hub_settings table, is changed only through POST /agent/settings with the
admin token, and reads its safe default (off, or web_mode "enforce") on a fresh database. Phone-side switches ride
in the job packet's "switches" field (only the ones that are on). Each later build step adds its own line here and
in COMMANDS.md in the same change.

    py switches.py                 the table (name, default, command)
    parse_command("worker.profile on") -> ("worker_profile", "on")

Not switches, because they are rules: the shared power gate (waves.SharedGate), MAX_BUSY 3, the held-out and
select guards (split/heldout.py), the privacy gate on the teacher's Claude path, the admin token on settings.
Standard library only.
"""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass

ON_OFF = ("on", "off")


@dataclass(frozen=True)
class Switch:
    name: str
    default: str
    command: str             # as written in COMMANDS.md
    what: str
    phone: bool = False      # rides in the packet's "switches" field
    values: tuple = ON_OFF
    on_cmds: tuple = ()      # extra bare commands that set "on" / "off" (web.on, web.off, ...)
    off_cmds: tuple = ()


REGISTRY: tuple[Switch, ...] = (
    Switch("worker_profile", "off", "worker.profile on, off",
           "no-persona system lines, contracts, vendor sampling, watchdog, time budget, no self-written memory",
           phone=True),
    Switch("worker_codepipe", "off", "worker.codepipe on, off",
           "second draw if time, ruff, own-test selection, repair rule, k arms", phone=True),
    Switch("worker_think", "off", "worker.think on, off", "the thinking arm (D7)", phone=True),
    Switch("worker_props", "off", "worker.props on, off", "hidden properties in grading; property names in prompts"),
    Switch("worker_sc_gate", "off", "worker.vote on, off", "gated vote for reasoning", phone=True),
    Switch("worker_xmodel_vote", "off", "worker.xvote on, off", "cross-model agreement at level 3+"),
    Switch("worker_unsure", "off", "worker.unsure on, off", "\"unsure\" result and its scoring", phone=True),
    Switch("worker_grammar", "off", "worker.grammar on, off", "json_schema for research and check", phone=True),
    Switch("worker_sandbox", "off", "worker.sandbox on, off",
           "job runner, job uid, limits (off: today's run_python, and no practice or autoloop code jobs)", phone=True),
    Switch("worker_netlock", "off", "worker.netlock on, off", "Termux and job uid firewall chain (cfg's yes first)"),
    Switch("worker_docs", "off", "worker.docs on, off", "offline docs tool", phone=True),
    Switch("worker_web", "off", "web.on, web.off, web.status, web.log <phone>", "webgate for practice and autoloop lanes",
           on_cmds=("web.on",), off_cmds=("web.off",)),
    Switch("web_real", "off", "web.real on, off", "webgate for real and split lanes, query built on the laptop"),
    Switch("web_mode", "enforce", "web.mode enforce, report",
           "report adds tuning notes; still refuses; hard rules never change", values=("enforce", "report")),
    Switch("web_searxng", "off", "web.searxng on, off", "SearXNG as a source"),
    Switch("worker_practice", "off", "worker.practice on, off", "idle phones may ask for practice sets"),
    Switch("teacher_diag", "off", "teacher.diag on, off",
           "clustered packets, teacher_verdict.v1, teacher_cases.v1 (TEACHER=claude, TEACHER_FALLBACK=none)"),
    Switch("lesson_votes", "off", "lessons.votes on, off", "lesson importance counts and retirement"),
    Switch("case_gen", "off", "cases.gen on, off", "teacher and case_writer may add train cases"),
    Switch("scorecard_ts", "off", "scorecard.ts on, off", "Thompson, pooled cells, utility"),
    Switch("skill_lib", "off", "skills.on, skills.off", "verified helper library",
           on_cmds=("skills.on",), off_cmds=("skills.off",)),
    Switch("gepa_tune", "off", "tune.gepa on, off", "prompt_tuner candidates"),
    Switch("worker_spec_ngram", "off", "worker.spec on, off", "llama-server n-gram speculation", phone=True),
    Switch("worker_stable_prefix", "off", "worker.prefix on, off",
           "notes and tips in the user turn, so the system prefix stays cached (cache_prompt)", phone=True),
    Switch("worker_code_stop", "off", "worker.codestop on, off", "code calls stop at the closing fence", phone=True),
    Switch("worker_code_bare", "off", "worker.codebare on, off",
           "a reply with no fence counts as code when it parses and has def, class or assert", phone=True),
    Switch("worker_parallel_draws", "off", "worker.pdraws on, off",
           "codepipe drafts 1 and 2 at once when the phone's server has 2 slots", phone=True),
    Switch("worker_shell_task", "off", "worker.shell on, off",
           "plain, non-root shell_task for cfg's own device tests; never chosen by the model", phone=True),
    Switch("train_log", "off", "trainlog.on, trainlog.off", "training-ready records",
           on_cmds=("trainlog.on",), off_cmds=("trainlog.off",)),
    Switch("practice", "off", "practice on, off", "the old 11-case practice lane (changed to off)"),
)
BY_NAME = {s.name: s for s in REGISTRY}


def defaults() -> dict[str, str]:
    return {s.name: s.default for s in REGISTRY}


def validate(name: str, value) -> str:
    s = BY_NAME.get(name)
    if s is None:
        raise ValueError(f"unknown switch {name}")
    v = str(value).strip().lower()
    if v in ("true", "1", "yes") and "on" in s.values:
        v = "on"
    if v in ("false", "0", "no") and "off" in s.values:
        v = "off"
    if v not in s.values:
        raise ValueError(f"bad {name}: one of {', '.join(s.values)}")
    return v


def _prefixes() -> dict[str, str]:
    """'worker.profile' -> 'worker_profile', from each command's first word."""
    out = {}
    for s in REGISTRY:
        first = s.command.split(",")[0].split()[0]
        if not first.endswith((".on", ".off")):
            out[first] = s.name
    return out


def parse_command(text: str) -> tuple[str, str]:
    """A COMMANDS.md command -> (switch, value). Raises ValueError for anything else."""
    t = " ".join(str(text or "").strip().lower().split())
    for s in REGISTRY:
        if t in s.on_cmds:
            return s.name, "on"
        if t in s.off_cmds:
            return s.name, "off"
    m = re.fullmatch(r"([a-z_.]+) (\S+)", t)
    if m and m.group(1) in _prefixes():
        name = _prefixes()[m.group(1)]
        return name, validate(name, m.group(2))
    raise ValueError(f"not a switch command: {text!r}")


def phone_switches(values: dict) -> dict[str, bool]:
    """The packet's "switches": only phone-side switches that are on."""
    return {s.name: True for s in REGISTRY if s.phone and values.get(s.name, s.default) == "on"}


def table() -> str:
    rows = ["| Switch | Default | Command | What it turns on |", "|---|---|---|---|"]
    rows += [f"| `{s.name}` | {s.default} | `{s.command}` | {s.what} |" for s in REGISTRY]
    return "\n".join(rows)


if __name__ == "__main__":
    print(table())
    sys.exit(0)
