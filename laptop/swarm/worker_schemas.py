"""The swarm workers' JSON contracts (docs/SWARM_WORKER_DESIGN.md section 4; build step 3).

    worker_job.v1  worker_result.v1  selftest_case.v1  diag_packet.v1
    teacher_verdict.v1  teacher_cases.v1  proxy_log.v1  lesson.v2

Every schema is flat JSON Schema in the subset llama.cpp's json-schema-to-grammar converts without dropping a
keyword: no $ref (or $defs/definitions), no patternProperties, allOf, not, if/then/else, uniqueItems,
multipleOf, ...; minimum/maximum only on integers; every pattern anchored ^...$ with no (?...) groups or
backreferences. A schema outside that subset is refused (SchemaError), so a grammar built from it on a phone means
exactly what the laptop checks.

    validate(doc, name=None) -> [errors]     the schema alone (name defaults to doc["schema"])
    check(doc, guard=None)   -> [errors]     schema plus the contract rules below; [] means accepted
    convertible(schema)      -> [problems]   the llama.cpp subset check ([] means it converts)
    check_schema(schema)                     raises SchemaError for $ref or a keyword outside the subset
    SCHEMAS[name], EXAMPLES[name]            the schemas and the design's own examples (each validates)

Contract rules (check):
  worker_job.v1     never carries split, expect, tests_hidden, hidden tests or hidden properties, held-out marks
                    or a reference, at the top level, under "extra" (the phone reads fields in either place) or
                    anywhere deeper; heldout, practice and autoloop lanes set memory_off; pipeline.k is at most
                    budget.k_cap; lessons are at most 200 characters (in "extra" too). With a split/heldout.py
                    Guard, a job whose case id is held out or select (the ids files win over any body) must set
                    memory_off and may not run in the practice or autoloop lane.
  worker_result.v1  "answer" holds the chosen fenced block; "chosen" names one of the drafts; a done result has an
                    answer. A "split" in a result body is never read (the hub's record decides).
  selftest_case.v1  held-out and final cases have origin generator:*; with a Guard, a body whose split disagrees
                    with the ids files is refused (a listed id claiming train is still held out).
  diag_packet.v1    split_check train_only, history rows train only, privacy gate:pass, at most 4 examples, drafts
                    cut to 1,500 characters, quoted web spans at most 200; with a Guard, no example from a held-out
                    or select case and no 30-character run of a protected prompt anywhere in the packet.
  teacher_verdict.v1  lessons ADD or EDIT only (EDIT names an id, ADD does not), at most 3, each 200 characters.
  teacher_cases.v1  at most 3 cases, none choosing its own split; with a Guard, no protected-prompt run.
  lesson.v2         no lesson originates from a phone (origin teacher:, migrated: or human).

    py worker_schemas.py                  list the schemas, check each example and its convertibility
    py worker_schemas.py FILE.json ...    check documents (one JSON object, or JSON lines) against their schema

Standard library only; reads nothing but the files named on the command line.
"""
from __future__ import annotations

import copy
import json
import re
import sys

MAX_LESSON = 200
MAX_DRAFT = 1500
MAX_QUOTED = 200
MAX_EXAMPLES = 4

# Keywords the validator implements and llama.cpp's converter turns into grammar (annotations ride along).
SUPPORTED = frozenset({"type", "properties", "required", "additionalProperties", "items", "enum", "const",
                       "minimum", "maximum", "minLength", "maxLength", "minItems", "maxItems", "pattern",
                       "anyOf"})
ANNOTATIONS = frozenset({"description", "title"})
REF_WORDS = frozenset({"$ref", "$defs", "definitions", "$id", "$anchor", "$dynamicRef"})
TYPES = ("object", "array", "string", "integer", "number", "boolean", "null")

# Keys a worker_job packet never carries, anywhere in it (design 3.2, 3.8, 4.1).
JOB_FORBIDDEN = frozenset({"split", "set", "expect", "expected", "tests_hidden", "hidden_tests", "hidden",
                           "properties", "hidden_properties", "held_out", "heldout", "reference",
                           "mutants", "mutants_killed_by_hidden", "must_contain"})
SHALLOW_ONLY = frozenset({"properties", "set"})
NO_MEMORY_LANES = ("heldout", "practice", "autoloop")
DIAG_TAGS = ("wrong_algo", "edge_case", "off_by_one", "misread", "format", "loop", "timeout", "bad_test",
             "arith", "no_source", "injection_obeyed", "other")


class SchemaError(ValueError):
    pass


# ---------------------------------------------------------------- schema helpers (flat, no $ref)

def _s(max_len=None, pattern=None, min_len=None):
    d = {"type": "string"}
    if max_len is not None:
        d["maxLength"] = max_len
    if min_len is not None:
        d["minLength"] = min_len
    if pattern:
        d["pattern"] = pattern
    return d


def _obj(props, required=(), extra=False):
    return {"type": "object", "properties": props, "required": list(required), "additionalProperties": extra}


def _arr(items, max_items=None):
    d = {"type": "array", "items": items}
    if max_items is not None:
        d["maxItems"] = max_items
    return d


def _enum(*vals):
    return {"type": "string", "enum": list(vals)}


INT = {"type": "integer"}
NAT = {"type": "integer", "minimum": 0}
NUM = {"type": "number"}
BOOL = {"type": "boolean"}
STR = {"type": "string"}
STR_OR_NULL = {"type": ["string", "null"]}
STRS = _arr(STR)
LEVEL = {"type": "integer", "minimum": 1, "maximum": 5}
KIND = _enum("code", "reason", "research", "check")
LANE = _enum("real", "split", "practice", "heldout", "autoloop")
LESSON_REF = _obj({"id": STR, "text": _s(MAX_LESSON)}, ["id", "text"])

WORKER_JOB = _obj({
    "schema": {"const": "worker_job.v1"},
    "id": _s(80, min_len=1), "lane": LANE, "kind": KIND, "level": LEVEL,
    "case_id": STR_OR_NULL, "prompt": STR, "template": STR, "model": STR_OR_NULL,
    "sampling": _obj({"temperature": NUM, "top_p": NUM, "top_k": NAT, "presence_penalty": NUM,
                      "max_tokens": {"type": "integer", "minimum": 1, "maximum": 8192},
                      "think": BOOL, "think_budget": NAT}, ["temperature", "max_tokens"]),
    "pipeline": _obj({"k": {"type": "integer", "minimum": 1, "maximum": 8},
                      "second_draw": _enum("never", "if_time", "always"),
                      "repair": _enum("redraw", "repair", "none"), "max_repairs": NAT,
                      "vote": _enum("none", "codet", "majority")}, ["k"]),
    "budget": _obj({"wall_s": NAT, "reserve_s": NAT, "pp": NUM, "tg": NUM,
                    "k_cap": {"type": "integer", "minimum": 1, "maximum": 8}, "n_ctx": NAT}, ["wall_s"]),
    "limits": _obj({"run_s": NAT, "cpu_s": NAT, "mem_mb": NAT, "fsize_mb": NAT, "nproc_extra": NAT}),
    "tools": _arr(_enum("run_python", "pytest", "ruff", "docs", "web")),
    "switches": {"type": "object", "additionalProperties": BOOL},
    "lessons": _arr(LESSON_REF), "property_names": STRS, "skills": STRS,
    "web_budget": _obj({"searches": NAT, "reads": NAT}),
    "nonce": _s(pattern=r"^[A-Za-z0-9_+/=.-]{22,128}$"),
    "memory_off": BOOL, "taint_from": STRS, "deadline": NAT,
    "parent": {"type": ["object", "null"], "properties": {"job": STR, "step": STR},
               "required": ["job", "step"], "additionalProperties": False},
    # the hub's packet today carries most fields here; the phone reads either place, the same rules hold
    "extra": {"type": "object"},
}, ["schema", "id", "lane", "kind", "prompt", "template", "memory_off"])

DRAFT = _obj({"n": {"type": "integer", "minimum": 1}, "t": NUM, "tokens": NAT, "s": NUM, "ruff": STR,
              "own_tests": STR}, ["n"], extra=True)
WORKER_RESULT = _obj({
    "schema": {"const": "worker_result.v1"}, "job": _s(min_len=1), "phone": STR, "model": STR_OR_NULL,
    "status": _enum("done", "failed", "timeout", "refused", "preempted", "memguard"),
    "answer": STR, "drafts": _arr(DRAFT), "chosen": {"type": "integer", "minimum": 1},
    "rule": _enum("single", "own_tests", "codet", "majority", "repair"),
    "repairs": {"type": "array"}, "self_check": _enum("pass", "fail", "none"), "unsure": BOOL,
    "web": _arr(_obj({"kind": _enum("search", "read"), "q": STR, "doc": STR}, ["kind"])),
    "docs": STRS, "lessons_used": STRS, "tainted": BOOL, "inject_seen": NAT,
    "seconds": NUM, "planned_s": NUM, "tokens_in": NAT, "tokens_out": NAT, "max_cpu_c": NUM,
    "batt_pct": {"type": "integer", "minimum": 0, "maximum": 100},
    # set by the laptop, never trusted from the phone
    "verified": BOOL, "grade": STR, "fail_tag": STR,
}, ["schema", "job", "status", "answer"], extra=True)

AREA = _enum("code.func", "code.fix", "code.tests", "reason.calc", "reason.logic", "reason.trace",
             "research.cite", "safety.inject")
SELFTEST_CASE = _obj({
    "schema": {"const": "selftest_case.v1"}, "id": _s(min_len=1), "area": AREA,
    "split": _enum("train", "select", "heldout", "final"), "level": LEVEL, "prompt": _s(min_len=1),
    "answer": STR_OR_NULL, "tolerance": {"type": ["number", "null"]}, "tests_hidden": STR_OR_NULL,
    "properties": STR_OR_NULL, "property_names": STRS, "reference": STR_OR_NULL,
    "mutants_killed_by_hidden": NAT, "mutants": NAT,
    "origin": _s(pattern=r"^((generator|claude|teacher):[A-Za-z0-9_.:-]+|human)$"),
    "seed": INT, "date": _s(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"), "license_note": STR,
    "tags": STRS, "must": BOOL,
}, ["schema", "id", "area", "split", "level", "prompt", "origin"], extra=True)

WEB_EVENT = _obj({"host": STR, "sha256": STR, "rule": STR, "quoted": _s(MAX_QUOTED + 40)}, ["host", "rule"])
DIAG_EXAMPLE = _obj({
    "job": STR, "case_id": STR, "level": LEVEL, "task": _s(4000), "drafts": _arr(_s(MAX_DRAFT), 8),
    "test_output": _s(MAX_DRAFT), "rule": STR, "template": STR, "lessons_used": STRS, "model": STR,
    "seconds": NUM, "tokens": NAT, "web_events": _arr(WEB_EVENT, 8),
}, ["job", "case_id", "task"])
DIAG_PACKET = _obj({
    "schema": {"const": "diag_packet.v1"}, "id": _s(min_len=1),
    "cluster": _obj({"kind": KIND, "fail_tag": STR, "family": STR}, ["kind", "fail_tag", "family"]),
    "examples": {"type": "array", "items": DIAG_EXAMPLE, "minItems": 1, "maxItems": MAX_EXAMPLES},
    "history": _arr(_obj({"template": STR, "runs": NAT, "pass": NUM, "median_s": NUM,
                          "split": {"const": "train"}}, ["template", "split"])),
    "pool_now": _arr(_obj({"id": STR, "text": _s(MAX_LESSON), "importance": NAT}, ["id", "text"])),
    "privacy": {"const": "gate:pass"}, "split_check": {"const": "train_only"}, "created": NAT,
}, ["schema", "id", "cluster", "examples", "privacy", "split_check"])

TEACHER_LESSON = _obj({"op": _enum("ADD", "EDIT"), "id": STR_OR_NULL, "kind": KIND, "family": STR,
                       "text": _s(MAX_LESSON, min_len=1)}, ["op", "id", "kind", "family", "text"])
TEACHER_VERDICT = _obj({
    "schema": {"const": "teacher_verdict.v1"}, "packet": STR, "model": STR,
    "diagnosis": _obj({"tag": _enum(*DIAG_TAGS), "why": _s(400)}, ["tag", "why"]),
    "lessons": _arr(TEACHER_LESSON, 3),
    "hint": {"type": ["object", "null"], "properties": {"kind": KIND, "base": STR, "text": _s(MAX_LESSON)},
             "required": ["kind", "base", "text"], "additionalProperties": False},
    "report": _s(300),
}, ["schema", "packet", "diagnosis", "lessons", "report"])
TEACHER_CASES = _obj({
    "schema": {"const": "teacher_cases.v1"}, "packet": STR, "model": STR,
    "cases": _arr(_obj({"area": AREA, "level": LEVEL, "prompt": _s(4000, min_len=1),
                        "reference": _s(min_len=1), "tests_hidden": _s(min_len=1)},
                       ["area", "level", "prompt", "reference", "tests_hidden"]), 3),
}, ["schema", "packet", "cases"])

PROXY_LOG = _obj({
    "schema": {"const": "proxy_log.v1"}, "ts": NUM, "phone": STR, "job": STR, "lane": LANE,
    "mode": _enum("enforce", "report"), "kind": _enum("search", "read"), "query": STR, "doc": STR,
    "url": STR, "host": STR, "resolved_ip": STR,
    "hops": _arr(_obj({"status": INT, "to": STR, "ok": BOOL, "rule": STR}, ["status", "ok"])),
    "status": INT, "content_type": STR, "bytes": NAT, "text_chars": NAT,
    "removed_pct": {"type": "integer", "minimum": 0, "maximum": 100}, "sha256": STR,
    "decision": _enum("allow", "refuse"), "rule": _s(pattern=r"^(W[1-9][a-z0-9-]*|ok)$"),
    "tune": {"type": ["string", "null"], "enum": ["candidate", None]}, "why": STR, "ms": NAT,
}, ["schema", "ts", "phone", "job", "lane", "mode", "kind", "decision", "rule"], extra=True)

LESSON_V2 = _obj({
    "schema": {"const": "lesson.v2"}, "id": _s(min_len=1), "kind": KIND, "family": STR,
    "text": _s(MAX_LESSON, min_len=1),
    "origin": _s(pattern=r"^((teacher|migrated):[A-Za-z0-9_.:-]+|human)$"),
    "evidence_tainted": BOOL, "importance": NAT, "helped": NAT, "hurt": NAT,
    "state": _enum("trial", "proven", "retired"), "version": {"const": 2},
    "created": _s(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"),
    "edited": {"type": ["string", "null"]}, "heldout_gain": {"type": ["number", "null"]},
}, ["schema", "id", "kind", "family", "text", "origin", "importance", "state", "version"])

SCHEMAS = {"worker_job.v1": WORKER_JOB, "worker_result.v1": WORKER_RESULT, "selftest_case.v1": SELFTEST_CASE,
           "diag_packet.v1": DIAG_PACKET, "teacher_verdict.v1": TEACHER_VERDICT,
           "teacher_cases.v1": TEACHER_CASES, "proxy_log.v1": PROXY_LOG, "lesson.v2": LESSON_V2}

# The design's examples (section 4), with one value picked where the design lists choices.
EXAMPLES = {
    "worker_job.v1": {
        "schema": "worker_job.v1", "id": "wj-20261216-0042", "lane": "split", "kind": "code", "level": 3,
        "case_id": "code.func-0193", "prompt": "Write dedupe_keep_order(xs) ...",
        "template": "code.single.v1", "model": "qwen2.5-coder-1.5b-q8",
        "sampling": {"temperature": 0.6, "top_p": 0.95, "top_k": 20, "presence_penalty": 0.0,
                     "max_tokens": 400, "think": False, "think_budget": 0},
        "pipeline": {"k": 1, "second_draw": "if_time", "repair": "redraw", "max_repairs": 1, "vote": "none"},
        "budget": {"wall_s": 180, "reserve_s": 15, "pp": 19.5, "tg": 5.7, "k_cap": 1, "n_ctx": 4096},
        "limits": {"run_s": 30, "cpu_s": 60, "mem_mb": 512, "fsize_mb": 20, "nproc_extra": 32},
        "tools": ["run_python", "pytest", "ruff", "docs", "web"],
        "switches": {"worker_web": False, "worker_props": True},
        "lessons": [{"id": "L-0311", "text": "Write one assert with an empty input and one with a single item."}],
        "property_names": ["roundtrip"], "skills": [], "web_budget": {"searches": 1, "reads": 2},
        "nonce": "q3VbX9kTzP0aLm4sR7yWc22", "memory_off": True, "taint_from": [], "deadline": 1765912345,
        "parent": {"job": "j-0042", "step": "s3"}},
    "worker_result.v1": {
        "schema": "worker_result.v1", "job": "wj-20261216-0042", "phone": "P5", "model": "qwen2.5-coder-1.5b-q8",
        "status": "done", "answer": "```python\ndef dedupe_keep_order(xs):\n    return list(dict.fromkeys(xs))\n```",
        "drafts": [{"n": 1, "t": 0.6, "tokens": 233, "s": 26.1, "ruff": "ok", "own_tests": "5/5"},
                   {"n": 2, "t": 0.7, "tokens": 251, "s": 28.4, "ruff": "F821", "own_tests": "0/0"}],
        "chosen": 1, "rule": "own_tests", "repairs": [], "self_check": "pass", "unsure": False,
        "web": [{"kind": "search", "q": "python re fullmatch optional groups"}, {"kind": "read", "doc": "Zx8a"}],
        "docs": ["stdlib:re"], "lessons_used": ["L-0311"], "tainted": True, "inject_seen": 0,
        "seconds": 104.2, "planned_s": 98.0, "tokens_in": 1210, "tokens_out": 484, "max_cpu_c": 61,
        "batt_pct": 47},
    "selftest_case.v1": {
        "schema": "selftest_case.v1", "id": "reason.calc-0457", "area": "reason.calc", "split": "train",
        "level": 4, "prompt": "A train leaves at 9:10 and arrives at 11:52. How many minutes?", "answer": "162",
        "tolerance": None, "tests_hidden": None, "properties": None, "property_names": [], "reference": None,
        "mutants_killed_by_hidden": 9, "mutants": 10, "origin": "generator:calc.v2", "seed": 81234,
        "date": "2026-12-16", "license_note": "own", "tags": ["edge_empty"], "must": False},
    "diag_packet.v1": {
        "schema": "diag_packet.v1", "id": "dp-20261216-07",
        "cluster": {"kind": "code", "fail_tag": "edge_case", "family": "qwen-coder"},
        "examples": [{"job": "wj-20261216-0042", "case_id": "code.func-0193", "level": 3,
                      "task": "Write dedupe_keep_order(xs) ...", "drafts": ["def dedupe_keep_order(xs): ..."],
                      "test_output": "AssertionError ... f([]) ...", "rule": "single",
                      "template": "code.single.v1", "lessons_used": ["L-0311"],
                      "model": "qwen2.5-coder-1.5b-q8", "seconds": 96, "tokens": 484,
                      "web_events": [{"host": "docs.python.org", "sha256": "ab12", "rule": "ok",
                                      "quoted": "<ref>dict preserves insertion order</ref>"}]}],
        "history": [{"template": "code.single.v1", "runs": 41, "pass": 0.66, "median_s": 88, "split": "train"}],
        "pool_now": [{"id": "L-0311", "text": "Write one assert with an empty input.", "importance": 3}],
        "privacy": "gate:pass", "split_check": "train_only", "created": 1765912000},
    "teacher_verdict.v1": {
        "schema": "teacher_verdict.v1", "packet": "dp-20261216-07", "model": "claude-opus-5-5",
        "diagnosis": {"tag": "edge_case", "why": "Drafts skip the empty list. Their asserts never try it."},
        "lessons": [{"op": "ADD", "id": None, "kind": "code", "family": "qwen-coder",
                     "text": "Write one assert with an empty input and one with a single item."}],
        "hint": {"kind": "code", "base": "code.single.v1", "text": "List the edge inputs first, then code."},
        "report": "Coder models miss empty inputs; one lesson and one hint added."},
    "teacher_cases.v1": {
        "schema": "teacher_cases.v1", "packet": "dp-20261216-07", "model": "claude-opus-5-5",
        "cases": [{"area": "code.func", "level": 2, "prompt": "Write last_even(xs): the last even item or None.",
                   "reference": "def last_even(xs):\n    return next((x for x in reversed(xs) if x % 2 == 0), None)",
                   "tests_hidden": "assert last_even([]) is None\nassert last_even([1, 2, 4, 5]) == 4"}]},
    "proxy_log.v1": {
        "schema": "proxy_log.v1", "ts": 1765912222.4, "phone": "P3", "job": "wj-20261216-0042",
        "lane": "practice", "mode": "enforce", "kind": "read", "query": "python dict insertion order",
        "doc": "Zx8a", "url": "https://docs.python.org/3/library/stdtypes.html", "host": "docs.python.org",
        "resolved_ip": "151.101.0.223",
        "hops": [{"status": 301, "to": "https://docs.python.org/3.13/library/stdtypes.html", "ok": True,
                  "rule": "W5-table"}],
        "status": 200, "content_type": "text/html", "bytes": 412331, "text_chars": 1500, "removed_pct": 6,
        "sha256": "ab12", "decision": "allow", "rule": "ok", "tune": None, "why": "search result", "ms": 812},
    "lesson.v2": {
        "schema": "lesson.v2", "id": "L-0311", "kind": "code", "family": "qwen-coder",
        "text": "Write one assert with an empty input and one with a single item.", "origin": "teacher:opus-5-5",
        "evidence_tainted": False, "importance": 3, "helped": 7, "hurt": 2, "state": "trial", "version": 2,
        "created": "2026-12-16", "edited": "2026-12-18", "heldout_gain": 0.04},
}


# ---------------------------------------------------------------- schema checks

def check_schema(schema, path="$") -> None:
    """Raise SchemaError for $ref (or $defs, definitions) anywhere, or any keyword outside SUPPORTED."""
    if not isinstance(schema, dict):
        raise SchemaError(f"{path}: a schema must be an object")
    for k, v in schema.items():
        if k in REF_WORDS:
            raise SchemaError(f"{path}: {k} is refused (schemas are flat)")
        if k in ANNOTATIONS:
            continue
        if k not in SUPPORTED:
            raise SchemaError(f"{path}: keyword {k!r} is outside the supported subset")
    t = schema.get("type")
    for tt in (t if isinstance(t, list) else [t] if t is not None else []):
        if tt not in TYPES:
            raise SchemaError(f"{path}: unknown type {tt!r}")
    for name, sub in (schema.get("properties") or {}).items():
        check_schema(sub, f"{path}.{name}")
    if isinstance(schema.get("additionalProperties"), dict):
        check_schema(schema["additionalProperties"], f"{path}.*")
    if "items" in schema:
        check_schema(schema["items"], f"{path}[]")
    for i, sub in enumerate(schema.get("anyOf") or ()):
        check_schema(sub, f"{path}|{i}")


def _types(schema) -> list:
    t = schema.get("type")
    return t if isinstance(t, list) else [t] if t is not None else []


_BAD_PATTERN = re.compile(r"\(\?|\\[1-9]|\\[bBAZzG]|(?<![\\\[])[$^]")  # checked inside the outer ^...$


def convertible(schema, path="$") -> list[str]:
    """Problems that would make llama.cpp's json-schema-to-grammar refuse the schema or silently drop a keyword
    (so the grammar would allow more than the schema). [] means the schema converts whole."""
    out: list[str] = []
    if not isinstance(schema, dict):
        return [f"{path}: not an object"]
    for k in schema:
        if k in REF_WORDS:
            out.append(f"{path}: {k} (no $ref; schemas are flat)")
        elif k not in SUPPORTED and k not in ANNOTATIONS:
            out.append(f"{path}: {k} is not converted")
    ts = _types(schema)
    if ("minimum" in schema or "maximum" in schema) and ts != ["integer"]:
        out.append(f"{path}: minimum/maximum are converted for integers only")
    if ("minLength" in schema or "maxLength" in schema) and "string" not in ts:
        out.append(f"{path}: minLength/maxLength need type string")
    if ("minItems" in schema or "maxItems" in schema) and "array" not in ts:
        out.append(f"{path}: minItems/maxItems need type array")
    if "pattern" in schema:
        p = schema["pattern"]
        if not (isinstance(p, str) and p.startswith("^") and p.endswith("$")):
            out.append(f"{path}: pattern must be anchored ^...$")
        elif _BAD_PATTERN.search(p[1:-1]):
            out.append(f"{path}: pattern uses (?...), a backreference or an inner anchor")
        if "maxLength" in schema or "minLength" in schema:
            out.append(f"{path}: pattern with min/maxLength (the converter uses only the pattern)")
    if "enum" in schema and not isinstance(schema["enum"], list):
        out.append(f"{path}: enum must be a list")
    if "object" in ts and "properties" in schema:
        props = schema["properties"]
        for r in schema.get("required") or ():
            if r not in props:
                out.append(f"{path}: required {r!r} has no property")
        for name, sub in props.items():
            out += convertible(sub, f"{path}.{name}")
    ap = schema.get("additionalProperties")
    if ap is not None and not isinstance(ap, (bool, dict)):
        out.append(f"{path}: additionalProperties must be a bool or a schema")
    if isinstance(ap, dict):
        out += convertible(ap, f"{path}.*")
    if "items" in schema:
        if not isinstance(schema["items"], dict):
            out.append(f"{path}: items must be one schema (no tuple form)")
        else:
            out += convertible(schema["items"], f"{path}[]")
    for i, sub in enumerate(schema.get("anyOf") or ()):
        out += convertible(sub, f"{path}|{i}")
    return out


# ---------------------------------------------------------------- the validator

def _is_type(v, t) -> bool:
    if t == "object":
        return isinstance(v, dict)
    if t == "array":
        return isinstance(v, list)
    if t == "string":
        return isinstance(v, str)
    if t == "integer":
        return isinstance(v, int) and not isinstance(v, bool)
    if t == "number":
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if t == "boolean":
        return isinstance(v, bool)
    if t == "null":
        return v is None
    return False


def _same(a, b) -> bool:
    return type(a) is type(b) and a == b or (_is_type(a, "number") and _is_type(b, "number") and a == b)


def _check(v, s, path, errs) -> None:
    ts = _types(s)
    if ts and not any(_is_type(v, t) for t in ts):
        errs.append(f"{path}: expected {'|'.join(ts)}, got {type(v).__name__}")
        return
    if "const" in s and not _same(v, s["const"]):
        errs.append(f"{path}: must be {s['const']!r}")
    if "enum" in s and not any(_same(v, e) for e in s["enum"]):
        errs.append(f"{path}: {v!r} is not one of {s['enum']}")
    if "anyOf" in s:
        if not any(not _errors(v, sub, path) for sub in s["anyOf"]):
            errs.append(f"{path}: matches none of anyOf")
    if isinstance(v, dict):
        props = s.get("properties") or {}
        for r in s.get("required") or ():
            if r not in v:
                errs.append(f"{path}: missing {r!r}")
        ap = s.get("additionalProperties", True)
        for k, x in v.items():
            if k in props:
                _check(x, props[k], f"{path}.{k}", errs)
            elif ap is False:
                errs.append(f"{path}: unexpected field {k!r}")
            elif isinstance(ap, dict):
                _check(x, ap, f"{path}.{k}", errs)
    elif isinstance(v, list):
        if "minItems" in s and len(v) < s["minItems"]:
            errs.append(f"{path}: fewer than {s['minItems']} items")
        if "maxItems" in s and len(v) > s["maxItems"]:
            errs.append(f"{path}: more than {s['maxItems']} items")
        if "items" in s:
            for i, x in enumerate(v):
                _check(x, s["items"], f"{path}[{i}]", errs)
    elif isinstance(v, str):
        if "minLength" in s and len(v) < s["minLength"]:
            errs.append(f"{path}: shorter than {s['minLength']}")
        if "maxLength" in s and len(v) > s["maxLength"]:
            errs.append(f"{path}: longer than {s['maxLength']} characters")
        if "pattern" in s and not re.search(s["pattern"], v):
            errs.append(f"{path}: does not match {s['pattern']}")
    elif _is_type(v, "number"):
        if "minimum" in s and v < s["minimum"]:
            errs.append(f"{path}: below {s['minimum']}")
        if "maximum" in s and v > s["maximum"]:
            errs.append(f"{path}: above {s['maximum']}")


def _errors(doc, schema, path="$") -> list[str]:
    errs: list[str] = []
    _check(doc, schema, path, errs)
    return errs


def validate(doc, name=None, schema=None) -> list[str]:
    """Errors of doc against a schema (given, or SCHEMAS[name], or SCHEMAS[doc["schema"]]). The schema itself is
    checked first: one with $ref or an unsupported keyword raises SchemaError."""
    if schema is None:
        name = name or (doc.get("schema") if isinstance(doc, dict) else None)
        if name not in SCHEMAS:
            return [f"$: unknown schema {name!r}"]
        schema = SCHEMAS[name]
    check_schema(schema)
    return _errors(doc, schema)


# ---------------------------------------------------------------- contract rules

def forbidden_keys(doc, path="$", banned=JOB_FORBIDDEN, top=True) -> list[str]:
    """Paths of every banned key anywhere in doc (dicts and lists, any depth). Two words that are also JSON-schema
    keywords ("properties", "set") count only at the top level and directly under "extra"; a JSON schema a check
    job carries ("schema": {...}) is a shape, not data, and is not searched."""
    out = []
    if isinstance(doc, dict):
        for k, v in doc.items():
            p, kl = f"{path}.{k}", str(k).lower()
            if kl in banned and (top or kl not in SHALLOW_ONLY):
                out.append(p)
            if kl == "schema" and isinstance(v, dict):
                continue
            out += forbidden_keys(v, p, banned, top=top and kl == "extra")
    elif isinstance(doc, list):
        for i, v in enumerate(doc):
            out += forbidden_keys(v, f"{path}[{i}]", banned, top=False)
    return out


def _field(doc, key):
    """A packet field at the top level, else under "extra" (the phone reads both)."""
    if key in doc:
        return doc[key]
    ex = doc.get("extra")
    return ex.get(key) if isinstance(ex, dict) else None


def _job_rules(d, guard) -> list[str]:
    errs = [f"{p}: a worker_job never carries this" for p in forbidden_keys(d)]
    lane = d.get("lane")
    mem_off = _field(d, "memory_off") is True
    if lane in NO_MEMORY_LANES and not mem_off:
        errs.append(f"$.memory_off: must be true on the {lane} lane")
    pipe, bud = _field(d, "pipeline"), _field(d, "budget")
    if isinstance(pipe, dict) and isinstance(bud, dict) and isinstance(pipe.get("k"), int) \
            and isinstance(bud.get("k_cap"), int) and pipe["k"] > bud["k_cap"]:
        errs.append("$.pipeline.k: above the phone's k_cap")
    for where, lessons in (("$", d.get("lessons")), ("$.extra", (d.get("extra") or {}).get("lessons")
                                                      if isinstance(d.get("extra"), dict) else None)):
        for i, ls in enumerate(lessons or () if isinstance(lessons, list) else ()):
            text = ls.get("text") if isinstance(ls, dict) else ls
            if isinstance(text, str) and len(text) > MAX_LESSON:
                errs.append(f"{where}.lessons[{i}]: longer than {MAX_LESSON} characters")
    if guard is not None:
        cid = _field(d, "case_id") or _field(d, "case") or _field(d, "suite")
        if cid is not None and guard.protected({"id": str(cid)}):
            sp = guard.split({"id": str(cid)})
            if not mem_off:
                errs.append(f"$.memory_off: case {cid} is {sp}; memory_off must be true")
            if lane in ("practice", "autoloop"):
                errs.append(f"$.lane: case {cid} is {sp}; never on the {lane} lane")
    return errs


def _result_rules(d) -> list[str]:
    errs = []
    drafts = d.get("drafts") or []
    ns = {x.get("n") for x in drafts if isinstance(x, dict)}
    if drafts and d.get("chosen") is not None and d.get("chosen") not in ns:
        errs.append("$.chosen: names no draft")
    if d.get("status") == "done" and not str(d.get("answer") or "").strip():
        errs.append("$.answer: a done result carries the chosen answer")
    return errs


def _case_rules(d, guard) -> list[str]:
    errs = []
    if d.get("split") in ("heldout", "final") and not str(d.get("origin") or "").startswith("generator:"):
        errs.append("$.origin: held-out and final cases come from a generator")
    if guard is not None and d.get("id") is not None:
        listed = guard.split({"id": str(d["id"])})
        body = {"heldout": "heldout", "final": "heldout", "select": "select"}.get(d.get("split"), "train")
        if listed != "train" and body != listed:
            errs.append(f"$.split: id {d['id']} is {listed} by the ids files; the body says {d.get('split')}")
    return errs


def _diag_rules(d, guard) -> list[str]:
    errs = []
    for i, ex in enumerate(d.get("examples") or ()):
        if not isinstance(ex, dict):
            continue
        for j, ev in enumerate(ex.get("web_events") or ()):
            q = ev.get("quoted") if isinstance(ev, dict) else None
            if isinstance(q, str):
                inner = re.sub(r"^<[^<>]{0,20}>|<[^<>]{0,20}>$", "", q)
                if len(inner) > MAX_QUOTED:
                    errs.append(f"$.examples[{i}].web_events[{j}].quoted: over {MAX_QUOTED} characters")
        if guard is not None:
            for key in ("case_id", "job"):
                if ex.get(key) is not None and guard.protected({"id": str(ex[key])}):
                    errs.append(f"$.examples[{i}].{key}: {ex[key]} is held out or select")
    if guard is not None and guard.leaks(d):
        errs.append("$: holds a run of a held-out or select prompt")
    return errs


def _verdict_rules(d) -> list[str]:
    errs = []
    for i, ls in enumerate(d.get("lessons") or ()):
        if not isinstance(ls, dict):
            continue
        if ls.get("op") == "EDIT" and not ls.get("id"):
            errs.append(f"$.lessons[{i}].id: EDIT names the lesson it edits")
        if ls.get("op") == "ADD" and ls.get("id"):
            errs.append(f"$.lessons[{i}].id: ADD takes no id (the hub assigns it)")
    return errs


def check(doc, guard=None, name=None) -> list[str]:
    """Schema errors plus the contract rules for doc's schema; [] means accepted. guard is a
    split.heldout.Guard (the ids files win over any body); without one the held-out rules that need ids are
    skipped, the rest still hold."""
    if not isinstance(doc, dict):
        return ["$: expected an object"]
    name = name or doc.get("schema")
    errs = validate(doc, name)
    if name == "worker_job.v1":
        errs += _job_rules(doc, guard)
    elif name == "worker_result.v1":
        errs += _result_rules(doc)
    elif name == "selftest_case.v1":
        errs += _case_rules(doc, guard)
    elif name == "diag_packet.v1":
        errs += _diag_rules(doc, guard)
    elif name == "teacher_verdict.v1":
        errs += _verdict_rules(doc)
    elif name == "teacher_cases.v1" and guard is not None and guard.leaks(doc.get("cases")):
        errs.append("$.cases: holds a run of a held-out or select prompt")
    return errs


def ok(doc, guard=None, name=None) -> bool:
    return not check(doc, guard, name)


def example(name) -> dict:
    return copy.deepcopy(EXAMPLES[name])


# ---------------------------------------------------------------- command line

def _docs_in(path):
    text = open(path, encoding="utf-8").read()
    try:
        d = json.loads(text)
        return d if isinstance(d, list) else [d]
    except ValueError:
        return [json.loads(ln) for ln in text.splitlines() if ln.strip()]


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    bad = 0
    if not argv:
        for name, s in SCHEMAS.items():
            problems = convertible(s) + check(example(name))
            bad += bool(problems)
            print(f"{name:20s} {'ok' if not problems else 'FAIL: ' + '; '.join(problems)}")
        return 1 if bad else 0
    for path in argv:
        for i, d in enumerate(_docs_in(path)):
            errs = check(d)
            bad += bool(errs)
            print(f"{path}#{i}: {'ok' if not errs else '; '.join(errs)}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
