# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""``grantwitness`` reads the shared recorder's events.ndjson with full schemas, and reports whether each log is whole."""
import json

from agent_release_witness.recorder import Recorder
from grantwitness import read_logs
from grantwitness.catalog import make_tool, slim

SCHEMA = {"type": "object", "properties": {"order_id": {"type": "integer"}}, "required": ["order_id"]}
TOOLS = [
    {"name": "get_order", "description": "Look up one order. " * 30, "inputSchema": SCHEMA, "annotations": {"readOnlyHint": True}},
    {"name": "delete_customer", "inputSchema": {"type": "object"}, "annotations": {"destructiveHint": True}},
]


def line(**msg) -> bytes:
    return json.dumps({"jsonrpc": "2.0", **msg}).encode()


def record(path, end=True, **kwargs):
    rec = Recorder(path, run_id="r1", **kwargs)
    rec.client_line(line(id=1, method="tools/list"))
    rec.server_line(line(id=1, result={"tools": TOOLS}))
    rec.client_line(line(id=2, method="tools/call", params={"name": "get_order", "arguments": {"order_id": 7}}))
    rec.server_line(line(id=2, result={"content": []}))
    if end:
        rec.close(0)


def test_full_schemas_are_kept_and_the_compact_view_is_only_a_view(tmp_path):
    log = tmp_path / "events.ndjson"
    record(log)
    data = read_logs([log])
    assert data.catalog_full["get_order"] == TOOLS[0]
    assert data.catalog_full["get_order"]["inputSchema"] == SCHEMA
    assert data.catalog["get_order"] == slim(TOOLS[0]) and "inputSchema" not in data.catalog["get_order"]
    assert len(data.catalog["get_order"]["description"]) == 300  # the view is trimmed, the full tool is not
    assert len(data.catalog_full["get_order"]["description"]) > 300
    assert make_tool(data.catalog["delete_customer"]).risk == "destructive"
    assert data.catalog_views == [("events.ndjson", frozenset({"get_order", "delete_customer"}))]


def test_calls_come_with_the_outcome_and_the_file_line_of_the_request(tmp_path):
    log = tmp_path / "events.ndjson"
    record(log)
    (call,) = read_logs([log]).calls
    assert (call.tool, call.arguments, call.ok, call.source, call.redacted) == ("get_order", {"order_id": 7}, True, "events.ndjson", False)
    # The file holds session_start, catalog, call_request, call_result, session_end: the request is on line 3.
    # Findings cite this real file line. Older-format logs keep citing the record position, as before.
    assert call.line == 3


def test_completeness_is_reported_for_each_log(tmp_path):
    whole, cut = tmp_path / "whole.ndjson", tmp_path / "cut.ndjson"
    record(whole)
    record(cut, end=False)
    data = read_logs([whole, cut])
    assert data.completeness["whole.ndjson"].status == "complete"
    assert data.completeness["cut.ndjson"].status == "incomplete"
    assert data.incomplete == ["cut.ndjson"]
    assert data.completeness["cut.ndjson"].reasons


def test_junk_lines_are_counted_both_ways(tmp_path):
    log = tmp_path / "events.ndjson"
    record(log)
    with open(log, "ab") as fh:
        fh.write(b"not json\n")
    data = read_logs([log])
    assert data.unreadable == {"events.ndjson": 1} and data.completeness["events.ndjson"].skipped_records == 1


def test_argument_names_only_is_still_flagged(tmp_path):
    log = tmp_path / "events.ndjson"
    record(log, keep_arguments=False)
    (call,) = read_logs([log]).calls
    assert call.redacted is True and call.arguments == {"order_id": None}


def test_old_logs_are_read_as_before(tmp_path):
    log = tmp_path / "old.jsonl"
    rows = [{"kind": "catalog", "tools": [slim(t) for t in TOOLS]}, {"tool": "get_order", "arguments": {"order_id": 1}, "ok": True}]
    log.write_bytes(("\n".join(json.dumps(r) for r in rows) + "\n").encode("utf-8"))
    data = read_logs([log])
    assert [c.tool for c in data.calls] == ["get_order"] and data.calls[0].line == 2
    assert data.catalog_full == {} and data.completeness["old.jsonl"].status == "unknown" and data.incomplete == []
