# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import json

import pytest

from statewitness import SpecError, build_spec, load_spec

MINIMAL = {"state": {"db": {"sqlite": "x.db"}}}


def with_expect(*items, **extra):
    data = {"state": {"db": {"sqlite": "x.db"}}, "expect": list(items)}
    data.update(extra)
    return data


def problems(data) -> str:
    with pytest.raises(SpecError) as info:
        build_spec(data)
    return str(info.value)


def test_minimal_spec_gets_safe_defaults(tmp_path):
    spec = build_spec(MINIMAL, root=tmp_path)
    assert spec.frame == "strict"
    assert spec.claim == {"exit_code": 0}
    assert spec.expect == [] and spec.allow == [] and spec.ignore == []
    assert spec.root == tmp_path.resolve()
    assert spec.call_log is None


def test_expectation_defaults():
    spec = build_spec(
        with_expect(
            {"changed": "db/orders/1/status"},
            {"added": "db/refunds/*"},
            {"removed": "db/carts/*", "count": {"min": 2}},
            {"unchanged": "db/customers"},
            {"value": "db/orders/1/status", "equals": "paid", "name": "still paid"},
            {"call": "refund_order", "count": 1},
        )
    )
    changed, added, removed, unchanged, value, call = spec.expect
    assert changed.count == (1, None) and changed.name == "changed db/orders/1/status"
    assert added.count == (1, 1)
    assert removed.count == (2, None)
    assert not unchanged.is_work and changed.is_work and value.is_work and call.is_work
    assert value.name == "still paid"
    assert call.pattern is None and call.count == (1, 1)


def test_via_accepts_a_name_or_a_mapping():
    spec = build_spec(
        with_expect(
            {"changed": "db/a", "via": "refund_order"},
            {"changed": "db/b", "via": {"tool": "refund_order", "args": {"order_id": 1}}},
        )
    )
    assert spec.expect[0].via == {"tool": "refund_order", "args": None}
    assert spec.expect[1].via == {"tool": "refund_order", "args": {"order_id": 1}}


@pytest.mark.parametrize(
    "data, needle",
    [
        ([], "mapping at the top level"),
        ({}, "at least one resource"),
        ({**MINIMAL, "extra": 1}, "unknown top-level key(s): extra"),
        ({**MINIMAL, "version": 2}, "version 2 is not supported"),
        ({"state": {"a/b": {"file": "x"}}}, "cannot contain '/'"),
        ({"state": {"r": "x.db"}}, "must be a mapping"),
        ({"state": {"r": {"sqlite": "x", "file": "y"}}}, "exactly one of"),
        ({"state": {"r": {"nothing": 1}}}, "exactly one of"),
        ({"state": {"r": {"file": "x", "glob": "*"}}}, "unknown key(s) glob for a file resource"),
        ({"state": {"r": {"file": "x", "as": "xml"}}}, "as must be"),
        ({**MINIMAL, "expect": "nope"}, "expect: must be a list"),
        (with_expect("nope"), "expect[0]: must be a mapping"),
        (with_expect({"changed": "db/a", "added": "db/b"}), "exactly one of"),
        (with_expect({"altered": "db/a"}), "exactly one of"),
        (with_expect({"changed": ""}), "must be a path"),
        (with_expect({"changed": "db/a", "where": {}}), "unknown key(s) where for changed"),
        (with_expect({"changed": "nope/a"}), "'nope', which is not a resource"),
        (with_expect({"value": "db/a"}), "value needs equals"),
        (with_expect({"added": "db/a", "count": "two"}), "count must be"),
        (with_expect({"added": "db/a", "count": True}), "count must be"),
        (with_expect({"added": "db/a", "via": 5}), "via must be"),
        (with_expect({"added": "db/a", "where": {"x": {"$near": 1}}}), "unknown matcher '$near'"),
        (with_expect({"call": "t", "ok": "yes"}), "ok must be true or false"),
        ({**MINIMAL, "frame": "loose"}, "frame: must be strict or open"),
        ({**MINIMAL, "settle": {"wait": -1}}, "settle.wait"),
        ({**MINIMAL, "settle": {"sleep": 1}}, "settle: allowed keys"),
        ({**MINIMAL, "claim": {"mood": "good"}}, "claim: allowed keys"),
        ({**MINIMAL, "claim": {"field": "a.b"}}, "field and equals need file"),
        ({**MINIMAL, "evidence": {"logs": "x"}}, "evidence: the only key is mcp_calls"),
        ({**MINIMAL, "allow": ["db//x"]}, "empty segment"),
        ({**MINIMAL, "ignore": 5}, "ignore: must be a list"),
    ],
)
def test_each_mistake_is_named(data, needle):
    assert needle in problems(data)


def test_all_problems_are_listed_at_once():
    text = problems({"state": {"r": {"file": "x", "as": "xml"}}, "frame": "loose", "bogus": 1})
    assert "3 problem(s)" in text


def test_glob_in_the_resource_segment_is_allowed():
    build_spec(with_expect({"unchanged": "*/orders"}))


def test_a_single_string_is_accepted_for_path_lists():
    spec = build_spec({**MINIMAL, "allow": "db/audit/**", "redact": ["db/users/*/email"]})
    assert spec.allow == [("db", "audit", "**")] and spec.redact == [("db", "users", "*", "email")]


def test_load_yaml_and_json(tmp_path):
    (tmp_path / "s.yaml").write_text("state:\n  db:\n    sqlite: x.db\nevidence:\n  mcp_calls: c.jsonl\n", encoding="utf-8")
    (tmp_path / "s.json").write_text(json.dumps({**MINIMAL, "name": "from-json"}), encoding="utf-8")
    yaml_spec = load_spec(tmp_path / "s.yaml")
    assert yaml_spec.name == "s" and yaml_spec.root == tmp_path.resolve() and yaml_spec.call_log == "c.jsonl"
    assert load_spec(str(tmp_path / "s.json")).name == "from-json"
    other = tmp_path / "elsewhere"
    other.mkdir()
    assert load_spec(tmp_path / "s.yaml", root=other).root == other.resolve()


def test_load_errors_are_spec_errors(tmp_path):
    with pytest.raises(SpecError, match="cannot read spec"):
        load_spec(tmp_path / "missing.yaml")
    (tmp_path / "bad.yaml").write_text("state: [unclosed", encoding="utf-8")
    with pytest.raises(SpecError, match="cannot parse spec"):
        load_spec(tmp_path / "bad.yaml")
    (tmp_path / "bad.json").write_text("{nope", encoding="utf-8")
    with pytest.raises(SpecError, match="cannot parse spec"):
        load_spec(tmp_path / "bad.json")
    (tmp_path / "wrong.yaml").write_text("frame: loose\n", encoding="utf-8")
    with pytest.raises(SpecError, match="wrong.yaml has 2 problem"):
        load_spec(tmp_path / "wrong.yaml")
