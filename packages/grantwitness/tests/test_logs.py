# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import pytest

from grantwitness import LogError, read_logs

from conftest import jsonl, tool


def test_grantwitness_tap_log(write):
    path = write(
        "run.jsonl",
        jsonl(
            {"kind": "catalog", "ts": "t", "tools": [tool("a", readOnlyHint=True), tool("b")]},
            {"ts": "t1", "tool": "a", "arguments": {"x": 1}, "ok": True, "error": None},
            {"ts": "t2", "tool": "b", "arguments": {}, "ok": False, "error": "boom"},
        ),
    )
    data = read_logs([path])
    assert sorted(data.catalog) == ["a", "b"]
    assert [(c.tool, c.ok, c.where) for c in data.calls] == [("a", True, "run.jsonl:2"), ("b", False, "run.jsonl:3")]
    assert data.calls[1].error == "boom" and data.calls[0].arguments == {"x": 1}
    assert data.catalog_views == [("run.jsonl", frozenset({"a", "b"}))]


def test_statewitness_tap_log_has_calls_and_no_catalog(write):
    record = {
        "ts": "t",
        "tool": "refund_order",
        "arguments": {"order_id": 1},
        "duration_ms": 2.0,
        "ok": True,
        "error": None,
        "result": "{}",
    }
    data = read_logs([write("sw.jsonl", jsonl(record))])
    assert len(data.calls) == 1 and data.catalog == {} and data.catalog_views == []


def test_raw_jsonrpc_log_pairs_calls_and_reads_the_tool_list(write):
    path = write(
        "raw.ndjson",
        jsonl(
            {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 0, "result": {"protocolVersion": "x"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 1, "result": {"tools": [tool("a"), tool("b", destructiveHint=True)]}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "a", "arguments": {"q": "x"}}},
            {"jsonrpc": "2.0", "id": 2, "result": {"content": [], "isError": False}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "b"}},
            {"jsonrpc": "2.0", "id": 3, "result": {"content": [], "isError": True}},
            {"jsonrpc": "2.0", "id": "s", "method": "tools/call", "params": {"name": "ghost", "arguments": {}}},
            {"jsonrpc": "2.0", "id": "s", "error": {"code": -32602, "message": "Unknown tool: ghost"}},
            {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "a", "arguments": {}}},
        ),
    )
    data = read_logs([path])
    assert sorted(data.catalog) == ["a", "b"]
    assert [(c.tool, c.ok) for c in data.calls] == [("a", True), ("b", False), ("ghost", False), ("a", None)]
    assert data.calls[2].error == "Unknown tool: ghost"
    assert data.calls[0].where == "raw.ndjson:6"
    assert data.unreadable == {}


def test_requests_only_log_as_callwitness_imports_it(write):
    line = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "lookup", "arguments": {"id": "INC-1"}}}
    data = read_logs([write("req.ndjson", jsonl(line))])
    assert [(c.tool, c.ok, c.arguments) for c in data.calls] == [("lookup", None, {"id": "INC-1"})]


def test_callwitness_corpus(write):
    corpus = {
        "version": 1,
        "calls": [{"id": "t-1", "workflow": "triage", "tool": "lookup", "arguments": {"a": 1}}, {"id": "bad"}],
    }
    data = read_logs([write("calls.json", corpus)])
    assert [(c.tool, c.ok, c.line) for c in data.calls] == [("lookup", None, 1)]
    assert data.unreadable == {"calls.json": 1}


def test_json_array_of_records(write):
    data = read_logs([write("a.json", [{"tool": "a", "arguments": {}}, {"tool": "b"}])])
    assert [c.tool for c in data.calls] == ["a", "b"]


def test_bad_lines_are_counted_not_hidden(write):
    path = write("mixed.jsonl", '{"tool": "a", "arguments": {}}\nnot json\n{"other": 1}\n\n{"tool": "a"}\n')
    data = read_logs([path])
    assert len(data.calls) == 2 and data.unreadable == {"mixed.jsonl": 2}
    assert data.calls[1].line == 5


def test_tools_call_without_a_name_is_unreadable(write):
    data = read_logs([write("x.ndjson", jsonl({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {}}))])
    assert data.calls == [] and data.unreadable == {"x.ndjson": 1}


def test_non_dict_arguments_become_empty(write):
    data = read_logs([write("x.jsonl", jsonl({"tool": "a", "arguments": [1, 2]}))])
    assert data.calls[0].arguments == {}


def test_redacted_marker_is_read(write):
    record = {"tool": "a", "arguments": {"amount": None}, "arguments_redacted": True}
    assert read_logs([write("x.jsonl", jsonl(record))]).calls[0].redacted is True


def test_empty_log_and_bom(write):
    assert read_logs([write("empty.jsonl", "")]).calls == []
    assert len(read_logs([write("bom.jsonl", "﻿" + jsonl({"tool": "a"}))]).calls) == 1


def test_many_logs_merge_and_keep_their_source(write):
    one = write("one.jsonl", jsonl({"kind": "catalog", "tools": [tool("a")]}, {"tool": "a"}))
    two = write("two.jsonl", jsonl({"kind": "catalog", "tools": [tool("a"), tool("b")]}, {"tool": "b"}))
    data = read_logs([one, two])
    assert data.sources == ["one.jsonl", "two.jsonl"] and sorted(data.catalog) == ["a", "b"]
    assert [c.where for c in data.calls] == ["one.jsonl:2", "two.jsonl:2"]
    assert len({names for _, names in data.catalog_views}) == 2


def test_missing_file_and_catalog_passed_as_log(tmp_path, write):
    with pytest.raises(LogError, match="not found"):
        read_logs([tmp_path / "none.jsonl"])
    with pytest.raises(LogError, match="--catalog"):
        read_logs([write("catalog.json", {"tools": [tool("a")]})])
