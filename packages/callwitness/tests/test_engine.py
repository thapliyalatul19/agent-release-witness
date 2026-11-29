# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Contract evaluation with real Draft 2020-12 validators."""

import json
import unittest

from callwitness.engine import InputError, analyze


def catalog(schema=None, name="locate"):
    return {"tools": [{"name": name, "inputSchema": {"type": "object"} if schema is None else schema}]}


def corpus(arguments=None, tool="locate"):
    return {"version": 1, "calls": [{
        "id": "incident-17", "workflow": "storm", "tool": tool,
        "arguments": {} if arguments is None else arguments,
    }]}


class EngineTests(unittest.TestCase):
    def test_required_regression_and_fix(self):
        original = catalog()
        mandatory = catalog({"type": "object", "required": ["region"]})
        record = analyze(original, mandatory, corpus())["calls"][0]
        self.assertEqual(record["status"], "regression")
        self.assertEqual([(i["path"], i["keyword"]) for i in record["after"]], [("/region", "required")])
        self.assertEqual(analyze(original, original, corpus())["summary"]["retained"], 1)

    def test_envelope_and_all_outcomes_and_coverage(self):
        old = {"jsonrpc": "2.0", "id": 0, "result": catalog()}
        new = catalog(name="lookup")
        calls = corpus()
        for name in ("lookup", "other"):
            calls["calls"].extend(corpus(tool=name)["calls"])
            calls["calls"][-1]["id"] = name
        new["tools"].extend(catalog(name="unused")["tools"])
        r = analyze(old, new, calls)
        self.assertEqual([c["status"] for c in r["calls"]], ["regression", "recovered", "baseline_invalid"])
        self.assertEqual(r["coverage"]["unobserved_candidate_tools"], ["unused"])
        self.assertEqual(r["catalog"], {"added": ["lookup", "unused"], "removed": ["locate"], "changed_input": []})

    def test_baseline_invalid_is_not_a_regression(self):
        c = catalog({"type": "object", "properties": {"x": {"type": "integer"}}})
        self.assertEqual(analyze(c, c, corpus({"x": "7"}))["summary"]["baseline_invalid"], 1)

    def test_nested_refs_local_anchor_boolean_and_array_index(self):
        schema = {
            "type": "object", "$id": "https://contracts.example/test",
            "$defs": {"Zone": {"$anchor": "Zone", "const": "PRIVATE_ENUM"}},
            "properties": {"a/b~c": {"type": "array", "items": {"$ref": "#Zone"}}, "unused": False},
        }
        r = analyze(catalog(), catalog(schema), corpus({"a/b~c": ["PRIVATE_VALUE"], "unused": None}))
        self.assertEqual([v["path"] for v in r["calls"][0]["after"]], ["/a~1b~0c/0", "/unused"])
        s = json.dumps(r)
        self.assertNotIn("PRIVATE_ENUM", s)
        self.assertNotIn("PRIVATE_VALUE", s)

    def test_recursive_pointer_validates_real_nested_instances(self):
        s = {"type": "object", "properties": {"child": {"$ref": "#"}, "n": {"type": "integer"}}}
        r = analyze(catalog(), catalog(s), corpus({"child": {"child": {"n": "x"}}}))
        self.assertEqual(r["calls"][0]["after"][0]["path"], "/child/child/n")

    def test_dynamic_map_keys_do_not_leak(self):
        schema = {"type": "object", "properties": {"tags": {
            "type": "object", "additionalProperties": {"type": "integer"},
        }}}
        rec = analyze(catalog(), catalog(schema), corpus({"tags": {"PRIVATE_EMAIL": "PRIVATE_VALUE"}}))
        self.assertEqual(rec["calls"][0]["after"][0]["path"], "/tags")
        self.assertNotIn("PRIVATE_", json.dumps(rec))

    def test_numeric_and_type_changes(self):
        s = catalog({"type": "object", "properties": {"x": {"multipleOf": 0.1}, "n": {"type": "integer"}}})
        self.assertEqual(analyze(s, s, corpus({"x": 0.3, "n": 3.0}))["summary"]["retained"], 1)
        r = analyze(catalog({"type": "object", "const": {"v": True}}),
                    catalog({"type": "object", "const": {"v": 1}}), corpus({"v": True}))
        self.assertEqual(r["catalog"]["changed_input"], ["locate"])
        self.assertEqual(r["summary"]["regression"], 1)

    def test_format_is_draft202012_annotation(self):
        c = catalog({"type": "object", "properties": {"addr": {"format": "email"}}})
        self.assertEqual(analyze(c, c, corpus({"addr": "example"}))["summary"]["retained"], 1)

    def test_conditionals_and_unevaluated_properties(self):
        c = catalog({"type": "object", "properties": {"kind": True},
                     "if": {"required": ["kind"]}, "then": {"required": ["region"]},
                     "unevaluatedProperties": False})
        issues = analyze(catalog(), c, corpus({"kind": "a", "SECRET": "b"}))["calls"][0]["after"]
        self.assertEqual({(v["path"], v["keyword"]) for v in issues},
                         {("/region", "required"), ("", "unevaluatedProperties")})

    def test_invalid_and_unhandled_schemas_rejected_even_on_unobserved_tools(self):
        failures = [
            {"$schema": "http://json-schema.org/draft-07/schema#"},
            {"$defs": {"a": {"$ref": "https://example.com/s.json"}}},
            {"$ref": "#/description", "description": "not a schema"},
            {"$ref": "#/notFound"}, {"$dynamicRef": "#x"},
            {"properties": {"x": {"$id": "child"}}}, {"x-custom-assertion": 1},
            {"properties": {"x": {"pattern": "["}}}, {"required": "id"},
        ]
        for change in failures:
            with self.subTest(change=change), self.assertRaises(InputError):
                analyze(catalog(), catalog({"type": "object", **change}, name="unobserved"), corpus())

    def test_nonterminating_reference_fails_closed(self):
        with self.assertRaises(InputError):
            analyze(catalog(), catalog({"type": "object", "$ref": "#"}), corpus())

    def test_incomplete_and_ambiguous_inputs_rejected(self):
        invalid_catalogs = [
            {"tools": [], "nextCursor": "t"}, {"tools": [{"name": "x"}]}, {"tools": [None]},
            {"tools": catalog()["tools"] * 2}, catalog({"type": "string"}),
            {"id": 1, "jsonrpc": "2.0", "error": {}, "result": catalog()},
        ]
        for bad in invalid_catalogs:
            with self.subTest(bad=bad), self.assertRaises(InputError):
                analyze(bad, catalog(), corpus())
        invalid_corpora = [
            {"version": True, "calls": corpus()["calls"]}, {"version": 1, "calls": []},
            {"version": 1, "calls": corpus()["calls"] * 2}, corpus(arguments=[]),
            {"version": 1, "calls": [{"id": " ", "workflow": "x", "tool": "y", "arguments": {}}]},
        ]
        for bad in invalid_corpora:
            with self.subTest(bad=bad), self.assertRaises(InputError):
                analyze(catalog(), catalog(), bad)
