# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import pytest

from statewitness import paths
from statewitness.diff import Change, diff
from statewitness.paths import MISSING, value_matches

P = paths.parse


def test_parse_splits_on_slashes_and_trims():
    assert P("db/orders/1001/status") == ("db", "orders", "1001", "status")
    assert P(" /db/orders/ ") == ("db", "orders")


@pytest.mark.parametrize("bad", ["", "   ", "/", "a//b", None, 7])
def test_parse_rejects_empty_paths(bad):
    with pytest.raises(ValueError):
        P(bad)


@pytest.mark.parametrize(
    "pattern, path, expected",
    [
        ("a/b", "a/b", True),
        ("a/b", "a/b/c", False),
        ("a/*", "a/b", True),
        ("a/*", "a/b/c", False),
        ("a/*/c", "a/x/c", True),
        ("a/**", "a", True),
        ("a/**", "a/b/c/d", True),
        ("**/c", "a/b/c", True),
        ("a/**/c", "a/c", True),
        ("a/**/c", "a/b/b/c", True),
        ("a/**/c", "a/b/d", False),
        ("a/email-*.json", "a/email-0001.json", True),
        ("a/email-*.json", "a/note.txt", False),
        ("a/B", "a/b", False),
    ],
)
def test_matches(pattern, path, expected):
    assert paths.matches(P(pattern), P(path)) is expected


def test_covers_means_at_or_below():
    assert paths.covers(P("db/audit_log"), P("db/audit_log/3/event"))
    assert paths.covers(P("db/audit_log/**"), P("db/audit_log"))
    assert paths.covers(P("db/*/updated_at"), P("db/orders/updated_at"))
    assert not paths.covers(P("db/audit_log"), P("db/orders/1"))
    assert not paths.covers(P("db/orders/1/status"), P("db/orders/1"))


def test_reaches_below_only_when_the_pattern_goes_deeper():
    assert paths.reaches_below(P("db/audit_log/**"), P("db"))
    assert paths.reaches_below(P("db/orders/*"), P("db/orders"))
    assert not paths.reaches_below(P("db/orders"), P("db/orders"))
    assert not paths.reaches_below(P("other/x"), P("db"))
    assert not paths.reaches_below(P("db"), P("db/orders"))


TREE = {"db": {"orders": {"1": {"status": "paid"}, "2": {"status": "open"}}, "tags": ["a", "b"]}, "f": "text"}


def test_lookup_reads_dicts_and_lists():
    assert paths.lookup(TREE, P("db/orders/1/status")) == "paid"
    assert paths.lookup(TREE, P("db/tags/1")) == "b"
    assert paths.lookup(TREE, P("db/tags/9")) is MISSING
    assert paths.lookup(TREE, P("db/tags/x")) is MISSING
    assert paths.lookup(TREE, P("db/nope")) is MISSING
    assert paths.lookup(TREE, P("f/deeper")) is MISSING


def test_resolve_expands_globs_in_tree_order():
    assert paths.resolve(P("db/orders/*/status"), TREE) == [P("db/orders/1/status"), P("db/orders/2/status")]
    assert paths.resolve(P("db/orders/1"), TREE) == [P("db/orders/1")]
    assert paths.resolve(P("db/orders/9"), TREE) == []
    assert paths.resolve(P("db/tags/*"), TREE) == [P("db/tags/0"), P("db/tags/1")]
    assert P("db/orders/2/status") in paths.resolve(P("**/status"), TREE)
    assert len(paths.resolve(P("**/status"), TREE)) == 2


def test_prune_drops_matching_nodes_without_touching_the_input():
    pruned = paths.prune(TREE, [P("db/orders/*/status"), P("f")])
    assert pruned == {"db": {"orders": {"1": {}, "2": {}}, "tags": ["a", "b"]}}
    assert TREE["db"]["orders"]["1"] == {"status": "paid"}
    assert paths.prune(TREE, []) is TREE


def test_escape_key_keeps_slashes_out_of_segments():
    assert paths.escape_key("a/b") == "a%2Fb"
    assert paths.escape_key("50%") == "50%25"
    assert paths.escape_key(7) == "7"


def test_missing_is_one_falsy_object():
    assert not MISSING
    assert type(MISSING)() is MISSING
    assert repr(MISSING) == "MISSING"


@pytest.mark.parametrize(
    "expected, actual, result",
    [
        ("paid", "paid", True),
        ("paid", "open", False),
        (1, True, True),
        (None, None, True),
        (None, MISSING, False),
        ({"order_id": 1}, {"order_id": 1, "amount": 5}, True),
        ({"order_id": 1}, {"order_id": 2, "amount": 5}, False),
        ({"order_id": 1}, "text", False),
        ({"a": {"b": 1}}, {"a": {"b": 1, "c": 2}}, True),
        ([1, 2], [1, 2], True),
        ([1, 2], [1, 2, 3], False),
        ({"$any": True}, 0, True),
        ({"$any": True}, MISSING, False),
        ({"$any": False}, MISSING, True),
        ({"$any": False}, "x", False),
        ({"$regex": "^ref"}, "refunded", True),
        ({"$regex": "^ref"}, 42, False),
        ({"$gt": 5}, 6, True),
        ({"$gt": 5}, 5, False),
        ({"$gte": 5}, 5, True),
        ({"$lt": 5}, 4, True),
        ({"$lte": 5}, 6, False),
        ({"$gt": 5}, "text", False),
        ({"$gte": 1, "$lte": 3}, 2, True),
        ({"$gte": 1, "$lte": 3}, 4, False),
        ({"$in": ["a", "b"]}, "b", True),
        ({"$in": ["a", "b"]}, "c", False),
        ({"$contains": "fund"}, "refunded", True),
        ({"$contains": 2}, [1, 2], True),
        ({"$contains": "k"}, {"k": 1}, True),
        ({"$contains": "k"}, 5, False),
        ({"$not": "paid"}, "refunded", True),
        ({"$not": {"$in": ["a"]}}, "a", False),
        ({"amount": {"$gt": 10}}, {"amount": 50}, True),
        ({"amount": {"$any": False}}, {"other": 1}, True),
    ],
)
def test_value_matches(expected, actual, result):
    assert value_matches(expected, actual) is result


def test_unknown_matcher_is_reported_not_ignored():
    errors: list = []
    paths.check_matcher({"where": {"x": {"$near": 3}}}, "expect[0]", errors)
    assert len(errors) == 1 and "$near" in errors[0]
    with pytest.raises(ValueError):
        value_matches({"$near": 3}, 3)


def test_fmt_is_short_and_handles_missing():
    assert paths.fmt(MISSING) == "(absent)"
    assert paths.fmt({"b": 1, "a": 2}) == '{"a": 2, "b": 1}'
    assert len(paths.fmt("x" * 500)) == 90


# --- diff --------------------------------------------------------------------


def test_diff_of_equal_trees_is_empty():
    assert diff(TREE, TREE) == []
    assert diff({}, {}) == []


def test_diff_reports_a_new_subtree_once():
    after = {"t": {"1": {"a": 1, "b": 2}}}
    assert diff({"t": {}}, after) == [Change(("t", "1"), "added", MISSING, {"a": 1, "b": 2})]


def test_diff_reports_removed_and_changed():
    before = {"t": {"1": {"a": 1}, "2": {"a": 2}}}
    after = {"t": {"1": {"a": 9}}}
    assert diff(before, after) == [
        Change(("t", "1", "a"), "changed", 1, 9),
        Change(("t", "2"), "removed", {"a": 2}, MISSING),
    ]


def test_diff_lists_by_position():
    assert diff({"l": [1, 2]}, {"l": [1, 3, 4]}) == [
        Change(("l", "1"), "changed", 2, 3),
        Change(("l", "2"), "added", MISSING, 4),
    ]
    assert diff({"l": [1, 2]}, {"l": [1]}) == [Change(("l", "1"), "removed", 2, MISSING)]


def test_diff_tells_true_from_one_and_null_from_absent():
    assert diff({"a": True}, {"a": 1}) == [Change(("a",), "changed", True, 1)]
    assert diff({"a": 1}, {"a": 1.0}) == []
    assert diff({"a": None}, {}) == [Change(("a",), "removed", None, MISSING)]


def test_diff_type_change_is_one_change():
    assert diff({"a": {"x": 1}}, {"a": "text"}) == [Change(("a",), "changed", {"x": 1}, "text")]
