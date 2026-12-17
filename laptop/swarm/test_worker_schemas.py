"""Step 3 of docs/SWARM_WORKER_DESIGN.md (section 8): worker_schemas.py (section 4).

Every schema validates its example; a schema with $ref is refused; each is in the subset llama.cpp's
json-schema-to-grammar converts whole, and each goes through the real converter (llama.cpp's
json_schema_to_grammar.py, vendored at tag b6984 in vendor/llama_cpp, or GEEG_LLAMA_SCHEMA_CONVERTER); a worker_job carrying tests_hidden or split, at
the top level or under "extra", is refused; the held-out rules use split/heldout.py's Guard (ids files win).
No network, temp folders only.
"""
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import worker_schemas as ws  # noqa: E402
from split import heldout  # noqa: E402

# llama.cpp's own converter, vendored at a pinned tag (vendor/llama_cpp/README.md); GEEG_LLAMA_SCHEMA_CONVERTER
# points the test at another copy (the phone build's)
CONVERTER = HERE / "vendor" / "llama_cpp" / "json_schema_to_grammar.py"
HELD_PROMPT = "Write merge_intervals(xs) that joins every overlapping pair of closed intervals in place."


def ex(name):
    return ws.example(name)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="geeg-schemas-"))
        bank = self.tmp / "bank"
        (bank / "worker").mkdir(parents=True)
        (bank / "worker" / "heldout.ids").write_text("code.func-0193\n", encoding="utf-8")
        (bank / "worker" / "select.ids").write_text("code.func-0500\n", encoding="utf-8")
        (bank / "worker" / "cases.jsonl").write_text(
            json.dumps({"id": "code.func-0193", "split": "train", "prompt": HELD_PROMPT}) + "\n", encoding="utf-8")
        self.bank = bank
        self.guard = heldout.Guard(bank, evalloop_root=self.tmp / "nowhere")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def refused(self, doc, guard=None, needle=None):
        errs = ws.check(doc, guard)
        self.assertTrue(errs, f"accepted: {json.dumps(doc)[:200]}")
        if needle:
            self.assertTrue(any(needle in e for e in errs), errs)
        return errs


class ExamplesTest(Base):
    def test_every_schema_has_an_example_and_it_validates(self):
        self.assertEqual(set(ws.SCHEMAS), set(ws.EXAMPLES))
        self.assertEqual(set(ws.SCHEMAS), {"worker_job.v1", "worker_result.v1", "selftest_case.v1",
                                           "diag_packet.v1", "teacher_verdict.v1", "teacher_cases.v1",
                                           "proxy_log.v1", "lesson.v2"})
        for name in ws.SCHEMAS:
            with self.subTest(name=name):
                self.assertEqual(ws.validate(ex(name)), [])
                self.assertEqual(ws.check(ex(name)), [])

    def test_examples_pass_with_the_guard_too(self):
        # the job's case id is held out by the ids file; its example sets memory_off and runs on the split lane
        for name in ws.SCHEMAS:
            doc = ex(name)
            if name == "diag_packet.v1":
                doc["examples"][0]["case_id"] = "code.func-0001"
            with self.subTest(name=name):
                self.assertEqual(ws.check(doc, self.guard), [])

    def test_unknown_schema_name(self):
        self.assertTrue(ws.validate({"schema": "worker_job.v9"}))
        self.assertTrue(ws.check([]))


class SchemaRulesTest(unittest.TestCase):
    def test_ref_anywhere_is_refused(self):
        for bad in ({"$ref": "#/defs/x"},
                    {"type": "object", "properties": {"a": {"$ref": "#/$defs/a"}}},
                    {"type": "array", "items": {"$ref": "#"}},
                    {"type": "object", "$defs": {"a": {"type": "string"}}},
                    {"definitions": {}}):
            with self.subTest(bad=bad):
                with self.assertRaises(ws.SchemaError):
                    ws.check_schema(bad)
                with self.assertRaises(ws.SchemaError):
                    ws.validate({}, schema=bad)
                self.assertTrue(ws.convertible(bad))

    def test_keywords_the_converter_drops_are_refused(self):
        for bad in ({"type": "object", "patternProperties": {"^a": {"type": "string"}}},
                    {"allOf": [{"type": "string"}]}, {"not": {"type": "string"}},
                    {"type": "array", "items": {"type": "string"}, "uniqueItems": True},
                    {"type": "integer", "multipleOf": 2}, {"if": {}, "then": {}},
                    {"type": "object", "propertyNames": {"pattern": "^a$"}},
                    {"type": "array", "items": [{"type": "string"}]},
                    {"type": "number", "minimum": 0}, {"type": "string", "pattern": "abc"},
                    {"type": "string", "pattern": "^(?=a)b$"}, {"type": "string", "pattern": "^(a)\\1$"},
                    {"type": "string", "pattern": "^a$|^b$"},
                    {"type": "string", "pattern": "^a+$", "maxLength": 3},
                    {"type": "object", "properties": {}, "required": ["ghost"]}):
            with self.subTest(bad=bad):
                self.assertTrue(ws.convertible(bad))

    def test_every_schema_is_in_the_convertible_subset(self):
        for name, s in ws.SCHEMAS.items():
            with self.subTest(name=name):
                ws.check_schema(s)
                self.assertEqual(ws.convertible(s), [])
                self.assertNotIn("$ref", json.dumps(s))

    def test_negated_class_is_fine(self):
        self.assertEqual(ws.convertible({"type": "string", "pattern": "^[^<>]+$"}), [])

    def test_llama_cpp_converter_takes_every_schema(self):
        conv = os.environ.get("GEEG_LLAMA_SCHEMA_CONVERTER") or str(CONVERTER)
        self.assertTrue(Path(conv).is_file(), f"llama.cpp converter missing: {conv}")   # a failure, never a skip
        tmp = Path(tempfile.mkdtemp(prefix="geeg-gbnf-"))
        try:
            for name, s in ws.SCHEMAS.items():
                with self.subTest(name=name):
                    f = tmp / f"{name}.json"
                    f.write_text(json.dumps(s), encoding="utf-8")
                    r = subprocess.run([sys.executable, "-I", conv, str(f)], capture_output=True, text=True,
                                       timeout=60)
                    self.assertEqual(r.returncode, 0, r.stderr[-1000:])
                    self.assertIn("root ::=", r.stdout)
                    self.assertNotIn("Unrecognized", r.stderr)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ValidatorTest(unittest.TestCase):
    def test_types(self):
        s = {"type": "object", "properties": {"n": {"type": "integer"}, "f": {"type": "number"},
                                              "b": {"type": "boolean"}, "o": {"type": ["string", "null"]}},
             "required": ["n"], "additionalProperties": False}
        self.assertEqual(ws.validate({"n": 1, "f": 2, "b": False, "o": None}, schema=s), [])
        self.assertTrue(ws.validate({"n": True}, schema=s))        # a bool is not an integer
        self.assertTrue(ws.validate({"n": 1.5}, schema=s))
        self.assertTrue(ws.validate({"n": 1, "b": 0}, schema=s))
        self.assertTrue(ws.validate({"n": 1, "o": 3}, schema=s))
        self.assertTrue(ws.validate({}, schema=s))
        self.assertTrue(ws.validate({"n": 1, "x": 1}, schema=s))

    def test_bounds_enum_const_anyof(self):
        self.assertTrue(ws.validate("abcd", schema={"type": "string", "maxLength": 3}))
        self.assertTrue(ws.validate([1, 2], schema={"type": "array", "maxItems": 1}))
        self.assertTrue(ws.validate(9, schema={"type": "integer", "maximum": 5}))
        self.assertTrue(ws.validate("c", schema={"enum": ["a", "b"]}))
        self.assertTrue(ws.validate(1, schema={"const": True}))
        self.assertEqual(ws.validate("a", schema={"anyOf": [{"type": "integer"}, {"type": "string"}]}), [])
        self.assertTrue(ws.validate(None, schema={"anyOf": [{"type": "integer"}, {"type": "string"}]}))


class WorkerJobTest(Base):
    def test_tests_hidden_or_split_is_refused_anywhere(self):
        for key, val in (("tests_hidden", "assert f([]) == []"), ("split", "train"), ("expect", {"answer": 4}),
                         ("hidden_tests", "..."), ("properties", "@given(...)"), ("reference", "def f(): ..."),
                         ("held_out", True), ("set", "heldout")):
            with self.subTest(key=key, where="top"):
                d = ex("worker_job.v1")
                d[key] = val
                self.refused(d, needle=key)
            with self.subTest(key=key, where="extra"):
                d = ex("worker_job.v1")
                d["extra"] = {key: val}
                self.refused(d, needle=f"extra.{key}")
        d = ex("worker_job.v1")
        d["extra"] = {"case": {"meta": [{"tests_hidden": "assert 0"}]}}        # deeper still
        self.refused(d, needle="tests_hidden")
        d = ex("worker_job.v1")
        d["lessons"][0]["split"] = "train"
        self.refused(d, needle="split")

    def test_a_split_claiming_train_is_still_refused(self):
        d = ex("worker_job.v1")
        d["split"] = "train"
        self.refused(d)

    def test_check_job_schema_and_property_names_are_fine(self):
        d = ex("worker_job.v1")
        d["kind"] = "check"
        d["extra"] = {"check": {"answer": "42", "schema": {"type": "object", "properties": {"a": {}}}},
                      "property_names": ["len"], "memory_off": True}
        self.assertEqual(ws.check(d), [])

    def test_lanes_without_memory_off_are_refused(self):
        for lane in ("heldout", "practice", "autoloop"):
            d = ex("worker_job.v1")
            d["lane"], d["memory_off"] = lane, False
            self.refused(d, needle="memory_off")
        d = ex("worker_job.v1")
        d["lane"], d["memory_off"] = "real", False
        self.assertEqual(ws.check(d), [])
        d = ex("worker_job.v1")
        del d["memory_off"]
        self.refused(d, needle="memory_off")

    def test_memory_off_under_extra_counts(self):
        d = ex("worker_job.v1")
        del d["memory_off"]
        d["lane"], d["extra"] = "practice", {"memory_off": True}
        errs = ws.check(d)
        self.assertEqual([e for e in errs if "lane" in e], [])        # the lane rule reads extra
        self.assertTrue(any("missing 'memory_off'" in e for e in errs))  # the v1 packet still names it at the top

    def test_k_cap_lesson_length_nonce(self):
        d = ex("worker_job.v1")
        d["pipeline"]["k"] = 2
        self.refused(d, needle="k_cap")
        d = ex("worker_job.v1")
        d["lessons"].append({"id": "L-9", "text": "x" * 201})
        self.refused(d, needle="lessons[1]")
        d = ex("worker_job.v1")
        d["extra"] = {"lessons": [{"id": "L-9", "text": "x" * 201}]}
        self.refused(d, needle="extra.lessons[0]")
        d = ex("worker_job.v1")
        d["nonce"] = "short"
        self.refused(d, needle="nonce")
        d = ex("worker_job.v1")
        d["root"] = True                                                   # closed packet: no unknown fields
        self.refused(d, needle="root")

    def test_heldout_and_select_ids_by_the_ids_files(self):
        for cid in ("code.func-0193", "code.func-0500"):
            d = ex("worker_job.v1")
            d["case_id"], d["memory_off"], d["lane"] = cid, False, "split"
            self.refused(d, self.guard, needle="memory_off")
            d = ex("worker_job.v1")
            d["case_id"], d["lane"] = cid, "practice"
            self.refused(d, self.guard, needle="lane")
            d = ex("worker_job.v1")
            del d["case_id"]
            d["extra"], d["lane"] = {"case_id": cid}, "autoloop"
            self.refused(d, self.guard, needle="lane")
        d = ex("worker_job.v1")
        d["case_id"], d["memory_off"], d["lane"] = "code.func-0001", False, "split"
        self.assertEqual(ws.check(d, self.guard), [])
        # listed after the packet was built: a refreshed guard refuses it
        (self.bank / "worker" / "heldout.ids").write_text("code.func-0193\ncode.func-0001\n", encoding="utf-8")
        self.refused(d, self.guard.refresh(), needle="memory_off")


class ResultTest(Base):
    def test_chosen_and_answer(self):
        d = ex("worker_result.v1")
        self.assertTrue(d["answer"].startswith("```"))
        d["chosen"] = 3
        self.refused(d, needle="chosen")
        d = ex("worker_result.v1")
        d["answer"] = " "
        self.refused(d, needle="answer")
        d["status"] = "refused"
        self.assertEqual(ws.check(d), [])
        d = ex("worker_result.v1")
        del d["answer"]
        self.refused(d, needle="answer")
        d = ex("worker_result.v1")
        d["status"] = "wrong"
        self.refused(d, needle="status")

    def test_split_in_a_result_body_is_not_read(self):
        d = ex("worker_result.v1")
        d["split"] = "train"
        self.assertEqual(ws.check(d), [])       # open for the phone's extras; the hub's record decides the split


class SelftestCaseTest(Base):
    def test_heldout_needs_a_generator(self):
        d = ex("selftest_case.v1")
        d["split"], d["origin"] = "heldout", "claude:fable-5-2"
        self.refused(d, needle="origin")
        d["origin"] = "generator:calc.v2"
        self.assertEqual(ws.check(d), [])
        d["split"], d["origin"] = "final", "teacher:opus-5-5"
        self.refused(d, needle="origin")

    def test_ids_files_win_over_the_body(self):
        d = ex("selftest_case.v1")
        d["id"], d["split"] = "code.func-0193", "train"
        self.refused(d, self.guard, needle="ids files")
        d["split"] = "select"
        self.refused(d, self.guard, needle="ids files")
        d["split"] = "heldout"
        self.assertEqual(ws.check(d, self.guard), [])
        d["id"], d["split"] = "code.func-0500", "train"
        self.refused(d, self.guard, needle="select")

    def test_bad_origin_area_level(self):
        for k, v in (("origin", "phone:P3"), ("area", "chat"), ("level", 6), ("date", "16/12/2026")):
            d = ex("selftest_case.v1")
            d[k] = v
            self.refused(d, needle=k)


class DiagPacketTest(Base):
    def test_train_only(self):
        for path, val in ((("split_check",), "mixed"), (("privacy",), "gate:skip"),
                          (("history", 0, "split"), "select")):
            d = ex("diag_packet.v1")
            t = d
            for p in path[:-1]:
                t = t[p]
            t[path[-1]] = val
            self.refused(d, needle=str(path[-1]))

    def test_sizes(self):
        d = ex("diag_packet.v1")
        d["examples"] = [copy.deepcopy(d["examples"][0]) for _ in range(5)]
        self.refused(d, needle="more than 4")
        d = ex("diag_packet.v1")
        d["examples"][0]["drafts"] = ["x" * 1501]
        self.refused(d, needle="drafts[0]")
        d = ex("diag_packet.v1")
        d["examples"][0]["web_events"][0]["quoted"] = "<ref>" + "y" * 201 + "</ref>"
        self.refused(d, needle="quoted")
        d = ex("diag_packet.v1")
        d["examples"] = []
        self.refused(d, needle="fewer")

    def test_no_page_text_or_hidden_tests(self):
        for key in ("page_text", "tests_hidden", "expect"):
            d = ex("diag_packet.v1")
            d["examples"][0][key] = "..."
            self.refused(d, needle=key)
        d = ex("diag_packet.v1")
        d["examples"][0]["web_events"][0]["text"] = "the whole page"
        self.refused(d, needle="text")

    def test_protected_examples_and_runs_are_refused(self):
        for cid in ("code.func-0193", "code.func-0500"):
            d = ex("diag_packet.v1")
            d["examples"][0]["case_id"] = cid
            self.refused(d, self.guard, needle="held out or select")
        d = ex("diag_packet.v1")
        d["examples"][0]["case_id"] = "code.func-0001"
        d["examples"][0]["task"] = "Look: " + HELD_PROMPT[10:60]
        self.refused(d, self.guard, needle="run of")
        d["examples"][0]["task"] = "Write dedupe_keep_order(xs) ..."
        d["pool_now"][0]["text"] = HELD_PROMPT[:40]
        self.refused(d, self.guard, needle="run of")


class TeacherTest(Base):
    def test_verdict_rules(self):
        d = ex("teacher_verdict.v1")
        d["lessons"][0]["op"] = "DELETE"
        self.refused(d, needle="op")
        d = ex("teacher_verdict.v1")
        d["lessons"] = [copy.deepcopy(d["lessons"][0]) for _ in range(4)]
        self.refused(d, needle="more than 3")
        d = ex("teacher_verdict.v1")
        d["lessons"][0]["text"] = "z" * 201
        self.refused(d, needle="text")
        d = ex("teacher_verdict.v1")
        d["lessons"][0]["op"] = "EDIT"
        self.refused(d, needle="EDIT")
        d["lessons"][0]["id"] = "L-0311"
        self.assertEqual(ws.check(d), [])
        d = ex("teacher_verdict.v1")
        d["lessons"][0]["id"] = "L-7"
        self.refused(d, needle="ADD")
        d = ex("teacher_verdict.v1")
        d["diagnosis"]["tag"] = "vibes"
        self.refused(d, needle="tag")
        d = ex("teacher_verdict.v1")
        d["hint"] = None
        self.assertEqual(ws.check(d), [])
        d["memory"] = []
        self.refused(d, needle="memory")

    def test_cases_rules(self):
        d = ex("teacher_cases.v1")
        d["cases"][0]["split"] = "heldout"
        self.refused(d, needle="split")
        d = ex("teacher_cases.v1")
        d["cases"] = [copy.deepcopy(d["cases"][0]) for _ in range(4)]
        self.refused(d, needle="more than 3")
        d = ex("teacher_cases.v1")
        del d["cases"][0]["tests_hidden"]
        self.refused(d, needle="tests_hidden")
        d = ex("teacher_cases.v1")
        d["cases"][0]["prompt"] = HELD_PROMPT
        self.refused(d, self.guard, needle="run of")
        self.assertEqual(ws.check(ex("teacher_cases.v1"), self.guard), [])


class LessonAndProxyTest(Base):
    def test_lesson(self):
        for k, v in (("origin", "phone:P3"), ("origin", "agent"), ("text", "w" * 201), ("state", "maybe"),
                     ("version", 1), ("importance", -1)):
            d = ex("lesson.v2")
            d[k] = v
            self.refused(d, needle=k)
        d = ex("lesson.v2")
        d["origin"] = "migrated:v1"
        self.assertEqual(ws.check(d), [])

    def test_proxy_log(self):
        d = ex("proxy_log.v1")
        d["decision"] = "would_refuse"
        self.refused(d, needle="decision")
        d = ex("proxy_log.v1")
        d["rule"], d["decision"] = "W2", "refuse"
        self.assertEqual(ws.check(d), [])
        d["rule"] = "W2; DROP"
        self.refused(d, needle="rule")


class CliTest(Base):
    def test_main(self):
        self.assertEqual(ws.main([]), 0)
        good, bad = self.tmp / "good.jsonl", self.tmp / "bad.json"
        good.write_text("\n".join(json.dumps(ex(n)) for n in ws.SCHEMAS) + "\n", encoding="utf-8")
        d = ex("worker_job.v1")
        d["tests_hidden"] = "assert 0"
        bad.write_text(json.dumps(d), encoding="utf-8")
        self.assertEqual(ws.main([str(good)]), 0)
        self.assertEqual(ws.main([str(bad)]), 1)


if __name__ == "__main__":
    unittest.main()
