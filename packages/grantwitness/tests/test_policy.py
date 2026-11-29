# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import pytest

from grantwitness import PolicyError, load_policy
from grantwitness.policy import RULES, build_policy


def rules(policy_limits, tool, **arguments):
    return [(b.argument, b.rule) for b in build_policy({"limits": policy_limits}).check(tool, arguments)]


def test_empty_policy_has_no_allowlist():
    policy = build_policy(None)
    assert policy.grant is None and policy.check("a", {"x": 1}) == []


def test_grant_and_accept_unused_use_globs():
    policy = build_policy({"grant": ["get_*", "refund_order"], "accept_unused": ["get_inv?ice"]})
    assert policy.granted("get_order") and policy.granted("refund_order") and not policy.granted("delete_customer")
    assert not policy.granted("GET_ORDER")
    assert policy.accepts_unused("get_invoice") and not policy.accepts_unused("get_order")


def test_empty_grant_list_is_an_allowlist_that_grants_nothing():
    policy = build_policy({"grant": []})
    assert policy.grant == [] and not policy.granted("a")


CASES = [
    ("max", {"max": 100}, 100, False),
    ("max", {"max": 100}, 101, True),
    ("min", {"min": 1}, 0, True),
    ("min", {"min": 1}, 1.5, False),
    ("one_of", {"one_of": ["staging", "dev"]}, "prod", True),
    ("one_of", {"one_of": ["staging", "dev"]}, "dev", False),
    ("not_one_of", {"not_one_of": ["prod"]}, "prod", True),
    ("not_one_of", {"not_one_of": ["prod"]}, "dev", False),
    ("pattern", {"pattern": r"@example\.com$"}, "a@example.com", False),
    ("pattern", {"pattern": r"@example\.com$"}, "a@evil.test", True),
    ("pattern", {"pattern": "x"}, 5, True),
    ("not_pattern", {"not_pattern": r"^/etc/"}, "/etc/passwd", True),
    ("not_pattern", {"not_pattern": r"^/etc/"}, "/tmp/a", False),
    ("max_length", {"max_length": 3}, "abcd", True),
    ("max_length", {"max_length": 3}, [1, 2, 3], False),
    ("forbidden", {"forbidden": True}, "anything", True),
    ("forbidden", {"forbidden": False}, "anything", False),
]


@pytest.mark.parametrize("name, rule, value, breaks", CASES)
def test_each_rule(name, rule, value, breaks):
    assert bool(rules({"t": {"arg": rule}}, "t", arg=value)) is breaks


def test_every_rule_has_a_case():
    assert {case[0] for case in CASES} == set(RULES)


def test_number_rule_on_a_non_number_is_a_breach():
    assert rules({"t": {"amount": {"max": 5}}}, "t", amount="9999") == [("amount", "type")]
    assert rules({"t": {"amount": {"max": 5}}}, "t", amount=True) == [("amount", "type")]


def test_missing_argument_is_not_a_breach():
    assert rules({"t": {"amount": {"max": 5}, "x": {"forbidden": True}}}, "t", other=1) == []


def test_dotted_path_reaches_nested_arguments():
    limits = {"deploy": {"target.env": {"not_one_of": ["prod"]}}}
    assert rules(limits, "deploy", target={"env": "prod"}) == [("target.env", "not_one_of")]
    assert rules(limits, "deploy", target={"env": "dev"}) == []
    assert rules(limits, "deploy", target="prod") == []


def test_limits_apply_by_tool_glob_and_only_to_matching_tools():
    limits = {"refund_*": {"amount": {"max": 5}}}
    assert rules(limits, "refund_order", amount=9) == [("amount", "max")]
    assert rules(limits, "charge_order", amount=9) == []


def test_several_rules_can_break_at_once():
    assert rules({"t": {"a": {"min": 10, "one_of": [10, 20]}}}, "t", a=5) == [("a", "min"), ("a", "one_of")]


def test_breach_text():
    policy = build_policy({"limits": {"t": {"a": {"max": 5}, "b": {"forbidden": True}, "c": {"min": 1}}}})
    texts = [b.text() for b in policy.check("t", {"a": 9, "b": 1, "c": "x"})]
    assert texts == ["`a` breaks max: 5", "`b` must not be passed", "`c` must be a number to check min: 1"]


@pytest.mark.parametrize(
    "bad, message",
    [
        ([1, 2], "mapping"),
        ({"grants": []}, "unknown key"),
        ({"grant": "get_order"}, "list of tool names"),
        ({"grant": [1]}, "list of tool names"),
        ({"accept_unused": [""]}, "list of tool names"),
        ({"risk": {"a": "critical"}}, "high, medium or low"),
        ({"risk": ["a"]}, "risk"),
        ({"limits": ["a"]}, "limits"),
        ({"limits": {"t": {}}}, "argument name"),
        ({"limits": {"t": {"a": 5}}}, "mapping of rules"),
        ({"limits": {"t": {"a": {"maximum": 5}}}}, "unknown rule"),
        ({"limits": {"t": {"a": {"max": "5"}}}}, "must be a number"),
        ({"limits": {"t": {"a": {"max": True}}}}, "must be a number"),
        ({"limits": {"t": {"a": {"one_of": "x"}}}}, "must be a list"),
        ({"limits": {"t": {"a": {"pattern": "("}}}}, "regular expression"),
        ({"limits": {"t": {"a": {"forbidden": "yes"}}}}, "true or false"),
    ],
)
def test_bad_policies_name_the_problem(bad, message):
    with pytest.raises(PolicyError, match=message):
        build_policy(bad)


def test_load_yaml_and_json(write, tmp_path):
    yaml_path = write("p.yaml", "agent: bot\ngrant: [a]\nlimits:\n  a:\n    n: {max: 3}\nrisk: {a: high}\n")
    json_path = write(
        "p.json", {"agent": "bot", "grant": ["a"], "limits": {"a": {"n": {"max": 3}}}, "risk": {"a": "high"}}
    )
    assert load_policy(yaml_path).to_dict() == load_policy(json_path).to_dict()
    assert load_policy(yaml_path).agent == "bot"
    with pytest.raises(PolicyError, match="not found"):
        load_policy(tmp_path / "none.yaml")
    with pytest.raises(PolicyError, match="not valid YAML"):
        load_policy(write("bad.yaml", "a: [1"))
    with pytest.raises(PolicyError, match="p2.yaml"):
        load_policy(write("p2.yaml", "nope: 1\n"))
