# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""``statewitness`` reads the shared recorder's events.ndjson, and the older call log, and says whether the recording is whole."""
import json

from agent_release_witness.recorder import Recorder
from statewitness.evidence import diagnose, load_calls

VIA = {"tool": "refund", "args": {"order": 1}}


def line(**msg) -> bytes:
    return json.dumps({"jsonrpc": "2.0", **msg}).encode()


def record(path, end=True):
    rec = Recorder(path, run_id="r1")
    rec.client_line(line(id=1, method="tools/call", params={"name": "refund", "arguments": {"order": 1}}))
    rec.server_line(line(id=1, result={"content": [{"type": "text", "text": "ok"}]}))
    rec.client_line(line(id=2, method="tools/call", params={"name": "refund", "arguments": {"order": 2}}))
    rec.server_line(line(id=2, result={"content": [{"type": "text", "text": "no funds"}], "isError": True}))
    if end:
        rec.close(0)


def test_events_log_gives_the_same_calls_as_the_old_log(tmp_path):
    log = tmp_path / "events.ndjson"
    record(log)
    calls = load_calls(log)
    assert [(c.tool, c.arguments, c.ok, c.error, c.result) for c in calls] == [
        ("refund", {"order": 1}, True, None, "ok"),
        ("refund", {"order": 2}, False, "no funds", "no funds"),
    ]
    assert all(c.ts and c.duration_ms is not None and not c.incomplete for c in calls)
    assert calls == list(calls) and len(calls) == 2  # still a plain list for every existing caller
    assert diagnose(VIA, calls, False, True)[0] == "tool_ok_state_unchanged"


def test_completeness_is_an_attribute_of_the_result(tmp_path):
    log = tmp_path / "events.ndjson"
    record(log)
    report = load_calls(log).completeness
    assert report.status == "complete" and report.complete and report.reasons == []
    cut = tmp_path / "cut.ndjson"
    record(cut, end=False)
    report = load_calls(cut).completeness
    assert report.status == "incomplete" and not report.complete and "session_end" in report.reasons[0]


def test_a_skipped_line_is_counted(tmp_path):
    log = tmp_path / "events.ndjson"
    record(log)
    with open(log, "ab") as fh:
        fh.write(b"half a line {\n")
    report = load_calls(log).completeness
    assert report.skipped_records == 1 and report.status == "incomplete"


def test_an_old_log_is_read_and_its_completeness_is_unknown(tmp_path):
    log = tmp_path / "calls.jsonl"
    log.write_bytes(b'{"tool": "refund", "arguments": {"order": 1}, "ok": true, "error": null}\n')
    calls = load_calls(log)
    assert [c.tool for c in calls] == ["refund"] and calls.completeness.status == "unknown"


def test_an_old_log_with_an_unanswered_call_is_incomplete(tmp_path):
    log = tmp_path / "calls.jsonl"
    log.write_bytes(b'{"tool": "refund", "arguments": {}, "ok": false, "error": "no response", "incomplete": true}\n')
    calls = load_calls(log)
    assert calls[0].incomplete is True and calls.completeness.status == "incomplete"


def test_a_missing_file_is_still_none(tmp_path):
    assert load_calls(tmp_path / "none.ndjson") is None
