# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import pytest

from grantwitness.catalog import (
    CatalogError,
    apply_overrides,
    classify,
    load_catalog,
    make_tool,
    normalize_annotations,
    slim,
    tools_from_json,
)

from conftest import tool


@pytest.mark.parametrize(
    "annotations, risk, severity",
    [
        ({}, "unannotated", "medium"),
        ({"idempotentHint": True}, "unannotated", "medium"),
        ({"readOnlyHint": True}, "read-only", "low"),
        ({"readOnlyHint": True, "destructiveHint": True}, "read-only", "low"),
        ({"readOnlyHint": False, "destructiveHint": False}, "write", "medium"),
        ({"destructiveHint": False}, "write", "medium"),
        ({"destructiveHint": True}, "destructive", "high"),
        ({"readOnlyHint": False}, "destructive", "high"),
    ],
)
def test_classify(annotations, risk, severity):
    assert classify(annotations)[:2] == (risk, severity)


def test_destructive_by_default_is_explained():
    assert "default" in classify({"readOnlyHint": False})[2]
    assert classify({"destructiveHint": True})[2] == ""


def test_snake_case_hints_from_an_sdk_dump_are_read():
    assert normalize_annotations({"read_only_hint": True, "title": "x", "destructive_hint": None}) == {"readOnlyHint": True}
    assert make_tool({"name": "a", "annotations": {"read_only_hint": True}}).risk == "read-only"


def test_non_boolean_hints_are_ignored():
    assert normalize_annotations({"readOnlyHint": "yes"}) == {}
    assert normalize_annotations("nope") == {}


def test_make_tool_takes_title_from_either_place():
    assert make_tool({"name": "a", "title": "Top"}).title == "Top"
    assert make_tool({"name": "a", "annotations": {"title": "Inner"}}).title == "Inner"


@pytest.mark.parametrize(
    "shape",
    [
        lambda tools: {"tools": tools},
        lambda tools: {"jsonrpc": "2.0", "id": 1, "result": {"tools": tools}},
        lambda tools: tools,
    ],
)
def test_three_catalog_shapes(shape, write):
    path = write("catalog.json", shape([tool("a"), tool("b", readOnlyHint=True)]))
    assert [t["name"] for t in load_catalog(path)] == ["a", "b"]


def test_callwitness_catalog_without_annotations_loads(write):
    path = write("c.json", {"tools": [{"name": "lookup", "inputSchema": {"type": "object"}}]})
    assert make_tool(load_catalog(path)[0]).risk == "unannotated"


@pytest.mark.parametrize("bad", [{"tools": "x"}, {"nothing": 1}, [{"title": "no name"}], [{"name": " "}], 7])
def test_bad_catalogs_are_rejected(bad):
    with pytest.raises(CatalogError):
        tools_from_json(bad)


def test_duplicate_names_are_rejected():
    with pytest.raises(CatalogError, match="duplicate"):
        tools_from_json([tool("a"), tool("a")])


def test_missing_and_invalid_files(tmp_path, write):
    with pytest.raises(CatalogError, match="not found"):
        load_catalog(tmp_path / "none.json")
    with pytest.raises(CatalogError, match="not valid JSON"):
        load_catalog(write("bad.json", "{nope"))


def test_slim_drops_the_schema_and_trims_text():
    out = slim({"name": "a", "description": "d" * 900, "inputSchema": {"big": 1}, "annotations": {"readOnlyHint": True}})
    assert "inputSchema" not in out and len(out["description"]) == 300
    assert out["annotations"] == {"readOnlyHint": True}


def test_policy_override_changes_severity_and_says_so():
    tools = {"a": make_tool(tool("a", readOnlyHint=True))}
    apply_overrides(tools, {"a": "high", "ghost": "low"})
    assert tools["a"].severity == "high" and tools["a"].risk == "read-only"
    assert "policy" in tools["a"].label()
